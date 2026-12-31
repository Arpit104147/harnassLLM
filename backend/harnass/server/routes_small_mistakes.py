"""Routes for mutation testing by hand: small mistakes in the code that a chat has changed, and what the last run found."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from harnass.config import HarnessConfig, TerminalMode
from harnass.engine import mutation, small_mistakes
from harnass.engine.agents import overlap
from harnass.engine.finish_checks import FinishChecks
from harnass.engine.job import SavedJob
from harnass.engine.project_facts import find_test_command
from harnass.models import SessionInfo, StreamEvent
from harnass.server.live_turns import LiveTurn, LiveTurns
from harnass.server.sessions import find_session
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import Phase2ToolBundle

_AT_WORK = "Small mistakes are being tried in a copy of the project. Stop that or wait for it to finish."


def build_small_mistakes_router(cfg: HarnessConfig, store: SessionStore, bundle: Phase2ToolBundle, turns: LiveTurns) -> APIRouter:
    router = APIRouter()

    def _layout(session: SessionInfo) -> WorkspaceLayout:
        return WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)

    @router.get("/sessions/{session_id}/small-mistakes", response_model=small_mistakes.SmallMistakes | None)
    async def last_small_mistakes(session_id: str) -> small_mistakes.SmallMistakes | None:
        """What the last run in this chat found, if there was one."""
        session = await find_session(store, session_id)
        return await asyncio.to_thread(small_mistakes.last, _layout(session), session_id)

    @router.post("/sessions/{session_id}/small-mistakes")
    async def try_small_mistakes(session_id: str) -> StreamingResponse:
        """Try them now, whatever the settings say. It takes the place of a message, so Stop and questions work the same way."""
        session = await find_session(store, session_id)
        if session.chat_only:
            raise HTTPException(status_code=409, detail="This needs a chat in Code mode.")
        if await _another_writes(session):
            raise HTTPException(status_code=409, detail="Another chat is at work in this folder. Wait for it, or stop it first.")

        async def begin(turn: LiveTurn) -> AsyncIterator[StreamEvent]:
            return _run(session, turn.cancel)

        return turns.stream(await turns.start(session_id, begin, why=_AT_WORK))

    async def _another_writes(session: SessionInfo) -> bool:
        """Whether another chat changes files of this project right now. The copy would hold half of its work."""
        for other in [await store.get_session(id_) for id_ in list(turns.running) if id_ != session.id]:
            if other is None or other.chat_only or other.terminal_mode == TerminalMode.BASIC:
                continue
            if overlap(Path(session.workspace_root), session, Path(other.workspace_root), other):
                return True
        return False

    async def _command(session: SessionInfo, layout: WorkspaceLayout) -> tuple[str, str]:
        """The test command of this chat, and why it may not run. Asks the user where a run of the tests would ask, too."""
        saved = await asyncio.to_thread(SavedJob.load, layout, session.id)
        if saved and saved.job.begun and saved.job.check_command:  # which the user has seen and confirmed with the job
            return saved.job.check_command, ""
        root = layout.workspace_root
        found = await asyncio.to_thread(find_test_command, root)
        if not found:
            return "", ""
        answer = await bundle.permissions.authorize_command(session.id, root, root, found, session.terminal_mode)
        return found, "" if answer.allowed else f"the tests may not run ({found}). {answer.reason}"

    async def _run(session: SessionInfo, cancel: asyncio.Event) -> AsyncIterator[StreamEvent]:
        layout = _layout(session)
        yield StreamEvent(type="status", data={"stage": "small_mistakes", "label": "Mutation testing: looking for the tests"})
        changed = await asyncio.to_thread(small_mistakes.changed_in_chat, layout, session.id)
        command, why_not = await _command(session, layout) if changed else ("", small_mistakes.NOTHING_CHANGED)
        if why_not and not cancel.is_set():
            report = mutation.Report(False, why_not)
            await asyncio.to_thread(small_mistakes.keep, layout, session.id, report)
            yield StreamEvent(type="test_check", data={"good": True, "outcome": "not_checked", "for_user": report.for_user})
        elif not why_not:
            checks = FinishChecks(cfg, layout, session, cancel)
            runs = mutation.terminal_tests(bundle.for_workspace(layout.workspace_root).pty_runner, session)
            async with aclosing(checks.mutate(command, runs, asked_for=changed)) as events:
                async for event in events:
                    yield event
        if cancel.is_set():
            yield StreamEvent(type="aborted", data={"reason": "cancelled_by_user"})
        else:
            yield StreamEvent(type="done", data={})

    return router
