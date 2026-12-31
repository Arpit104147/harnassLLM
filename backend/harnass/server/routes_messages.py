"""The route for a message, and what it takes to begin the answer, a research or a job."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig, ProviderType, ReasoningMode, TerminalMode
from harnass.engine import verification
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.loop import AgentLoop
from harnass.models import Attachment, SessionInfo, StreamEvent
from harnass.providers import BaseProviderAdapter
from harnass.runtime.manager import EngineManager
from harnass.server.live_turns import LiveTurn, LiveTurns
from harnass.server.routes_chats import load_attachments
from harnass.server.routes_job import JobWork
from harnass.server.routes_research import ResearchWork
from harnass.server.sessions import find_session
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import Phase2ToolBundle, wire_code_loop


class ChatTurnRequest(BaseModel):
    """Payload to stream a user message through AgentLoop."""

    message: str
    engine_context_length: int | None = None
    plan_mode: bool = False
    skill: str | None = None
    attachments: list[str] = Field(default_factory=list, max_length=20)
    reasoning_mode: ReasoningMode | None = None
    reasoning_level: str | None = None
    preserve_thinking: bool | None = None
    chat_only: bool | None = None
    # How carefully the work is checked, for this message. Nothing: as in the settings
    verification_level: Literal["auto", "fast", "balanced", "deep", "extreme"] | None = None


class Beginnings:
    """Begins the work of a turn: the answer to a message, a research or a job."""

    def __init__(
        self,
        cfg: HarnessConfig,
        store: SessionStore,
        bundle: Phase2ToolBundle,
        turns: LiveTurns,
        engine_manager: EngineManager,
        get_adapter: Callable[[ProviderType], BaseProviderAdapter],
    ) -> None:
        self._cfg, self._store, self._bundle, self._turns = cfg, store, bundle, turns
        self._engine_manager, self._get_adapter = engine_manager, get_adapter

    def new_loop(
        self,
        turn: LiveTurn,
        session: SessionInfo,
        terminal_mode: TerminalMode | None = None,
        *,
        attach_tests: bool = False,
        config: HarnessConfig | None = None,
    ) -> AgentLoop:
        """Create the loop for a message, with all tools. A mode or settings given here override the usual ones."""
        loop = AgentLoop(
            config=config or self._cfg,
            layout=WorkspaceLayout(Path(session.workspace_root), self._cfg.global_config_dir),
            store=self._store,
            adapter=self._get_adapter(session.provider),
        )

        async def _on_terminal_output(delta: str) -> None:
            await turn.events.put(
                StreamEvent(type="terminal_delta", data={"delta": delta})
            )

        async def _on_explore_step(payload: dict[str, Any]) -> None:
            await turn.events.put(StreamEvent(type="explore_step", data=payload))

        wire_code_loop(
            loop,
            lambda: session,
            self._bundle,
            self._store,
            cancel_event=turn.cancel,
            on_terminal_output=_on_terminal_output,
            on_explore_step=_on_explore_step,
            terminal_mode=terminal_mode,
            attach_tests=attach_tests,
        )
        return loop

    async def answer(
        self, turn: LiveTurn, body: ChatTurnRequest, attachments: list[Attachment]
    ) -> AsyncIterator[StreamEvent]:
        """Apply per-message settings and return the turn's event stream, ready to run."""
        session = await self._store.get_session(turn.session_id)
        if session is None:
            raise LookupError("This chat was deleted.")
        next_mode = body.reasoning_mode
        next_level = body.reasoning_level
        if next_level is not None:
            next_level = ModelDialectRegistry.resolve_reasoning_level(
                session.active_model_id,
                next_mode or session.reasoning_mode,
                next_level,
            )
            if next_mode is None:
                next_mode = ModelDialectRegistry.mode_from_level(next_level)
        if (
            (next_mode is not None and next_mode != session.reasoning_mode)
            or (next_level is not None and next_level != session.reasoning_level)
            or (
                body.preserve_thinking is not None
                and body.preserve_thinking != session.preserve_thinking
            )
            or (
                body.chat_only is not None
                and body.chat_only != session.chat_only
            )
        ):
            session = await self._store.update_session_settings(
                session.id,
                reasoning_mode=next_mode,
                reasoning_level=next_level,
                preserve_thinking=body.preserve_thinking,
                chat_only=body.chat_only,
            )

        # A plan waits for the user's OK, also where edits are allowed
        mode = TerminalMode.BASIC if body.plan_mode and not session.chat_only else None
        adapter = self._get_adapter(session.provider)
        context = body.engine_context_length or (
            self._engine_manager.context_of(session.active_model_id) if session.provider == ProviderType.LLAMA_CPP else None
        )
        decision = verification.decide(
            body.verification_level or self._cfg.verification_level,
            body.message,
            context_length=context,
            online=adapter.is_away(session.active_model_id),
        )
        config = verification.applied(self._cfg, decision.level)
        loop = self.new_loop(turn, session, mode, attach_tests=True, config=config)
        events = loop.run_turn(
            session=session,
            attachments=attachments,
            user_text=body.message,
            cancel_event=turn.cancel,
            forced_skill=body.skill,
            plan_mode=body.plan_mode,
            # The app does not know it yet if this message is what loads the model
            engine_context_length=context,
        )
        return _after(decision.note, events) if decision.note and not session.chat_only else events

    async def start_research(self, session_id: str, work: ResearchWork) -> StreamingResponse:
        """Let a research take the place of a message, so that Stop works the same way."""

        async def begin(turn: LiveTurn) -> AsyncIterator[StreamEvent]:
            return work(turn.cancel)

        return self._turns.stream(await self._turns.start(session_id, begin, job="The research is running. Stop it first."))

    async def start_job(self, session_id: str, work: JobWork) -> StreamingResponse:
        """Let a job take the place of a message, so that Stop and questions work the same way."""

        async def begin(turn: LiveTurn) -> AsyncIterator[StreamEvent]:
            def new_loop(session: SessionInfo, mode: TerminalMode | None, config: HarnessConfig | None = None) -> AgentLoop:
                return self.new_loop(turn, session, mode, config=config)

            return work(new_loop, turn.cancel)

        return self._turns.stream(await self._turns.start(session_id, begin, job="The job is running. Pause it first."))


async def _after(note: str, events: AsyncIterator[StreamEvent]) -> AsyncIterator[StreamEvent]:
    """Say first that more checks could help, then pass on the answer."""
    yield StreamEvent(type="test_check", data={"good": True, "outcome": "not_checked", "for_user": note})
    async with aclosing(events) as answer:
        async for event in answer:
            yield event


def build_messages_router(cfg: HarnessConfig, store: SessionStore, turns: LiveTurns, beginnings: Beginnings) -> APIRouter:
    router = APIRouter()

    @router.post("/sessions/{session_id}/chat")
    async def chat_stream(session_id: str, body: ChatTurnRequest) -> StreamingResponse:
        session = await find_session(store, session_id)
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        folder = ws_layout.session_paths(session_id).attachments_dir
        attachments = load_attachments(folder, body.attachments)
        return turns.stream(
            await turns.start(session_id, lambda turn: beginnings.answer(turn, body, attachments))
        )

    return router
