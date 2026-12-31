"""Notices when a model writes the same lines over and over, and keeps what came before.

Small models fall into such a loop now and then. Without a brake they go on until the answer is as long as
allowed. That takes minutes on a laptop, and then the whole file that was being written is lost.
"""

from __future__ import annotations

import json
import re
from typing import Any

from harnass.models import ChatMessage


_SHORTEST, _TIMES, _ALTOGETHER = 24, 6, 600
_LOOK_EVERY, _LOOK_BACK = 240, 12_000
# A page can hold eight equal cards or 64 equal cells because the user wants it so
_TAG_RE = re.compile(r"</?[A-Za-z][\w-]*[\s/>]")
_TIMES_IN_A_PAGE, _ALTOGETHER_IN_A_PAGE = 16, 3_000


def repeated(text: str) -> tuple[int, int] | None:
    """Return where the repeated part begins and how long one round is, if a text ends with many equal rounds."""
    text = text[-_LOOK_BACK:] if (cut := len(text) - _LOOK_BACK) > 0 else text
    end = text[-_SHORTEST:]
    before = text.rfind(end, 0, -1)
    if len(text) < _ALTOGETHER or before < 0:
        return None
    in_a_page = _TAG_RE.search(text[before:]) is not None
    if not in_a_page and len(set(re.sub(r"[\W\d_]", "", text[before:]))) < 5:
        return None  # empty lines, dots and bars of a table are no loop
    one = len(text) - _SHORTEST - before
    one *= -(-_SHORTEST // one)
    rounds = 1
    while (rounds + 1) * one <= len(text) and text[len(text) - (rounds + 1) * one : len(text) - rounds * one] == text[-one:]:
        rounds += 1
    if rounds < _TIMES or rounds * one < _ALTOGETHER:
        return None
    if in_a_page:
        many = rounds >= _TIMES_IN_A_PAGE and rounds * one >= _ALTOGETHER_IN_A_PAGE
        if not many and (rounds + 1) * one <= _LOOK_BACK:  # beyond that, there is nothing else to see
            return None
    return max(cut, 0) + len(text) - rounds * one, one


# The other kind of loop: names and sentences that grow, such as `test_a_and_b_and_b_and_b…`. Only words count,
# because a list or a table may well hold the same thing many times
_GROWS_RE = re.compile(r"([\w -]{12,60}?)\1{9,}")


def _grows(text: str) -> int | None:
    """Return where words begin that are said ten times in a row near the end of a text."""
    back = max(0, len(text) - 1_200)
    found = _GROWS_RE.search(text, back)
    return found.start() if found and len(set(re.sub(r"[\W\d_]", "", found[1]))) > 4 else None


def without_repeats(text: str, line_break: str = "\n") -> str:
    """Keep one round of a text that ends in a loop, up to the line where the next round begins."""
    found = repeated(text)
    if not found:
        if (begin := _grows(text)) is None:
            return text
        # The line with it is no use, and neither is what came after it
        line = text.rfind(line_break, 0, begin)
        return text[:line].rstrip() if line > 0 else text[: begin + 40].rstrip()
    start, one = found
    # A round begins at the line that stands furthest to the left, such as `def test_…`
    lines = text[start : start + one].split(line_break)
    head = text[:start].rpartition(line_break)[2]
    at, best = 0, (999, one)
    for i, line in enumerate(lines):
        if not i:
            # Of the first line, only the rest is here. The whole one comes again at the end of the round
            again = one - len(head)
            if again > 0 and text[start + again : start + one] == head and (head + line).strip():
                best = min(best, (len(head + line) - len((head + line).lstrip()), again))
        elif line.strip():
            best = min(best, (len(line) - len(line.lstrip()), at))
        at += len(line) + len(line_break)
    return text[: start + best[1]].rstrip() if len(lines) > 1 else text[: start + one]


class Brake:
    """Listens to one answer while it comes."""

    def __init__(self) -> None:
        self._texts: dict[Any, str] = {}
        self._next: dict[Any, int] = {}

    def loops(self, kind: Any, delta: str) -> bool:
        """Add a piece of the answer, the thinking or a call, and tell whether it goes in circles now."""
        text = self._texts[kind] = self._texts.get(kind, "") + delta
        if len(text) < self._next.get(kind, _ALTOGETHER):
            return False
        self._next[kind] = len(text) + _LOOK_EVERY
        return repeated(text) is not None or _grows(text) is not None

    def loops_in_call(self, deltas: list[dict[str, Any]]) -> bool:
        """Do the same for the pieces of tool calls."""
        parts = [(("call", d.get("index", 0)), (d.get("function") or {}).get("arguments")) for d in deltas]
        return any([self.loops(kind, text) for kind, text in parts if isinstance(text, str)])


def mend_call(deltas: list[dict[str, Any]], tools: frozenset[str]) -> list[dict[str, Any]] | None:
    """Finish the last call without its repeats, if it only writes text into a file. Commands are never finished."""
    index = deltas[-1].get("index", 0)
    own = [d for d in deltas if d.get("index", 0) == index]
    name = next((d["function"]["name"] for d in own if (d.get("function") or {}).get("name")), "")
    raw = "".join(text for d in own if isinstance(text := (d.get("function") or {}).get("arguments"), str))
    if name not in tools:
        return None
    kept = without_repeats(raw, "\\n")
    kept = kept[: len(kept) - (len(kept) - len(kept.rstrip("\\"))) % 2]
    for close in ('\\n"}', '\\n"}]}'):
        try:
            json.loads(kept + close)
        except ValueError:
            continue
        whole = {**own[0], "index": index, "function": {"name": name, "arguments": kept + close}}
        return [*(d for d in deltas if d.get("index", 0) != index), whole]
    return None


# Shorter results cost little, and the line that points back costs about 20 tokens
_SAME_RESULT_LETTERS = 400


def same_results(messages: list[ChatMessage]) -> list[ChatMessage]:
    """Point back to an earlier result instead of repeating it, when a call brings back exactly the same long text.

    That happens when a model reads the same unchanged file again, or runs the same command twice. Only the later
    result is shortened, so the beginning of the prompt stays the same and the engine can reuse its cache.
    Errors stay whole, because what the app says about a mistake is in them.
    """
    seen: dict[tuple[str, str], int] = {}
    out: list[ChatMessage] = []
    results = 0
    for msg in messages:
        if msg.role == "tool":
            results += 1
            text = msg.content
            if len(text) >= _SAME_RESULT_LETTERS and not text.startswith("ERROR:"):
                key = (msg.name or "", text)
                if key in seen:
                    back = results - seen[key]
                    label = f"`{msg.name}` result" if msg.name else "result"
                    where = f"the {label} just before" if back == 1 else f"the {label} {back} results up"
                    msg = msg.model_copy(update={"content": f"[Exactly the same text as {where}. Nothing in it changed.]"})
                else:
                    seen[key] = results
        out.append(msg)
    return out
