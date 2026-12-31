"""Works on the messages of a session: asks the model, runs its tools, and stops when it goes in circles."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Collection
from typing import TYPE_CHECKING

from harnass.config import HarnessConfig
from harnass.engine.archive import ChunkArchiver
from harnass.engine.extra_tools import EXTRA_TOOLS
from harnass.engine.tool_schemas import MUTATING_TOOLS, tool_name
from harnass.engine.turn.run import run
from harnass.engine.turn.state import Turn
from harnass.letters import whole
from harnass.models import Attachment, SessionInfo, StreamEvent, ToolCall, ToolExecutionResult
from harnass.providers.base import BaseProviderAdapter
from harnass.scrubber import SecretScrubber
from harnass.storage import SessionStore, WorkspaceLayout

ToolHandler = Callable[[ToolCall], Awaitable[ToolExecutionResult]]
if TYPE_CHECKING:  # it needs the tools, which need this module
    from harnass.engine.answer_tests import AnswerTests
    from harnass.engine.finish_checks import FinishChecks
    from harnass.engine.second_look import Reviewer


class AgentLoop:
    """Executes multi-step streaming model turns with deterministic safety guards."""

    def __init__(
        self,
        *,
        config: HarnessConfig,
        layout: WorkspaceLayout,
        store: SessionStore,
        adapter: BaseProviderAdapter,
        tool_handlers: dict[str, ToolHandler] | None = None,
    ) -> None:
        self.config = config
        self.layout = layout
        self.store = store
        self.adapter = adapter
        self.tool_handlers: dict[str, ToolHandler] = dict(tool_handlers or {})
        self.archiver = ChunkArchiver(config=config, store=store)
        self.answer_tests: AnswerTests | None = None  # set where the tests run after an answer
        self.finish_checks: FinishChecks | None = None  # set where the app looks at finished work itself
        self.reviewer: Reviewer | None = None  # set where an answer that changed code gets a second look
        # Tells whether a session has a dev server, which the user can also start by hand
        self.has_server: Callable[[str], bool] = lambda _: False

    def register_tool(self, name: str, handler: ToolHandler) -> None:
        """Register or override an async tool handler."""
        self.tool_handlers[name] = handler

    def run_turn(
        self,
        *,
        session: SessionInfo,
        user_text: str,
        cancel_event: asyncio.Event | None = None,
        forced_skill: str | None = None,
        plan_mode: bool = False,
        engine_context_length: int | None = None,
        attachments: list[Attachment] | None = None,
        name: str | None = None,
        about: str = "",
        closing: str = "",
    ) -> AsyncIterator[StreamEvent]:
        """Run one user turn (potentially multi-step tool loop) and yield SSE events.

        `name`, `about` and `closing` are for the messages of a long job: `name` is the kind of message,
        `about` the part that picks the skill and what comes back from earlier, and `closing` is what the
        model reads last, behind the skill.
        """
        return run(
            Turn(
                loop=self,
                session=session,
                user_text=user_text,
                cancel=cancel_event,
                forced_skill=forced_skill,
                plan_mode=plan_mode,
                context_length=engine_context_length,
                attachments=attachments,
                name=name,
                about=about,
                closing=closing,
            )
        )

    async def run_tool(
        self,
        tc: ToolCall,
        session: SessionInfo,
        cancel_event: asyncio.Event | None,
        extra: Collection[str],
        *,
        data_enabled: bool = False,
    ) -> ToolExecutionResult:
        """Execute one call, honouring Stop while always returning a result for the history.

        Calls that have not started are skipped. Read-only ones and those to other programs are
        abandoned. Edits and commands are left to finish: `exec_cmd` watches the event itself to
        clean up first.
        """
        stopped = ToolExecutionResult(
            tool_call_id=tc.id,
            tool_name=tc.name,
            ok=False,
            output="",
            error="Stopped by the user before this tool finished.",
            is_mutating=tc.name in MUTATING_TOOLS,
        )
        if cancel_event is not None and cancel_event.is_set():
            return stopped
        work = self._execute_tool(
            tc,
            session.web_enabled,
            chat_only=session.chat_only,
            shell_enabled=session.shell_enabled,
            data_enabled=data_enabled,
            extra=extra,
        )
        if cancel_event is None or tc.name in MUTATING_TOOLS:
            return await work

        tool_task = asyncio.create_task(work)
        stop_task = asyncio.create_task(cancel_event.wait())
        try:
            await asyncio.wait({tool_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
            return tool_task.result() if tool_task.done() else stopped
        finally:
            tool_task.cancel()
            stop_task.cancel()
            await asyncio.gather(tool_task, stop_task, return_exceptions=True)

    async def _execute_tool(
        self,
        tc: ToolCall,
        web_enabled: bool,
        *,
        chat_only: bool = False,
        shell_enabled: bool = False,
        data_enabled: bool = False,
        extra: Collection[str] = (),
    ) -> ToolExecutionResult:
        """Dispatch a single tool call with Chat-only/Web gating and error safety.

        `extra` are the names of the session's tools from MCP servers.
        """
        canon = tool_name(tc.name)
        allowed_in_chat = (
            canon == "web"
            or tc.name in extra
            or (shell_enabled and canon == "run")
            or (data_enabled and canon == "analyze")
        )
        if chat_only and not allowed_in_chat:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=(
                    "Workspace and terminal tools are disabled in Chat-only mode. "
                    "Answer the user directly without calling file or shell tools."
                ),
                is_mutating=tc.name in MUTATING_TOOLS,
            )
        if tc.name == "web" and not web_enabled:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error="Web search is currently OFF. Ask user to enable `[Web: ON]` or run `/web`.",
                is_mutating=False,
            )

        name = EXTRA_TOOLS if tc.name in extra else tc.name
        handler = self.tool_handlers.get(name) or self.tool_handlers.get(tool_name(name))
        if handler is None:
            others = "".join(f", {n}" for n in list(extra)[:20])
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"There is no tool `{tc.name}`. Use read, edit, search or run{others}.",
                is_mutating=tc.name in MUTATING_TOOLS,
            )

        try:
            res = await handler(tc)
        except Exception as exc:  # pragma: no cover - defensive boundary
            res = ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"{type(exc).__name__}: {exc}",
                is_mutating=tc.name in MUTATING_TOOLS,
            )

        # Scrub secrets from output/error before returning to LLM or disk
        res.output = whole(SecretScrubber.scrub(res.output))
        if res.error:
            res.error = whole(SecretScrubber.scrub(res.error))
        return res
