"""Notices a model that repairs in circles, or that guesses: error A, then B and C, and then A again.

Every try changes a file, so no single step is a repetition. In a real task, a model tried the same four ways ten times
in turn, until the app stopped it after 60 steps. With a list of what had failed, it found another way at once. This
costs nothing until it happens.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
import re

from harnass.engine.progress import ALWAYS_DIFFERENT
from harnass.error_lines import error_in

MOST_ROUNDS = 3  # so often the model is told that it goes in circles. When a known error comes back once more, the message ends
GUESSES = 3  # so many tries at the same line, with a new error each time
_ALIKE = 0.6
_MOST_WAYS, _LONGEST, _LARGE = 6, 160, 8
_NO_CODE_RE = re.compile(r"\W*$|#|//|/?\*|@")
_SAYS_LITTLE_RE = re.compile(r"(?:import|from|using|def|class|function|try|except|else|raise|if)\b")


@dataclass(frozen=True)
class _Try:
    way: str
    error: str
    small: bool = True  # one line shows what was tried


def _kind(command: str) -> str:
    """The program with its first words, such as `python -c`. Two different checks can both have an open mistake."""
    command = re.sub(r"^(?:\s*cd\s+\S+\s*(?:&&|;))+", "", command)
    return " ".join(re.split(r"[\"'\n]", command, maxsplit=1)[0].split()[:3])


def _try(changes: Sequence[tuple[str, list[str]]], error: str) -> _Try:
    """What was tried, in the line that shows it best."""
    if not changes:
        return _Try("as it was at the beginning", error, small=False)
    name, lines = next((one for one in reversed(changes) if one[1]), changes[-1])  # a command that wrote something has no lines
    code = [line for line in lines if not _NO_CODE_RE.match(line)]
    if not code or len(lines) > _LARGE:
        return _Try(f"a larger change in `{name}`" if name else "a larger change", error, small=False)
    return _Try(next((line for line in code if not _SAYS_LITTLE_RE.match(line)), code[0])[:_LONGEST], error)


class Attempts:
    """Is told in the order of the work what was written, and which command failed how."""

    def __init__(self) -> None:
        self._changes: list[tuple[str, list[str]]] = []  # the name of a file, and the lines that were written
        self._tries: dict[str, list[_Try]] = {}  # by the kind of command
        self._looked: dict[str, int] = {}  # how many changes there were when it failed last
        self._begin: dict[str, int] = {}  # where the first circle began
        self.rounds = 0  # known errors that came back since the last new one

    @property
    def hopeless(self) -> bool:
        return self.rounds > MOST_ROUNDS

    def begin_again(self) -> None:
        """Give the model a new chance. What has failed stays known."""
        self.rounds = 0

    def ways(self) -> list[str]:
        """Everything that has failed, one line for each."""
        return _lines([one for tries in self._tries.values() for one in tries])

    def changed(self, name: str, diff: str) -> None:
        lines = [line[1:].strip() for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")]
        self._changes.append((name, [line for line in lines if line]))

    def failed(self, command: str, output: str) -> str:
        """Return what the model should know when it goes in circles or guesses, otherwise nothing."""
        error = ALWAYS_DIFFERENT.sub("", error_in(output)).strip()
        if not error:
            return ""
        kind = _kind(command)
        tries, new = self._tries.setdefault(kind, []), self._changes[self._looked.get(kind, 0) :]
        self._looked[kind] = len(self._changes)
        # The same error again and again is no circle, and is noticed elsewhere
        if tries and (not new or tries[-1].error == error):
            return ""
        first = next((n for n, one in enumerate(tries) if one.error == error), None)
        tries.append(_try(new, error))
        if first is not None:
            self.rounds += 1
            first = self._begin[kind] = min(first, self._begin.get(kind, first))
            return _tell("You are going round in circles: this error came before, and these ways have all failed:", tries[first:])
        self.rounds = 0
        same_line = self._same_line(tries)
        if same_line == GUESSES:
            return _tell(f"You have changed this line {GUESSES} times, and it failed in another way each time:", tries[-same_line:])
        return ""

    @staticmethod
    def _same_line(tries: Sequence[_Try]) -> int:
        """How many of the last tries were about one line."""
        count, last = 0, tries[-1]
        for one in reversed(tries):
            if not one.small or SequenceMatcher(None, one.way, last.way, autojunk=False).ratio() < _ALIKE:
                break
            count += 1
        return count


def _lines(tries: Sequence[_Try]) -> list[str]:
    return list(dict.fromkeys(f"- {f'`{one.way}`' if one.small else one.way}: {one.error[:_LONGEST]}" for one in tries))[-_MOST_WAYS:]


def _tell(what: str, tries: Sequence[_Try]) -> str:
    return (
        f"[{what}\n" + "\n".join(_lines(tries)) + "\nDo not try any of them again. Say in one sentence why they all fail. "
        "Then read the code that this line uses, and change something else: what is needed here may have to come "
        "from another place, for example as an argument.]"
    )


class SameFixes:
    """Notices a repair that repeats the one before: the same files, or the same failing test with the same error.

    A long job gives a task several tries. Two tries in a row that end the same way show that going on like this
    only costs time, so the app starts over or stops, and keeps the best state.
    """

    def __init__(self) -> None:
        self._last: tuple[str, str] | None = None

    def again(self, files: str, failure: str) -> bool:
        """Tell whether a failed try ended like the one before it. Empty values never count as the same."""
        last, self._last = self._last, (files, failure)
        return last is not None and ((bool(files) and files == last[0]) or (bool(failure) and failure == last[1]))

    def forget(self) -> None:
        """After a fresh start, only what comes from then on counts."""
        self._last = None


def failure_of(failing: Sequence[str], error: str) -> str:
    """The failing tests and their first error, without what differs in every run, such as times and addresses."""
    error = ALWAYS_DIFFERENT.sub("", error).strip()
    return f"{','.join(sorted(failing))}|{error}" if failing or error else ""
