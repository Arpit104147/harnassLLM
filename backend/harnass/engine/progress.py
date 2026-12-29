"""Tells whether a message still gets anywhere, from what was called and what came back.

It costs no tokens and asks no model.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
import json
import re

from harnass.engine.tool_schemas import COMMAND_TOOLS, MUTATING_TOOLS, tool_name
from harnass.error_lines import error_in
from harnass.models import ToolCall, ToolExecutionResult

CIRCLING_STEPS = 6  # this many steps in a row without anything new are a circle
REMINDER_STEPS = 12
_LONGEST = 140  # letters of what was called, and of what came back

_EDIT_TOOLS = MUTATING_TOOLS - COMMAND_TOOLS

# Differs on every run, also when the result is the same: how long it took, the time of day,
# addresses in memory, and the numbers of saved logs and snapshots
ALWAYS_DIFFERENT = re.compile(
    r"\b\d+(?:\.\d+)?\s?(?:ms|s|sec|secs|seconds?)\b|\b\d\d:\d\d:\d\d\b"
    r"|\b0x[0-9a-fA-F]+\b|\bcmd_\d+\.log\b|\bstep_\d+\b"
)


def call_signature(tc: ToolCall) -> str:
    """Return the same text for the same tool with the same arguments."""
    try:
        args_norm = json.dumps(tc.arguments, sort_keys=True, ensure_ascii=False)
    except TypeError:
        args_norm = str(tc.arguments)
    return f"{tc.name}:{args_norm}"


def changed_a_file(res: ToolExecutionResult) -> bool:
    """Tell whether this was an edit that worked and really changed something, or a command that wrote code."""
    if res.files:
        return True
    if not res.ok or res.tool_name not in _EDIT_TOOLS:
        return False
    # Replacing a text with the same text works too, but changes nothing
    return not res.diff or any(line.startswith(("+", "-")) for line in res.diff.splitlines())


@dataclass(frozen=True)
class Done:
    """One call in a few words, for the report to a model that goes in circles."""

    what: str
    came: str


def _in_words(tc: ToolCall, res: ToolExecutionResult) -> Done:
    name = tool_name(tc.name)
    about = next((str(v) for key in ("command", "path", "pattern", "query", "question") if (v := tc.arguments.get(key))), "")
    what = " ".join(f"{name} {about}".split())[:_LONGEST]
    said = res.output or ""
    if res.ok:
        first = next((line.strip() for line in said.splitlines() if line.strip()), "")
        return Done(what, f"it worked: {first[:_LONGEST]}" if first else "it worked")
    wrong = error_in(said) or (res.error or "").strip().split("\n", 1)[0] or "it failed"
    return Done(what, f"error: {wrong[:_LONGEST]}")


class TurnProgress:
    """Is told after every step of a message which tools were called and what came back."""

    def __init__(self) -> None:
        self._seen: set[int] = set()
        self._changes: Counter[str] = Counter()
        self.nothing_new = 0  # steps in a row
        self.same_change = 0  # how often the newest change was made in this message
        self.steps_without_edit = 0
        self.changed_files = False
        self.done: list[Done] = []

    def begin_again(self) -> None:
        """Forget the steps, but not that files were changed."""
        changed = self.changed_files
        self.__init__()  # type: ignore[misc]
        self.changed_files = changed

    def add_step(self, calls: Sequence[ToolCall], results: Sequence[ToolExecutionResult]) -> None:
        self.done += [_in_words(tc, res) for tc, res in zip(calls, results, strict=True)]
        self.same_change = 0
        if any(map(changed_a_file, results)):
            # Reading or testing the same again is right after a change
            self._seen.clear()
            self.nothing_new = self.steps_without_edit = 0
            self.changed_files = True
            # But a change that is taken back and made again gets nowhere
            for diff in (res.diff for res in results if res.ok and res.diff):
                self._changes[diff] += 1
                self.same_change = max(self.same_change, self._changes[diff])
            return
        self.steps_without_edit += 1
        outcomes = {
            hash((call_signature(tc), res.ok, ALWAYS_DIFFERENT.sub("", f"{res.output}\n{res.error}")))
            for tc, res in zip(calls, results, strict=True)
        }
        self.nothing_new = 0 if outcomes - self._seen else self.nothing_new + 1
        self._seen |= outcomes

    @property
    def circling(self) -> bool:
        return self.nothing_new >= CIRCLING_STEPS

    @property
    def reminder(self) -> str:
        """A line for the model when it repeats itself or changes nothing for 12 steps, otherwise nothing."""
        if self.nothing_new:
            return "[You did this before, and the result is the same. Make the change or give your answer now.]"
        steps = self.steps_without_edit
        if steps == 0 or steps % REMINDER_STEPS:
            return ""
        return f"[{steps} steps without a change. If you know enough, make the change or give your answer now.]"
