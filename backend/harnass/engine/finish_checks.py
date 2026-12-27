"""What the app looks at by itself when the model says that it is finished.

First what costs nothing: names that exist nowhere, and the page it has built. Then the rules of the
task. Whatever is wrong goes back to the model as a note, and it goes on working.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Coroutine, Iterable
from contextlib import aclosing
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

from harnass.config import HarnessConfig
from harnass.engine import name_check, page_check
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.parser import parse_model_output
from harnass.engine.rule_check import Note, RuleBook
from harnass.models import SessionInfo, StreamEvent
from harnass.providers.base import BaseProviderAdapter, ProviderError, ProviderRequest, ReasoningMode
from harnass.storage import WorkspaceLayout
from harnass.tools.written_files import CODE_SUFFIXES, walk

_T = TypeVar("_T")
#: Set by tests and evals to leave these checks out
OFF_ENV = "HARNASS_NO_FINISH_CHECKS"
_MAX_ROUNDS = 8  # mistakes often hide behind each other, so one look is not enough
_CLOUD_TOKENS = 24_000  # code in one question to a model at a service
_ANSWER_TOKENS = 1_600
_ASK_SECONDS = 600
_MAX_IDLE = 2
_MAX_TASK_FILES = 60
_MAX_OPEN = 12


class FinishChecks:
    """The checks of one message."""

    def __init__(
        self, config: HarnessConfig, layout: WorkspaceLayout, session: SessionInfo, cancel: asyncio.Event | None = None
    ) -> None:
        self.config = config
        self.cancel = cancel or asyncio.Event()
        self.root = layout.workspace_root.resolve()
        self._chat_began = session.created_at
        self.book = RuleBook.load(layout.session_paths(session.id).session_dir / "rules.json")
        self._start()

    def _start(self) -> None:
        self.changed: set[str] = set()
        self.good_files: set[str] = set()  # what a page used that ran without a mistake
        self._before: dict[str, str | None] = {}
        self._news = False  # something changed since the last look
        self._told: set[str] = set()
        self._rounds = 0
        self._goes_on = False
        self._compared = False
        self._idle = 0  # notes about rules in a row after which nothing was changed
        self._at_last_note: tuple[int, ...] = ()

    def begin(self, message: str, turn: int = 0, cancel: asyncio.Event | None = None) -> None:
        """Read a new message of the user."""
        self._start()
        self.cancel = cancel or self.cancel
        if os.environ.get(OFF_ENV):
            return
        if self.config.rule_check:
            self.book.take(message, turn)
        self._goes_on = self.book.goes_on(message)
        if self._goes_on:
            # The last message can have ended at any step, so the whole task is looked at, also without a change
            names = [n for n in self.book.files or self._files_of_this_chat() if (self.root / n).is_file()]
            self.book.note_files(names, () if self.book.files else names)
            for name in set(names) - set(self.book.made):
                self._before[name] = (self.root / name).read_text("utf-8", "replace")
            self.changed, self._news = set(names), bool(names)

    def _files_of_this_chat(self) -> list[str]:
        """The code files that were written since the chat began, for a chat whose list was never kept."""
        try:
            began = datetime.fromisoformat(self._chat_began).timestamp()
        except ValueError:
            return []
        found = [
            Path(entry.path).relative_to(self.root).as_posix()
            for entry in walk(self.root)
            if Path(entry.name).suffix.lower() in CODE_SUFFIXES and entry.stat().st_mtime >= began
        ]
        return found if len(found) <= _MAX_TASK_FILES else []

    async def still_open(self) -> str:
        """What the app found before and nobody has repaired, for the start of a message such as "continue"."""
        if not self._goes_on or not self.changed:
            return ""
        missing = await asyncio.to_thread(self._missing, await asyncio.to_thread(self._files))
        rules = [f"{rule.text} ({rule.why})" if rule.why else rule.text for rule in self.book.open if rule.seen]
        lines = [*missing, *self.book.page, *rules][:_MAX_OPEN]
        if not lines:
            return ""
        return "[Still open. The app found this in your work so far. Begin with it]\n" + "\n".join(f"- {line}" for line in lines)

    # ------------------------------------------------------------------ what was changed

    def _name(self, path: str) -> str | None:
        """The name inside the project, or nothing for a file somewhere else."""
        full = Path(path).expanduser()
        full = (full if full.is_absolute() else self.root / full).resolve()
        return full.relative_to(self.root).as_posix() if full.is_relative_to(self.root) else None

    def before_edit(self, path: str) -> None:
        """Keep what a file held before the model touched it for the first time."""
        name = self._name(path) if path else None
        if name is None or name in self._before:
            return
        try:
            self._before[name] = (self.root / name).read_text("utf-8")
        except (OSError, UnicodeDecodeError):
            self._before[name] = None

    def after_change(self, paths: Iterable[str]) -> None:
        """Note which files the model has changed."""
        for path in paths:
            name = self._name(path) if path else None
            if name and Path(name).suffix.lower() in CODE_SUFFIXES:
                self._before.setdefault(name, None)
                self.changed.add(name)
                self._news = True
        if self.changed:
            self.book.note_files(self.changed, [name for name in self.changed if self._before.get(name) is None])

    # ------------------------------------------------------------------ the code

    async def look(self) -> AsyncIterator[StreamEvent | Note]:
        """Look for names that are missing, and open the page. Yields a note if something is wrong."""
        if not self._news or self._rounds >= _MAX_ROUNDS or os.environ.get(OFF_ENV):
            return
        self._news = False
        self._rounds += 1
        files = await asyncio.to_thread(self._files)
        missing = await asyncio.to_thread(self._missing, files)
        if missing and self._is_new(missing):
            count = "1 mistake" if len(missing) == 1 else f"{len(missing)} mistakes"
            said = "\n".join(f"- {line}" for line in missing)
            text = f"The app read the files of this task. They cannot run like this:\n{said}\n\nRepair that now."
            yield Note(f"Checked the names: {count}", text)
            return
        if not self.config.page_check:
            return
        check = await asyncio.to_thread(name_check.NameCheck, self.root, [*sorted(self.changed), *files])
        for page in page_check.pages_to_open(check, self.changed):
            if self.cancel.is_set():
                return
            yield StreamEvent(type="status", data={"stage": "tests", "label": f"Opening {page}"})
            report = await self._unless_stopped(page_check.look(self.root, page))
            if report is None:
                return
            self.book.note_page(report.mistakes)
            if not report.good and self._is_new(report.mistakes):
                yield Note(report.for_user, report.for_model)
                return
            if report.good:
                self.good_files |= {page} | check.used_by(page)
                yield StreamEvent(type="test_check", data={"good": True, "for_user": report.for_user})

    async def _unless_stopped(self, work: Coroutine[Any, Any, _T]) -> _T | None:
        """Wait for something, but not after the user has pressed Stop."""
        task, stop = asyncio.ensure_future(work), asyncio.ensure_future(self.cancel.wait())
        try:
            await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
            return task.result() if task.done() else None
        finally:
            task.cancel()
            stop.cancel()
            await asyncio.gather(task, stop, return_exceptions=True)

    def _files(self) -> list[str]:
        return sorted(Path(entry.path).relative_to(self.root).as_posix() for entry in walk(self.root))

    def _missing(self, files: list[str]) -> list[str]:
        try:
            return name_check.missing_names(self.root, files, self.changed, self._before)
        except Exception:  # the check must never get in the way of the work
            return []

    def _is_new(self, lines: list[str]) -> bool:
        """The same thing is said only once. If it stays, the model has a reason, or cannot do it."""
        text = "\n".join(lines)
        if text in self._told:
            return False
        self._told.add(text)
        return True

    # ------------------------------------------------------------------ the rules

    @property
    def compares(self) -> bool:
        """Return whether the work should be compared with the task now."""
        return (
            self.config.rule_check
            and not os.environ.get(OFF_ENV)
            and (self.book.active or self.book.waiting)
            and bool(self.changed)
        )

    @property
    def left_over(self) -> str:
        """Say which rules the model could not do, once it has had its tries, or does nothing any more."""
        done_trying = self._idle >= _MAX_IDLE or not self.book.active
        return self.book.still_open if self._compared and self.book.open and done_trying else ""

    async def compare(
        self, adapter: BaseProviderAdapter, session: SessionInfo, context_length: int | None
    ) -> AsyncIterator[StreamEvent | Note]:
        """Compare the work with the rules of the task. Yields a note with the next ones to do."""
        away = adapter.is_away(session.active_model_id)
        tokens = _CLOUD_TOKENS if away else max(2_000, int((context_length or 8_192) * 0.55) - _ANSWER_TOKENS)
        total = len(self.book.due(self.root))

        async def ask(prompt: str) -> str:
            return await self._ask(adapter, session, prompt)

        yield self._comparing(0, total)
        every = [n for n in await asyncio.to_thread(self._files) if Path(n).suffix.lower() in CODE_SUFFIXES]
        async with aclosing(self.book.compare(self.root, ask, tokens, every)) as steps:
            async for done in steps:
                if self.cancel.is_set():
                    return
                yield self._comparing(done, total)
        if not any(rule.seen for rule in self.book.rules):
            return  # the model did not understand the question
        now = self._state()
        self._idle = self._idle + 1 if self._compared and now == self._at_last_note else 0
        self._compared, self._at_last_note = True, now
        if self._idle < _MAX_IDLE and (note := self.book.next_note()):
            yield note
        else:
            yield StreamEvent(type="test_check", data={"good": not self.book.open, "for_user": self.book.for_user})

    def _state(self) -> tuple[int, ...]:
        """Something that differs as soon as one of the files was written again."""
        return tuple(p.stat().st_mtime_ns if (p := self.root / name).is_file() else 0 for name in self.book.files)

    @staticmethod
    def _comparing(done: int, total: int) -> StreamEvent:
        label = f"Comparing with your task: {done} of {total} rules" if total else "Comparing with your task"
        return StreamEvent(type="status", data={"stage": "tests", "label": label})

    async def _ask(self, adapter: BaseProviderAdapter, session: SessionInfo, prompt: str) -> str:
        """One question beside the chat, without tools. Empty means that it did not work."""
        from harnass.engine.loop import until_cancelled  # which needs this module

        model = session.active_model_id
        dialect = ModelDialectRegistry.detect(model)
        request = ProviderRequest(
            model_id=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=_ANSWER_TOKENS,
            temperature=0.1,
            reasoning_mode=ReasoningMode.FAST,
            dialect=dialect,
            extra_body=ModelDialectRegistry.build_reasoning_extra_body(model, ReasoningMode.FAST, reasoning_level="off"),
            session_id=session.id,
        )
        written: list[str] = []

        async def collect() -> None:
            stream = adapter.stream_chat(request, self.cancel)
            async with aclosing(until_cancelled(stream, self.cancel)) as chunks:
                async for chunk in chunks:
                    written.append(chunk.content_delta)

        try:
            await asyncio.wait_for(collect(), _ASK_SECONDS)
        except (ProviderError, TimeoutError, OSError):
            return ""
        answer = "".join(written)
        return parse_model_output(answer, dialect=dialect).content or answer
