"""Tells a search that found nothing from a command that failed, and says in one line why it failed.

`grep` ends with 1 when there is no match. A model that reads "error" there looks for a mistake it
did not make, and three of those in a row even ended the message.
"""

from __future__ import annotations

import re
from itertools import pairwise
from pathlib import PurePath

from harnass.permissions.shell_parse import ShellCommand, parse_shell

_SEARCHES = frozenset(
    {"grep", "egrep", "fgrep", "zgrep", "rg", "ag", "ack", "pgrep", "pidof", "which", "whereis", "findstr"}
)
_QUESTIONS = frozenset({"test", "[", "[["})  # they answer with their exit code alone
_WRAPPERS = frozenset({"sudo", "time", "nice", "env", "command", "xargs"})
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_]\w*=")
_NAMED_ERROR_RE = re.compile(r"(?:[\w.]+\.)?\w*(?:Error|Exception)(?: \[\w+\])?: \S")


def what_went_wrong(output: str) -> str:
    """The line that names the error, or else the last two lines. Node puts a long list of places after it."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    named = [line for line in lines if _NAMED_ERROR_RE.match(line)]
    return (named[-1] if named else " | ".join(lines[-2:]))[:240] or "no output"


def said_no(command: str, code: int, output: str) -> str:
    """Return what this exit code means if it is an answer and no failure, otherwise nothing."""
    if code not in (1, 123):  # 123 comes from `xargs` when one of its searches found nothing
        return ""
    try:
        steps = parse_shell(command)
    except ValueError:
        return ""
    if not steps:
        return ""
    printed = bool(output.strip())
    last = _kind(steps[-1])
    # In `make && grep x log`, an exit code of 1 after some output can also come from `make`
    surely_last = not any(step.joined_by in ("&&", "||") for step in steps)
    if last == "search" and (surely_last or not printed):
        return "(nothing found)"
    if printed:
        return ""
    kinds = {_kind(step) for step, following in pairwise(steps) if following.joined_by == "&&"}
    if last == "question" or "question" in kinds:
        return "(the answer is no: exit code 1, and nothing was printed)"
    return "(nothing found, so the rest did not run)" if "search" in kinds else ""


def _kind(step: ShellCommand) -> str:
    words = [word for word in step.argv]
    while words and (_ASSIGNMENT_RE.match(words[0]) or PurePath(words[0]).name in _WRAPPERS or words[0].startswith("-")):
        if words[0] == "command" and words[1:2] in (["-v"], ["-V"]):
            return "search"
        words.pop(0)
    if not words:
        return ""
    name = PurePath(words[0]).name.lower().removesuffix(".exe")
    if name in _SEARCHES or (name == "git" and "grep" in words[1:4]):
        return "search"
    if name in _QUESTIONS or (name == "git" and "diff" in words[1:4] and {"--quiet", "--exit-code"} & set(words)):
        return "question"
    return ""
