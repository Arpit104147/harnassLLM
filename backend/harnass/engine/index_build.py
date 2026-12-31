"""Reads the files of a project for the code index, beside everything else that the app does.

A question starts it and waits for a moment, so that a small project is known at once. In a big one it goes on
while the question is already with the model. There is one at a time for a project. It is never in the way of a
model on this computer: it waits while that one reads or answers, and otherwise works at most half of the time.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from harnass.providers.at_work import model_is_working

_LOOK_S = 0.05  # how often it looks whether the model is done
_MOST_WAIT_S = 600.0  # then it goes on, slowly, also while a model works: an agent can keep one busy for hours
_PIECE_S = 0.01
_MOST_REST_S = 0.05
_END_S = 5.0


@dataclass
class IndexUpdate:
    """What one update of the index did."""

    indexed: list[str] = field(default_factory=list)  # new or changed files, read again
    removed: list[str] = field(default_factory=list)
    unchanged: int = 0
    complete: bool = True  # False while files wait to be read. That goes on by itself
    left_out: int = 0  # code files that the search does not know, because there are too many, or not yet
    total: int = 0


class IndexBuild:
    """One look through the files of a project, in a thread of its own."""

    def __init__(self, work: Callable[[IndexBuild], None]) -> None:
        self.result = IndexUpdate(complete=False)
        self.questions: list[str] = []  # those that wait for it. What they are about is read first
        self._work = work
        self._ended = threading.Event()
        self._stop = threading.Event()
        self._in_a_hurry = 0  # how many wait for it now
        self._counting = threading.Lock()
        self._waited_s = 0.0
        self._began = time.monotonic()  # with the piece of work since the last rest
        # Not with a lower priority from the system. The thread shares Python's lock with the whole app, which would
        # then have to wait whenever this thread gets no time
        self._thread = threading.Thread(target=self._run, name="code-index", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        try:
            self._work(self)
        except Exception:  # such as a folder that is gone: the search answers from what it has
            pass
        finally:
            self._ended.set()

    @property
    def ended(self) -> bool:
        return self._ended.is_set()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def wait(self, seconds: float) -> bool:
        """Wait for the end, at most so long. Meanwhile it does not rest. Returns whether it has ended."""
        if seconds > 0 and not self.ended:
            with self._counting:
                self._in_a_hurry += 1
            try:
                self._ended.wait(seconds)
            finally:
                with self._counting:
                    self._in_a_hurry -= 1
        return self.ended

    def end(self, *, wait: bool = True) -> None:
        """Stop it, for a project that is closed, and unless told otherwise wait until it has let go of the files."""
        self._stop.set()
        if wait and self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(_END_S)

    def give_way(self) -> None:
        """Called all the time: wait for a model on this computer, and rest as long as the last piece of work took."""
        worked_s = time.monotonic() - self._began
        if worked_s < _PIECE_S:
            return
        while model_is_working() and self._waited_s < _MOST_WAIT_S and not self._in_a_hurry and not self.stopped:
            self._stop.wait(_LOOK_S)
            self._waited_s += _LOOK_S
        if not self._in_a_hurry:
            self._stop.wait(min(worked_s, _MOST_REST_S))
        self._began = time.monotonic()
