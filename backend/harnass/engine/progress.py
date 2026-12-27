"""Tells whether a message still gets anywhere, from what was called and what came back.

It costs no tokens and asks no model.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from harnass.engine.tool_schemas import COMMAND_TOOLS, MUTATING_TOOLS
from harnass.models import ToolCall, ToolExecutionResult

CIRCLING_STEPS = 6  # this many steps in a row without anything new are a circle
REMINDER_STEPS = 12

_EDIT_TOOLS = MUTATING_TOOLS - COMMAND_TOOLS

# Differs on every run, also when the result is the same: how long it took, the time of day,
# addresses in memory, and the numbers of saved logs and snapshots
_ALWAYS_DIFFERENT = re.compile(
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


class TurnProgress:
    """Is told after every step of a message which tools were called and what came back."""

    def __init__(self) -> None:
        self._seen: set[int] = set()
        self._nothing_new = 0  # steps in a row
        self.steps_without_edit = 0
        self.changed_files = False

    def add_step(self, calls: Sequence[ToolCall], results: Sequence[ToolExecutionResult]) -> None:
        if any(map(changed_a_file, results)):
            # Reading or testing the same again is right after a change
            self._seen.clear()
            self._nothing_new = self.steps_without_edit = 0
            self.changed_files = True
            return
        self.steps_without_edit += 1
        outcomes = {
            hash((call_signature(tc), res.ok, _ALWAYS_DIFFERENT.sub("", f"{res.output}\n{res.error}")))
            for tc, res in zip(calls, results, strict=True)
        }
        self._nothing_new = 0 if outcomes - self._seen else self._nothing_new + 1
        self._seen |= outcomes

    @property
    def circling(self) -> bool:
        return self._nothing_new >= CIRCLING_STEPS

    @property
    def reminder(self) -> str:
        """A line for the model when it repeats itself or changes nothing for 12 steps, otherwise nothing."""
        if self._nothing_new:
            return "[You did this before, and the result is the same. Make the change or give your answer now.]"
        steps = self.steps_without_edit
        if steps == 0 or steps % REMINDER_STEPS:
            return ""
        return f"[{steps} steps without a change. If you know enough, make the change or give your answer now.]"
