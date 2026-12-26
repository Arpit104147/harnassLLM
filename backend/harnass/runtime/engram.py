"""App Engram: guess ahead only where it pays off.

The engine keeps a table on disk of which words followed which, shared by all chats, and uses it
to write several words at once. That makes repeated text, such as code that is being edited, two
to three times as fast. Free writing gets slower, because the guesses are wrong.

Note: `llama-server` (verified on b13368 and b13712, upstream ggml-org/llama.cpp#23052) ignores
per-request disable keys (`speculative.n_max`, `speculative.types`, etc.) once started with
`--spec-type`, so `GuessSwitch` is not used to send ignored fields on live requests until
`llama-server` supports true per-request toggling. `speculation = "auto"` enables built-in MTP
when available and stays off otherwise; users can opt into `"engram"` explicitly for code edits.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from typing import Any


_WORD_RE = re.compile(r"\w+|[^\w\s]|\n[ \t]*")
_LOOKBACK = 3
_MAX_CHARS = 60_000
_MAX_CHATS = 200
# New material is worth guessing from when it holds code or is longer than a normal message
_MATERIAL_CHARS = 800
# With fewer correct guesses than this, wrong ones cost more time than right ones save
_WORTH_IT = 0.35
# What to expect before a chat has shown it: with new material, and without
_EXPECTED = {True: 0.5, False: 0.0}


def repeated_share(earlier: str, answer: str) -> float:
    """Return which part of an answer could have been guessed from the text before it."""
    table: dict[tuple[str, ...], str] = {}
    last: tuple[str, ...] = ()

    def follow(word: str) -> bool:
        nonlocal last
        guessed = table.get(last) == word
        if len(last) == _LOOKBACK:
            table[last] = word
        last = (*last, word)[-_LOOKBACK:]
        return guessed

    for word in _WORD_RE.findall(earlier[-_MAX_CHARS:]):
        follow(word)
    words = _WORD_RE.findall(answer)
    return sum(follow(word) for word in words) / len(words) if words else 0.0


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return "\n".join(p.get("text", "") for p in parts if isinstance(p, dict))


def chat_text(messages: list[dict[str, Any]]) -> str:
    """Return everything the model can repeat from: messages and earlier tool calls."""
    parts: list[str] = []
    for message in messages:
        parts.append(_text_of(message.get("content")))
        parts += [str(c.get("function", {}).get("arguments", "")) for c in message.get("tool_calls") or []]
    return "\n".join(parts)


class GuessSwitch:
    """Remembers for each chat whether guessing ahead was worth it."""

    def __init__(self) -> None:
        self._shares: OrderedDict[tuple[str, bool], float] = OrderedDict()

    @staticmethod
    def _has_material(messages: list[dict[str, Any]]) -> bool:
        """Whether something new came in that an answer is likely to repeat."""
        new: list[str] = []
        for message in reversed(messages):
            if message.get("role") == "assistant":
                break
            if message.get("role") != "system":
                new.append(_text_of(message.get("content")))
        text = "\n".join(new)
        return "```" in text or len(text) >= _MATERIAL_CHARS

    def should_guess(self, chat_id: str, messages: list[dict[str, Any]]) -> bool:
        """Decide for the next answer."""
        material = self._has_material(messages)
        return self._shares.get((chat_id, material), _EXPECTED[material]) >= _WORTH_IT

    def learn(self, chat_id: str, messages: list[dict[str, Any]], answer: str) -> None:
        """Note how much of a finished answer repeated earlier text."""
        if not chat_id or not answer.strip():
            return
        key = (chat_id, self._has_material(messages))
        share = repeated_share(chat_text(messages), answer)
        before = self._shares.pop(key, share)
        self._shares[key] = (before + share) / 2
        while len(self._shares) > _MAX_CHATS:
            self._shares.popitem(last=False)
