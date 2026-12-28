"""The route for a message, and what it takes to begin the answer, a research or a job."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig, ProviderType, ReasoningMode, TerminalMode
from harnass.engine.animation_runner import AnimationRunner, asks_for_animation
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.loop import AgentLoop
from harnass.engine.research_runner import Web
from harnass.models import Attachment, SessionInfo, StreamEvent
from harnass.providers import BaseProviderAdapter
from harnass.runtime.manager import EngineManager
from harnass.server.live_turns import LiveTurn, LiveTurns
from harnass.server.routes_chats import load_attachments
from harnass.server.routes_job import JobWork
from harnass.server.routes_research import PublicWeb, ResearchWork
from harnass.server.sessions import find_session
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import Phase2ToolBundle, wire_code_loop


class ChatTurnRequest(BaseModel):
    """Payload to stream a user message through AgentLoop."""

    message: str
    engine_context_length: int | None = None
    plan_mode: bool = False
    skill: str | None = None
    # Explain it with an animation instead of a text. Only in Chat. Without a yes or no, the words decide
    animation: bool | None = None
    attachments: list[str] = Field(default_factory=list, max_length=20)
    reasoning_mode: ReasoningMode | None = None
    reasoning_level: str | None = None
    preserve_thinking: bool | None = None
    chat_only: bool | None = None
    voice_mode: bool = False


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
        research_web: Web | None,
    ) -> None:
        self._cfg, self._store, self._bundle, self._turns = cfg, store, bundle, turns
        self._engine_manager, self._get_adapter, self._research_web = engine_manager, get_adapter, research_web

    def new_loop(
        self,
        turn: LiveTurn,
        session: SessionInfo,
        terminal_mode: TerminalMode | None = None,
        *,
        attach_tests: bool = False,
    ) -> AgentLoop:
        """Create the loop for a message, with all tools. A mode given here overrides the session's."""
        loop = AgentLoop(
            config=self._cfg,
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

        if session.chat_only and (body.animation or (body.animation is None and asks_for_animation(body.message) and all(a.kind != "image" for a in attachments))):
            root = Path(session.workspace_root)
            web = self._research_web or PublicWeb(self._bundle.for_workspace(root).web_tools.fetch_page)
            return AnimationRunner(
                adapter=self._get_adapter(session.provider),
                session=session,
                store=self._store,
                layout=WorkspaceLayout(root, self._cfg.global_config_dir),
                cancel=turn.cancel,
                web=web if session.web_enabled else None,
            ).run(body.message, attachments)
        # A plan waits for the user's OK, also where edits are allowed
        mode = TerminalMode.BASIC if body.plan_mode and not session.chat_only else None
        loop = self.new_loop(turn, session, mode, attach_tests=True)
        return loop.run_turn(
            session=session,
            attachments=attachments,
            user_text=body.message,
            cancel_event=turn.cancel,
            forced_skill=body.skill,
            plan_mode=body.plan_mode,
            voice_mode=body.voice_mode,
            # The app does not know it yet if this message is what loads the model
            engine_context_length=body.engine_context_length
            or (
                self._engine_manager.context_of(session.active_model_id)
                if session.provider == ProviderType.LLAMA_CPP
                else None
            ),
        )

    async def start_research(self, session_id: str, work: ResearchWork) -> StreamingResponse:
        """Let a research take the place of a message, so that Stop works the same way."""

        async def begin(turn: LiveTurn) -> AsyncIterator[StreamEvent]:
            return work(turn.cancel)

        return self._turns.stream(await self._turns.start(session_id, begin, job="The research is running. Stop it first."))

    async def start_job(self, session_id: str, work: JobWork) -> StreamingResponse:
        """Let a job take the place of a message, so that Stop and questions work the same way."""

        async def begin(turn: LiveTurn) -> AsyncIterator[StreamEvent]:
            return work(lambda session, mode: self.new_loop(turn, session, mode), turn.cancel)

        return self._turns.stream(await self._turns.start(session_id, begin, job="The job is running. Pause it first."))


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
