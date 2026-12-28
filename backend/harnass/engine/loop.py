"""Multi-step agent loop with read/write scheduling, mistake reflection, and doom-loop breaker."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection
from contextlib import aclosing
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from harnass.config import HarnessConfig, ProviderType, RolloverMode, TerminalMode
from harnass.engine import chat_grounding, code_craft, doc_lookup, doc_text, memory as mem, task_list, token_scale
from harnass.engine.archive import (
    ChunkArchiver,
    apply_pruned_tool_stubs,
    build_archive_manifest,
    chat_limits,
    prune_intra_turn_tool_outputs,
    trim_stale_thinking_turns,
)
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.extra_tools import EXTRA_TOOLS
from harnass.engine.parser import StreamSegmenter, parse_model_output, take_written_calls, what_is_written
from harnass.engine.progress import TurnProgress, call_signature, changed_a_file
from harnass.engine.prompt import (
    AssembledPrompt,
    PromptAssembler,
    estimate_tokens,
    scale_context_breakdown,
    format_handoff_block,
)
from harnass.engine.recall import find_earlier
from harnass.engine.repeats import Brake, mend_call, without_repeats
from harnass.engine.skill_choice import asks_for_change, choose_skills
from harnass.engine.skill_router import Situation, last_step_failed
from harnass.engine.skills import SkillRegistry
from harnass.engine.tool_schemas import COMMAND_TOOLS, MUTATING_TOOLS, READ_ONLY_TOOLS, tool_name
from harnass.engine.worklog import WorklogManager
from harnass.models import (
    ACT_NOW,
    CRAFT_REVIEW,
    JOB_CHECK,
    JOB_TASK,
    TEST_CHECK,
    VERIFY_EDIT,
    AnswerTiming,
    Attachment,
    DocumentSource,
    ChatMessage,
    SessionInfo,
    StepRecord,
    StreamEvent,
    TelemetrySnapshot,
    ToolCall,
    ToolExecutionResult,
)
from harnass.providers.base import (
    BaseProviderAdapter,
    EngineTiming,
    ProviderError,
    ProviderRequest,
)
from harnass.scrubber import SecretScrubber
from harnass.storage import SessionStore, TranscriptLogger, WorkspaceLayout


ToolHandler = Callable[[ToolCall], Awaitable[ToolExecutionResult]]
if TYPE_CHECKING:  # it needs the tools, which need this module
    from harnass.engine.answer_tests import AnswerTests
    from harnass.engine.finish_checks import FinishChecks

_T = TypeVar("_T")

# Tokens per second each model last read prompts with, to estimate the next wait
_READ_SPEED: dict[str, float] = {}

# Why the app ended a message before the model was done. The user reads this below the answer
_STOP_REASONS = {
    "max_steps_per_turn": "Stopped after {steps} steps.",
    "circling": "Stopped, because it was going in circles.",
    "doom_loop_breaker": "Stopped, because the same error kept coming back.",
    "only_thought": "Stopped, because the model only thought and gave no answer.",
    "repeats": "Stopped, because the model wrote the same lines again and again.",
}
_KEPT_ONCE = "[You wrote the same lines again and again. The app stopped that and kept them once. Look at the end of the file, and go on.]"

# IDs made up by the inline tool-call parsers, which count from zero on every step
_EDIT_TOOLS = MUTATING_TOOLS - COMMAND_TOOLS
_MAX_BROKEN_OFF = 5
_MOST_COUNTS = 4  # how often the steps are counted again, because the app itself found more to do
_TELL_EVERY_S = 0.4  # how often the screen hears how far a file is
_PARSER_CALL_ID_RE = re.compile(r"call_(?:gemma_|qwen_xml_|glm_)?\d+")


def _with_unique_ids(
    calls: list[ToolCall], *, turn: int, step: int, seen: set[str]
) -> list[ToolCall]:
    """Give every call an ID that is unique in the chat, adding them to `seen`.

    Results, pruned-output stubs and the UI all look calls up by ID. When two steps share
    one, the model gets an old result in place of the new one.
    """
    unique: list[ToolCall] = []
    for idx, tc in enumerate(calls):
        if not tc.id or tc.id in seen or _PARSER_CALL_ID_RE.fullmatch(tc.id):
            tc = tc.model_copy(update={"id": f"call_t{turn}_s{step}_{idx}"})
        seen.add(tc.id)
        unique.append(tc)
    return unique


async def until_cancelled(
    stream: AsyncIterator[_T], cancel_event: asyncio.Event | None
) -> AsyncIterator[_T]:
    """Relay `stream`, but end as soon as the user presses Stop.

    An engine can stay silent for minutes while it reads a long prompt, so checking the
    event only when a chunk arrives would leave Stop hanging until the first token.
    """
    items: asyncio.Queue[_T | Exception | None] = asyncio.Queue()

    async def _pump() -> None:
        try:
            async for item in stream:
                items.put_nowait(item)
        except Exception as exc:
            items.put_nowait(exc)
        else:
            items.put_nowait(None)

    async def _watch_for_stop() -> None:
        if cancel_event is not None:
            await cancel_event.wait()
            items.put_nowait(None)

    tasks = [asyncio.create_task(_pump()), asyncio.create_task(_watch_for_stop())]
    try:
        while (item := await items.get()) is not None:
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        # Cancelling the pump also closes the engine connection, which stops generation there
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


_ACT_NOW_TEXT = (
    "[If you have not made this change yet, make it now with edit. A description does not reach the files. "
    "If it is made or nothing has to change, say so in one sentence.]"
)
_WROTE_THE_SAME_TEXT = (
    "You wrote the same lines again and again, so the app stopped you. "
    "Make the next call now, or give a short answer if everything is done."
)
_ONLY_THOUGHT_TEXT = "You only thought, and gave no answer and made no call. Make the next call now, or give the answer."
_LAST_WARNING_TEXT = (
    "[The same mistake keeps coming back. Read the error word by word, and do something different now. "
    "If it comes once more, the app stops here.]"
)
_VERIFY_EDIT_TEXT = (
    "[Verify changes] You edited code files without running a check after your last edit. "
    "Use `run` once to verify they compile, import, or execute cleanly before finishing."
)
_VERIFY_EDIT_SUFFIXES = code_craft.CODE_SUFFIXES | {
    ".sh",
    ".bash",
    ".sql",
    ".html",
    ".css",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
}
_VERIFY_EDIT_FILENAMES = frozenset({"Dockerfile", "Makefile"})


def _is_verifiable_code_path(raw_path: str) -> bool:
    name = Path(raw_path.strip())
    return name.name in _VERIFY_EDIT_FILENAMES or name.suffix.lower() in _VERIFY_EDIT_SUFFIXES
# Four more tools are much to read, so a model only gets them when the talk is about a running app
_WANTS_SERVER_RE = re.compile(
    r"\b(?:dev(?:elopment)? ?-?server|web ?server|localhost|(?:npm|pnpm|yarn|bun) (?:run )?(?:dev|start|serve)|vite"
    r"|uvicorn|gunicorn|runserver|flask run|http\.server|streamlit|(?:hot|live) ?-?reload)\b"
    r"|\b(?:start|run|launch|serve|open|preview) (?:up )?(?:the |my |our |this |it as an? )?(?:\w+ )?"
    r"(?:app|site|website|web ?page|frontend|server)\b",
    re.IGNORECASE,
)
_CRAFT_REVIEW_TEXT = (
    "[Code craft review] Look over the files you just changed once for: "
    "(1) duplicated logic or missed helper reuse, (2) oversized functions or deep nesting, "
    "(3) naming and repo conventions, (4) leftover stubs or unhandled errors. "
    "Fix any clear issue now, or confirm cleanly in one sentence if everything looks idiomatic."
)
_CRAFT_REVIEW_MIN_FILES = 2
_CRAFT_REVIEW_MIN_LINES = 40


def _error_signature(res: ToolExecutionResult) -> str:
    """Normalize an error string into a short stable signature."""
    raw = (res.error or res.output or "unknown_error").strip().splitlines()
    first = raw[0][:160] if raw else "unknown_error"
    return f"{res.tool_name}:{first}"


def _right_name_hint(output: str) -> str:
    """Say so if a missing program such as `python` exists as `python3`."""
    missing = re.search(r"(\w+): command not found", output)
    if missing and shutil.which(f"{missing[1]}3"):
        return f"This computer has `{missing[1]}3`, not `{missing[1]}`."
    return ""


def _targeted_recovery_hint(res: ToolExecutionResult) -> str:
    """Return a concise actionable hint alongside mistake reflection (0 extra turns)."""
    err = res.error or ""
    if "Re-read anchors:\n" in err:
        return " Use the fresh `line:hash` anchors shown above."
    if "has not been read yet" in err or "changed on disk" in err:
        return " Read the target lines before editing."
    if "syntax check rejected" in err or "SyntaxError" in err:
        return f" Fix the reported line syntax and retry `{res.tool_name}`."
    if right_name := _right_name_hint(err):
        return f" {right_name}"
    if re.search(r"/(?:workspace|app|project|repo)\b.*No such file", err):
        return " You are already in the project folder. Use relative paths."
    if "File not found" in err:
        return " Use a suggested match, or search for the name with a pattern like *name*."
    return ""


_TITLE_GREETING_RE = re.compile(
    r"^(?:(?:hi|hello|hey|yo|greetings)(?:\s+there)?[\s,!.?:-]+)+",
    re.IGNORECASE,
)
_TITLE_LEAD_IN_RE = re.compile(
    r"^(?:(?:can|could|would|will)\s+you(?:\s+please)?|please|help\s+me(?:\s+to)?|i\s+(?:want|need)\s+(?:you\s+)?to|tell\s+me(?:\s+about)?)\s+",
    re.IGNORECASE,
)


def derive_session_title(prompt_text: str, max_len: int = 48) -> str:
    """Build a concise chat title from the user's first message (0 LLM tokens)."""
    cleaned = prompt_text.strip()
    if cleaned.startswith("/plan "):
        cleaned = cleaned[6:].strip()
    elif cleaned.startswith("/job "):
        cleaned = cleaned[5:].strip()
    elif cleaned.startswith("/skill "):
        parts = cleaned[7:].strip().split(None, 1)
        cleaned = parts[1] if len(parts) == 2 else cleaned
    first_line = next((ln.strip() for ln in cleaned.splitlines() if ln.strip()), "")
    collapsed = " ".join(first_line.split()).lstrip("#>*- ").strip()
    if not collapsed:
        return "New Session"
    shortened = _TITLE_GREETING_RE.sub("", collapsed).strip()
    shortened = _TITLE_LEAD_IN_RE.sub("", shortened).strip()
    candidate = shortened or collapsed
    candidate = candidate.rstrip("?!.,;:") or candidate
    if candidate and candidate[0].islower():
        candidate = candidate[0].upper() + candidate[1:]
    if len(candidate) <= max_len:
        return candidate
    cut = candidate[: max_len - 1].rsplit(" ", 1)[0].strip()
    return f"{cut or candidate[: max_len - 1]}..."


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
        # Tells whether a session has a dev server, which the user can also start by hand
        self.has_server: Callable[[str], bool] = lambda _: False

    def register_tool(self, name: str, handler: ToolHandler) -> None:
        """Register or override an async tool handler."""
        self.tool_handlers[name] = handler

    async def _persist_message(
        self,
        transcript_path: Path,
        session_id: str,
        message: ChatMessage,
        turn_index: int,
    ) -> int:
        """Persist message atomically in SQLite and append to scrubbed transcript.jsonl."""
        message_id = await self.store.append_message(session_id, message, turn_index)
        TranscriptLogger.append_message(transcript_path, turn_index, message)
        return message_id

    async def _record_stop(
        self,
        *,
        session: SessionInfo,
        paths: Any,
        turn_index: int,
        stopped_by: str,
        steps: int,
        content: str = "",
        reason: str = "",
    ) -> StreamEvent:
        """Save why the app ended this message, and return the event that says so."""
        reason = reason or _STOP_REASONS[stopped_by].format(steps=steps)
        stop_msg = ChatMessage(
            role="assistant",
            name="stream_stopped",
            content=f"[{reason}]",
            model_id=session.active_model_id,
        )
        await self._persist_message(paths.transcript_path, session.id, stop_msg, turn_index)
        return StreamEvent(
            type="done",
            data={
                "content": content,
                "stopped_by": stopped_by,
                "message": reason,
                "steps_executed": steps,
            },
        )

    async def _give_back(self, session: SessionInfo, paths: Any, turn_index: int, found: Any) -> StreamEvent:
        """Tell the model what the app found in its work, and return the event that says so."""
        content = f"{found.for_user}\n\n{found.for_model}"
        note = ChatMessage(role="user", name=TEST_CHECK, content=content, model_id=session.active_model_id)
        await self._persist_message(paths.transcript_path, session.id, note, turn_index)
        return StreamEvent(
            type="test_check", data={"good": False, "for_user": found.for_user, "detail": SecretScrubber.scrub(found.for_model)}
        )

    async def _record_stream_error(
        self,
        *,
        session: SessionInfo,
        user_text: str,
        paths: Any,
        ws_layout: WorkspaceLayout,
        recent_steps: list[StepRecord],
        message: str,
        turn_index: int | None = None,
        partial_content: str = "",
        partial_thinking: str = "",
    ) -> StreamEvent:
        """Log a failed engine stream to SQLite + WORKLOG and emit an error event."""
        step_num = await self.store.next_step_number(session.id)
        err_step = StepRecord(
            step_number=step_num,
            model_id=session.active_model_id,
            intent=user_text[:120],
            action="provider_stream",
            target=session.active_model_id,
            status="ERROR",
            error_snippet=message,
        )
        await self.store.append_step(session.id, err_step)
        WorklogManager.append_step(
            paths.worklog_path, ws_layout.handoff_path, err_step, recent_steps
        )
        if turn_index is not None:
            err_body = f"[Stream error: {message}]"
            full_content = (
                f"{partial_content.strip()}\n\n{err_body}"
                if partial_content.strip()
                else err_body
            )
            think_toks = (
                estimate_tokens(partial_thinking) if partial_thinking.strip() else None
            )
            err_msg = ChatMessage(
                role="assistant",
                name="stream_error",
                content=full_content,
                thinking=partial_thinking,
                thinking_tokens=think_toks,
                model_id=session.active_model_id,
            )
            await self._persist_message(
                paths.transcript_path, session.id, err_msg, turn_index
            )
        return StreamEvent(type="error", data={"message": message})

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
        res.output = SecretScrubber.scrub(res.output)
        if res.error:
            res.error = SecretScrubber.scrub(res.error)
        return res

    async def _run_tool(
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

    async def run_turn(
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
        voice_mode: bool = False,
    ) -> AsyncIterator[StreamEvent]:
        """Run one user turn (potentially multi-step tool loop) and yield SSE events.

        The last three are for the messages of a long job: `name` is the kind of message, `about`
        the part that picks the skill and what comes back from earlier, and `closing` is what the
        model reads last, behind the skill.
        """
        in_job = name in (JOB_TASK, JOB_CHECK)
        workspace_root = Path(session.workspace_root)
        ws_layout = WorkspaceLayout(workspace_root, self.layout.global_config_dir)
        paths = ws_layout.session_paths(session.id)
        dialect = ModelDialectRegistry.detect(session.active_model_id)
        basis = PromptAssembler.basis(self.config, ws_layout, session)

        # Check if model switched since previous turn/step for seamless handoff
        prior_messages = await self.store.get_active_messages(session.id)
        last_assistant_model = next(
            (
                m.model_id
                for m in reversed(prior_messages)
                if m.role == "assistant" and m.model_id
            ),
            None,
        )
        recent_steps = await self.store.get_recent_steps(session.id, limit=8)
        prev_model = last_assistant_model or (
            recent_steps[-1].model_id if recent_steps else None
        )
        handoff_block = ""
        # A task starts with a clean slate, also if a bigger model made the plan
        model_switched = bool(prev_model and prev_model != session.active_model_id) and name != JOB_TASK
        if model_switched and session.chat_only and prev_model:
            handoff_block = (
                f"[MODEL SWITCH FROM `{prev_model}`] Continue the conversation naturally."
            )
        elif model_switched and recent_steps and prev_model:
            handoff_block = format_handoff_block(
                recent_steps, previous_model=prev_model
            )
        elif model_switched and prev_model:
            handoff_block = (
                f"[MODEL HANDOFF FROM `{prev_model}`] "
                "Continue the active task; check `.harness/HANDOFF.md` if needed."
            )

        if model_switched and handoff_block:
            session = await self.store.update_session_settings(
                session.id,
                active_handoff_note=handoff_block,
            )
            TranscriptLogger.append_marker(
                paths.transcript_path,
                "model_handoff",
                {"from_model": prev_model, "to_model": session.active_model_id},
            )
        else:
            handoff_block = session.active_handoff_note

        # Auto-title new sessions cleanly from the first prompt (0 LLM tokens)
        if session.title.strip() in ("", "New Session", "Untitled"):
            auto_title = derive_session_title(user_text)
            if auto_title and auto_title != session.title:
                session = await self.store.update_session_settings(
                    session.id, title=auto_title
                )

        yield StreamEvent(
            type="status",
            data={
                "stage": "preparing",
                "label": "Preparing context & skills...",
                "step": 1,
                "model_id": session.active_model_id,
                "title": session.title,
            },
        )

        # Route matching `.md` skill (0 static tokens; saved inside user_msg.skill_note for 100% KV stability)
        persisted_skill_note = ""
        existing_chunks = await self.store.list_archive_chunks(session.id)

        async def _look_up() -> str:
            if name == JOB_CHECK:  # the task it belongs to is just above, with what was found for it
                return ""
            shown = user_text if in_job else ""
            return await find_earlier(
                self.store,
                session.id,
                about or user_text,
                shown=shown,
                include_tool_results=session.chat_only,
                compressed_summary=session.compressed_summary,
            )

        earlier = await _look_up() if (existing_chunks or session.compressed_summary) else ""

        # Cross-chat memory extraction (0 LLM tokens) and active Space context
        space_instructions = ""
        space_extra_docs: list[tuple[str, Attachment]] = []
        if session.space_id:
            space_row = await self.store.get_space(session.space_id)
            if space_row is not None:
                space_instructions = str(space_row.get("instructions") or "")
                for sdoc in await self.store.list_space_documents(session.space_id):
                    dk = "text" if str(sdoc.get("kind")) == "text" else "document"
                    space_extra_docs.append(
                        (
                            f"space:{session.space_id}",
                            Attachment(
                                id=str(sdoc["id"]),
                                name=str(sdoc.get("filename") or "file"),
                                kind=dk,
                                mime=str(sdoc.get("mime") or "application/octet-stream"),
                                size=int(sdoc.get("size") or 0),  # type: ignore[arg-type]
                                path=str(sdoc.get("path") or ""),
                                pages=int(sdoc.get("pages") or 0),  # type: ignore[arg-type]
                                tokens=int(sdoc.get("tokens") or 0),  # type: ignore[arg-type]
                                use="parts",
                            ),
                        )
                    )

        pinned_memory_block = ""
        matched_memory_block = ""
        if self.config.memory_enabled and not in_job:
            active_scopes = mem.memory_scopes_for(
                workspace_root=str(workspace_root),
                space_id=session.space_id,
                chat_only=session.chat_only,
            )
            pinned_rows = await self.store.list_memories(
                scopes=active_scopes, pinned_only=True, limit=mem.MAX_PINNED_MEMORIES
            )
            pinned_entries = [
                mem.MemoryEntry(
                    id=int(r["id"]),  # type: ignore[arg-type]
                    scope=str(r.get("scope") or "global"),
                    category=str(r.get("category") or "fact"),  # type: ignore[arg-type]
                    content=str(r.get("content") or ""),
                    pinned=True,
                )
                for r in pinned_rows
            ]
            pinned_memory_block = mem.format_memory_block(pinned_entries, token_cap=160)
            mem_query = mem.build_memory_query(about or user_text)
            if mem_query:
                matched_rows = await self.store.search_memories_fts(
                    active_scopes, mem_query, limit=mem.MAX_MATCHED_MEMORIES
                )
                matched_entries = [
                    mem.MemoryEntry(
                        id=int(r["id"]),  # type: ignore[arg-type]
                        scope=str(r.get("scope") or "global"),
                        category=str(r.get("category") or "fact"),  # type: ignore[arg-type]
                        content=str(r.get("content") or ""),
                        pinned=False,
                    )
                    for r in matched_rows
                ]
                rem_budget = max(0, mem.MAX_MEMORY_TOKENS - estimate_tokens(pinned_memory_block))
                matched_memory_block = mem.format_memory_block(
                    matched_entries, header="[Recalled memory]", token_cap=rem_budget
                )
            for cat, fact in mem.extract_memories(user_text):
                await self.store.upsert_memory(
                    scope="global",
                    category=cat,
                    content=fact,
                    source_session_id=session.id,
                    pinned=False,
                )

        # Attached files: whole in the message, or the passages that fit this question
        turn_idx = await self.store.next_turn_index(session.id)
        attached = doc_lookup.decide(attachments or [], about or user_text, engine_context_length)
        await doc_lookup.index(self.store, session.id, attached, turn_idx)
        rows_before = await self.store.get_all_messages(session.id, include_archived=True)
        has_data_files = any(
            Path(a.name).suffix.lower() in {".csv", ".tsv", ".xlsx", ".json", ".jsonl"}
            for a in [*(a for r in rows_before for a in r.message.attachments), *attached, *(d for _, d in space_extra_docs)]
        )
        data_enabled = bool(session.data_analysis_enabled or self.config.data_analysis_enabled or has_data_files)

        # Once offered, they stay for the session, so that the engine can keep what it has read
        servers_enabled = (
            not session.chat_only
            and session.terminal_mode != TerminalMode.BASIC
            and "server_start" in self.tool_handlers
            and (
                self.has_server(session.id)
                or any(
                    _WANTS_SERVER_RE.search(text)
                    for text in (user_text, *(r.message.content for r in rows_before if r.message.role == "user"))
                )
            )
        )

        async def _look_in_files(rows: list[StoredMessage]) -> tuple[str, list[DocumentSource]]:
            if name == JOB_CHECK:
                return "", []
            question = about or user_text
            return await doc_lookup.look_up(
                self.store,
                session.id,
                question,
                engine_context_length,
                rows,
                attached,
                extra_docs=space_extra_docs,
            )

        from_files, sources = await _look_in_files(rows_before)
        in_plain_chat = bool(session.chat_only and not session.research and not in_job)
        calc_check = chat_grounding.try_calculate(user_text) if in_plain_chat else None
        freshness_nudge, web_turn_note = (
            chat_grounding.check_freshness(user_text, web_enabled=session.web_enabled)
            if in_plain_chat
            else (False, "")
        )
        if sources or any(a.kind != "image" for a in attached):
            # User explicitly attached or Space-shared documents for this question; don't nag about web
            freshness_nudge = False
        grounding_turn_note = "\n\n".join(
            part for part in (calc_check.turn_note if calc_check else "", web_turn_note) if part
        )
        turn_web_outputs: list[str] = []
        by_hand = [name for name in (forced_skill or "").split(",") if name.strip()]
        routed = choose_skills(
            about or user_text,
            SkillRegistry.load_all(ws_layout, self.config.disabled_skills),
            Situation(
                chat_only=session.chat_only,
                web_enabled=session.web_enabled,
                # Nothing to look up if the app has already found it
                has_archives=bool(existing_chunks) and not earlier and not in_job,
                model_switched=model_switched,
                recent_error=last_step_failed(recent_steps) and not in_job,
                plan_mode=plan_mode,
            ),
            by_hand,
            self.config.max_skills,
        )
        # What the model has read before in this conversation counts on
        before = "" if by_hand else "\n".join(m.skill_note or "" for m in prior_messages if m.role == "user")
        fresh = [r for r in routed if r.steps not in before]
        persisted_skill_note = "\n\n".join(r.injected_block for r in fresh)
        emitted_skill = ",".join(r.skill.name for r in fresh)
        for r in fresh:
            yield StreamEvent(
                type="skill_routed", data={"name": r.skill.name, "reason": r.reason, "source": r.skill.source}
            )
        # The user's own words as a list, so that no task gets lost on the way
        only_talks = in_job or plan_mode or session.chat_only or not asks_for_change(user_text, routed)
        if tasks := [] if only_talks else task_list.tasks_of(user_text):
            yield StreamEvent(type="tasks", data={"items": tasks})
        persisted_skill_note = "\n\n".join(
            part for part in (persisted_skill_note, task_list.for_model(tasks), closing) if part
        )

        finishing = None if in_job or plan_mode or session.chat_only else self.finish_checks
        still_open = ""
        if finishing:
            finishing.begin(user_text, turn_idx, cancel_event)
            still_open = await finishing.still_open()

        # Persist user message (with skill_note stored separately from display content)
        user_msg = ChatMessage(
            role="user",
            content=user_text,
            name=name,
            model_id=session.active_model_id,
            skill_note="\n\n".join(
                part
                for part in (persisted_skill_note, grounding_turn_note, matched_memory_block, from_files, earlier, still_open)
                if part
            ),
            attachments=attached,
            sources=sources,
        )
        user_message_id = await self._persist_message(
            paths.transcript_path, session.id, user_msg, turn_idx
        )

        failure_counts: dict[str, int] = {}
        recent_err_cycle: list[str] = []
        steps_so_far = TurnProgress()
        # A long job looks for itself whether something was changed
        must_act = (
            not (in_job or plan_mode or session.chat_only)
            and session.terminal_mode != TerminalMode.BASIC
            and asks_for_change(user_text, routed)
        )
        prev_prefix_hash = session.last_prefix_hash
        prev_prefix_len = session.last_prefix_len
        pending_skill_note = ""
        pending_handoff = handoff_block
        pruned_tool_stubs: dict[str, str] = {}
        seen_call_ids = {tc.id for m in prior_messages for tc in m.tool_calls}

        most_steps = self.config.max_steps_per_turn
        last_step = most_steps  # moves on when the app gives work back
        very_last_step = most_steps * _MOST_COUNTS
        loop_idx = 0
        warned = False  # that the same call failed again and again
        checking = None if in_job or plan_mode or session.chat_only else self.answer_tests
        repair_asked = False
        only_thought = looped_before = False
        broken_off = 0  # answers that a lost connection cut in half
        verify_nudged = False
        unverified_code_files: set[str] = set()
        craft_reviewed = False
        craft_changed_files: set[str] = set()
        craft_changed_lines = 0
        long_from, shorten_to = chat_limits(self.config, engine_context_length)
        while loop_idx < last_step:
            loop_idx += 1
            if cancel_event is not None and cancel_event.is_set():
                abort_msg = ChatMessage(
                    role="assistant",
                    name="stream_aborted",
                    content="[Aborted by user]",
                    model_id=session.active_model_id,
                )
                await self._persist_message(
                    paths.transcript_path, session.id, abort_msg, turn_idx
                )
                yield StreamEvent(type="aborted", data={"reason": "cancelled_by_user"})
                return

            rollover = await self.archiver.compress_turns(
                session=session,
                layout=ws_layout,
                force=False,
                # In a job, the task stays in sight until it is done. Long outputs are shortened below
                protect_turn_index=0 if in_job else turn_idx,
                preserve_handoff_note=model_switched,
                context_length=engine_context_length,
            )
            if rollover.triggered:
                prev_prefix_hash = ""
                prev_prefix_len = 0
                session = await self.store.get_session(session.id) or session
                basis = PromptAssembler.basis(self.config, ws_layout, session)
                pending_handoff = session.active_handoff_note
                yield StreamEvent(type="rollover", data=rollover.model_dump())
            elif rollover.kind == "suggested" and loop_idx == 1:
                yield StreamEvent(type="rollover", data=rollover.model_dump())

            if loop_idx == 1 and rollover.triggered:  # this message itself made the chat too long
                earlier = await _look_up()
                # A file that was whole in an older message may be out of sight now
                rows_now = await self.store.get_all_messages(session.id, include_archived=True)
                from_files, sources = await _look_in_files([r for r in rows_now if r.id != user_message_id])
                note = "\n\n".join(
                    part
                    for part in (persisted_skill_note, grounding_turn_note, matched_memory_block, from_files, earlier, still_open)
                    if part
                )
                await self.store.set_note(user_message_id, note, sources)
            if loop_idx == 1 and (sources or attached):
                # Also the files, because only now is it settled how the model gets them
                seen = {"attachments": [a.model_dump() for a in attached], "sources": [s.model_dump() for s in sources]}
                yield StreamEvent(type="files", data=seen)
            if loop_idx == 1 and earlier:
                # Shown like a step of the model, so that the user sees what was added
                look_up = ToolCall(id="earlier", name="recall")
                found = ToolExecutionResult(
                    tool_call_id=look_up.id, tool_name=look_up.name, ok=True, output=earlier
                )
                yield StreamEvent(type="tool_call", data=look_up.model_dump())
                yield StreamEvent(type="tool_result", data=found.model_dump())

            archive_manifest = rollover.manifest or build_archive_manifest(
                await self.store.list_archive_chunks(session.id), chat_only=session.chat_only, long_from=long_from
            )
            if in_job:  # the message itself says what was done before
                archive_manifest = ""

            def _assemble(messages: list[ChatMessage], cached_messages: int) -> AssembledPrompt:
                return PromptAssembler.assemble(
                    **basis,
                    space_instructions=space_instructions,
                    pinned_memory_block=pinned_memory_block,
                    voice_mode=voice_mode,
                    data_enabled=data_enabled,
                    servers_enabled=servers_enabled,
                    active_messages=messages,
                    archive_manifest=archive_manifest,
                    handoff_block=pending_handoff,
                    injected_skill_note=pending_skill_note,
                    previous_prefix_len=cached_messages,
                    last_prompt_path=paths.last_prompt_path,
                )

            def _size(prompt: AssembledPrompt) -> int:
                """Return the size as the model counts it, as far as that is known."""
                return token_scale.correct(
                    session.id, session.active_model_id, prompt.estimated_tokens
                )

            active_turns = await self.store.get_active_turns(session.id)
            active_messages = apply_pruned_tool_stubs(
                [r.message for r in active_turns],
                pruned_tool_stubs,
            )
            assembled = _assemble(active_messages, prev_prefix_len)
            if session.preserve_thinking:
                trimmed_turns, trimmed_thinking_count = trim_stale_thinking_turns(
                    active_turns,
                    active_turn_index=turn_idx,
                    before_tokens=_size(assembled),
                    soft_token_cap=long_from,
                )
                if trimmed_thinking_count:
                    active_turns = trimmed_turns
                    active_messages = apply_pruned_tool_stubs(
                        [r.message for r in active_turns],
                        pruned_tool_stubs,
                    )
                    assembled = _assemble(active_messages, prev_prefix_len)
            if (
                session.rollover_mode == RolloverMode.AUTO
                and loop_idx >= 3
                and _size(assembled) > long_from
            ):
                pruned_msgs, prune_outcome = prune_intra_turn_tool_outputs(
                    messages=active_messages,
                    pruned_stubs=pruned_tool_stubs,
                    scratch_dir=ws_layout.scratch_dir,
                    turn_index=turn_idx,
                    before_tokens=_size(assembled),
                    soft_token_cap=long_from,
                    target_floor_tokens=shorten_to,
                )
                if prune_outcome is not None:
                    prev_prefix_hash = ""
                    prev_prefix_len = 0
                    assembled = _assemble(pruned_msgs, 0)
                    prune_outcome.after_tokens = _size(assembled)
                    TranscriptLogger.append_marker(
                        paths.transcript_path,
                        "intra_turn_prune",
                        {
                            "turn_index": turn_idx,
                            "pruned_outputs": prune_outcome.archived_messages,
                            "before_tokens": prune_outcome.before_tokens,
                            "after_tokens": prune_outcome.after_tokens,
                        },
                    )
                    yield StreamEvent(type="rollover", data=prune_outcome.model_dump())
                if _size(assembled) > long_from:  # what the model wrote itself can be the largest part
                    fewer = await self.archiver.put_away_steps(
                        session=session, layout=ws_layout, turn_index=turn_idx, context_length=engine_context_length
                    )
                    if fewer.triggered:
                        prev_prefix_hash = ""
                        prev_prefix_len = 0
                        archive_manifest = "" if in_job else fewer.manifest
                        left = [r.message for r in await self.store.get_active_turns(session.id)]
                        assembled = _assemble(apply_pruned_tool_stubs(left, pruned_tool_stubs), 0)
                        yield StreamEvent(type="rollover", data=fewer.model_dump())
            # Only inject turn-specific notes on step 1 of this turn
            pending_skill_note = ""

            if not prev_prefix_hash or prev_prefix_len == 0:
                kv_status = "Cold"
            elif model_switched and loop_idx == 1:
                kv_status = "Re-prefilled"
            elif assembled.kv_hit_check_hash == prev_prefix_hash:
                kv_status = "Warm"
            else:
                kv_status = "Re-prefilled"

            effective_level = ModelDialectRegistry.resolve_reasoning_level(
                session.active_model_id,
                session.reasoning_mode,
                session.reasoning_level or None,
            )
            extra_body = ModelDialectRegistry.build_reasoning_extra_body(
                session.active_model_id,
                session.reasoning_mode,
                reasoning_level=session.reasoning_level or None,
                preserve_thinking=session.preserve_thinking,
            )
            request = ProviderRequest(
                model_id=session.active_model_id,
                messages=assembled.messages,
                tools=assembled.tools,
                max_tokens=self.config.max_output_tokens,
                reasoning_mode=session.reasoning_mode,
                dialect=dialect,
                use_anthropic_endpoint=self.config.prefer_anthropic_endpoint,
                cache_prompt=self.config.cache_prompt,
                extra_body=extra_body,
                chat_id=session.id,
            )
            if session.chat_only:
                grounded_chat_turn = bool(
                    in_plain_chat
                    and (
                        calc_check is not None
                        or sources
                        or any(a.kind != "image" for a in attached)
                        or turn_web_outputs
                        or (session.web_enabled and web_turn_note)
                    )
                )
                if grounded_chat_turn:
                    request.temperature = 0.2
                    request.top_p = 0.9
                else:
                    request.temperature = request.top_p = None

            exact_size = await self.adapter.count_tokens(request)
            if exact_size is not None:
                token_scale.learn(
                    session.id, session.active_model_id, assembled.estimated_tokens, exact_size
                )
            prompt_size = exact_size or _size(assembled)
            if isinstance(engine_context_length, int) and engine_context_length > 512:
                headroom = max(512, engine_context_length - prompt_size - 128)
                request.max_tokens = min(request.max_tokens, headroom)
                request.room = headroom

            segmenter = StreamSegmenter(dialect=dialect)
            raw_content_parts: list[str] = []
            api_thinking_parts: list[str] = []
            tool_deltas: list[dict[str, Any]] = []
            usage_prompt: int | None = None
            usage_completion: int | None = None
            usage_thinking: int | None = None
            usage_cached: int | None = None
            engine_timing: EngineTiming | None = None

            finish_reason: str | None = None
            brake, looped = Brake(), False

            t_start = time.perf_counter()
            t_first_token: float | None = None
            approx_out_chars = 0
            told_at = 0.0  # when the screen last heard what is being written
            away = self.adapter.is_away(session.active_model_id)

            # A warm cache means the engine only reads what was added since its last answer
            unread_tokens = (
                assembled.tokens_from(prev_prefix_len)
                if kv_status == "Warm"
                else assembled.estimated_tokens
            )

            def _measure() -> AnswerTiming:
                """Sum up how long this reply took, from the engine's numbers if it sent any."""
                now = time.perf_counter()
                first_ms = (t_first_token - t_start) * 1000 if t_first_token else None
                timing = AnswerTiming(first_token_ms=first_ms)
                if engine_timing is not None:
                    timing.read_tokens = engine_timing.read_tokens
                    timing.read_ms = engine_timing.read_ms
                    timing.written_tokens = engine_timing.written_tokens
                    timing.write_ms = engine_timing.write_ms
                    timing.guessed_tokens = engine_timing.guessed_tokens
                    timing.estimated = False
                    return timing
                if usage_prompt and usage_cached is not None:
                    timing.read_tokens = usage_prompt - usage_cached
                else:  # correct the app's own count by how far off it was for the whole prompt
                    whole = usage_prompt or assembled.estimated_tokens
                    timing.read_tokens = round(
                        unread_tokens * whole / max(1, assembled.estimated_tokens)
                    )
                # Until a service on the internet answers, it mostly waits and not reads
                timing.read_ms = None if away else first_ms
                timing.written_tokens = usage_completion or approx_out_chars // 4
                timing.write_ms = (now - t_first_token) * 1000 if t_first_token else None
                return timing

            read_speed = _READ_SPEED.get(session.active_model_id)
            prefill_label = (
                f"Processing prompt (~{prompt_size:,} tok · KV {kv_status}) · waiting for model"
                if loop_idx == 1
                else f"Analyzing tool output (step {loop_idx} · ~{prompt_size:,} tok · KV {kv_status})"
            )
            yield StreamEvent(
                type="status",
                data={
                    "stage": "prefill",
                    "label": prefill_label,
                    "step": loop_idx,
                    "prompt_tokens": prompt_size,
                    # What a service on the internet keeps in its memory is not known here
                    "kv_status": None if away else kv_status,
                    "model_id": session.active_model_id,
                    "expected_seconds": round(unread_tokens / read_speed, 1) if read_speed else None,
                    "user_message_id": user_message_id,
                },
            )

            # In a plan and in Chat mode, a call in a code block is only an example
            calls_as_code = not session.chat_only and not plan_mode
            shown = ""

            engine_stream = self.adapter.stream_chat(request, cancel_event)
            try:
                async with aclosing(until_cancelled(engine_stream, cancel_event)) as chunks:
                    async for chunk in chunks:
                        if cancel_event is not None and cancel_event.is_set():
                            break
                        if chunk.waiting:
                            yield StreamEvent(type="status", data={"stage": "waiting", "label": chunk.waiting})
                            t_start = time.perf_counter()  # waiting for the internet is not part of the answer
                            continue
                        if chunk.prompt_tokens is not None:
                            usage_prompt = chunk.prompt_tokens
                        if chunk.completion_tokens is not None:
                            usage_completion = chunk.completion_tokens
                        if chunk.thinking_tokens is not None:
                            usage_thinking = chunk.thinking_tokens
                        if chunk.cached_tokens is not None:
                            usage_cached = chunk.cached_tokens
                        engine_timing = chunk.timing or engine_timing
                        finish_reason = chunk.finish_reason or finish_reason
                        if loading := chunk.load_progress:
                            yield StreamEvent(
                                type="model_loading",
                                data={"model": loading.model, "fraction": loading.fraction},
                            )
                            t_start = time.perf_counter()  # loading is not part of the answer
                        if progress := chunk.prompt_progress:
                            yield StreamEvent(
                                type="prompt_progress",
                                data={
                                    "fraction": round(progress.fraction, 3),
                                    "seconds_left": progress.seconds_left,
                                },
                            )
                        if (
                            chunk.tool_call_deltas and brake.loops_in_call(chunk.tool_call_deltas)
                            or chunk.content_delta and brake.loops("answer", chunk.content_delta)
                            or chunk.thinking_delta and brake.loops("thinking", chunk.thinking_delta)
                        ):
                            looped = True
                        if chunk.tool_call_deltas:
                            tool_deltas.extend(chunk.tool_call_deltas)
                            if t_first_token is None:
                                t_first_token = time.perf_counter()
                            if (now := time.perf_counter()) - told_at >= _TELL_EVERY_S:
                                told_at = now
                                yield StreamEvent(type="tool_writing", data=what_is_written(tool_deltas))
                        if chunk.thinking_delta:
                            if t_first_token is None:
                                t_first_token = time.perf_counter()
                            api_thinking_parts.append(chunk.thinking_delta)
                            approx_out_chars += len(chunk.thinking_delta)
                            yield StreamEvent(
                                type="thinking_delta",
                                data={"delta": chunk.thinking_delta},
                            )
                        if chunk.content_delta:
                            if t_first_token is None:
                                t_first_token = time.perf_counter()
                            raw_content_parts.append(chunk.content_delta)
                            approx_out_chars += len(chunk.content_delta)
                            vis_delta, tag_think = segmenter.feed(chunk.content_delta)
                            if recalled := segmenter.take_recalled():
                                shown = ""
                                yield StreamEvent(
                                    type="content_recalled", data={"text": recalled}
                                )
                            if tag_think:
                                yield StreamEvent(
                                    type="thinking_delta", data={"delta": tag_think}
                                )
                            if vis_delta:
                                shown += vis_delta
                                yield StreamEvent(
                                    type="content_delta", data={"delta": vis_delta}
                                )
                            if calls_as_code and "`" in vis_delta and not tool_deltas:
                                called, rest = take_written_calls(shown)
                                if called:  # what comes now would be guesses about the result
                                    yield StreamEvent(
                                        type="content_recalled",
                                        data={"text": shown.removeprefix(os.path.commonprefix([shown, rest]))},
                                    )
                                    break
                        if looped:
                            break
            except ProviderError as exc:
                stopped_now = cancel_event is not None and cancel_event.is_set()
                if exc.passing and away and broken_off < _MAX_BROKEN_OFF and loop_idx < last_step and not stopped_now:
                    # Half an answer is no use, and nothing of it was carried out. So the same question again
                    broken_off += 1
                    if shown:
                        yield StreamEvent(type="content_recalled", data={"text": shown})
                    label = "The connection broke off in the middle of the answer. Asking again"
                    yield StreamEvent(type="status", data={"stage": "waiting", "label": label})
                    continue
                partial_parsed = parse_model_output(
                    raw_content="".join(raw_content_parts),
                    api_thinking="".join(api_thinking_parts),
                    api_tool_call_deltas=tool_deltas,
                    dialect=dialect,
                )
                yield await self._record_stream_error(
                    session=session,
                    user_text=user_text,
                    paths=paths,
                    ws_layout=ws_layout,
                    recent_steps=recent_steps,
                    message=str(exc),
                    turn_index=turn_idx,
                    partial_content=partial_parsed.content,
                    partial_thinking=partial_parsed.thinking,
                )
                return

            rem_vis, rem_think = segmenter.flush()
            if rem_think:
                yield StreamEvent(type="thinking_delta", data={"delta": rem_think})
            if rem_vis:
                yield StreamEvent(type="content_delta", data={"delta": rem_vis})

            if cancel_event is not None and cancel_event.is_set():
                partial_parsed = parse_model_output(
                    raw_content="".join(raw_content_parts),
                    api_thinking="".join(api_thinking_parts),
                    api_tool_call_deltas=tool_deltas,
                    dialect=dialect,
                )
                step_num = await self.store.next_step_number(session.id)
                abort_step = StepRecord(
                    step_number=step_num,
                    model_id=session.active_model_id,
                    intent=user_text[:120],
                    action="generation",
                    target=session.active_model_id,
                    status="ABORTED",
                    error_snippet="Stream cancelled by user.",
                )
                await self.store.append_step(session.id, abort_step)
                WorklogManager.append_step(
                    paths.worklog_path, ws_layout.handoff_path, abort_step, recent_steps
                )
                abort_content = partial_parsed.content.strip() or "[Aborted by user]"
                abort_think_toks = (
                    estimate_tokens(partial_parsed.thinking)
                    if partial_parsed.thinking.strip()
                    else None
                )
                abort_msg = ChatMessage(
                    role="assistant",
                    name="stream_aborted",
                    content=abort_content,
                    thinking=partial_parsed.thinking,
                    thinking_tokens=abort_think_toks,
                    model_id=session.active_model_id,
                    timing=_measure() if approx_out_chars else None,
                )
                await self._persist_message(
                    paths.transcript_path, session.id, abort_msg, turn_idx
                )
                yield StreamEvent(type="aborted", data={"reason": "cancelled_by_user"})
                return

            timing = _measure()
            if usage_prompt:
                token_scale.learn(
                    session.id, session.active_model_id, assembled.estimated_tokens, usage_prompt
                )
            prompt_toks = usage_prompt or prompt_size
            if (timing.read_ms or 0) > 200 and unread_tokens >= 100:
                # In the app's own token count, because the next wait is estimated in it
                _READ_SPEED[session.active_model_id] = unread_tokens / timing.read_ms * 1000

            mended = None
            if looped:
                finish_reason = "length"
                if tool_deltas and (mended := mend_call(tool_deltas, _EDIT_TOOLS)):
                    tool_deltas, finish_reason = mended, "tool_calls"
                elif not tool_deltas and shown and (short := without_repeats(shown)) != shown:
                    yield StreamEvent(type="content_recalled", data={"text": shown[len(short) :]})
                    raw_content_parts = [without_repeats("".join(raw_content_parts))]
            parsed = parse_model_output(
                raw_content="".join(raw_content_parts),
                api_thinking="".join(api_thinking_parts),
                api_tool_call_deltas=tool_deltas,
                dialect=dialect,
                calls_as_code=calls_as_code,
            )
            cut_off = finish_reason in ("length", "max_tokens")
            if (
                not parsed.content.strip()
                and not parsed.thinking.strip()
                and not parsed.tool_calls
                and not cut_off
            ):
                provider_label = {
                    ProviderType.LM_STUDIO: "LM Studio",
                    ProviderType.UNSLOTH_STUDIO: "Unsloth Studio",
                    ProviderType.OPENAI_COMPAT: "The server",
                    ProviderType.LLAMA_CPP: "The built-in engine",
                }.get(session.provider, str(session.provider))
                yield await self._record_stream_error(
                    session=session,
                    user_text=user_text,
                    paths=paths,
                    ws_layout=ws_layout,
                    recent_steps=recent_steps,
                    message=(
                        f"The model gave an empty answer. {provider_label} may have crashed or "
                        "restarted. Its log can say more."
                    ),
                    turn_index=turn_idx,
                )
                return
            parsed.tool_calls = _with_unique_ids(
                parsed.tool_calls, turn=turn_idx, step=loop_idx, seen=seen_call_ids
            )
            think_toks = (
                usage_thinking
                if usage_thinking is not None
                else (estimate_tokens(parsed.thinking) if parsed.thinking.strip() else 0)
            )

            assistant_msg = ChatMessage(
                role="assistant",
                content=parsed.content,
                thinking=parsed.thinking,
                thinking_tokens=think_toks if think_toks > 0 else None,
                tool_calls=parsed.tool_calls,
                model_id=session.active_model_id,
                name="cut_off" if cut_off and not parsed.tool_calls and not looped else None,
                timing=timing,
                routed_skill=emitted_skill,
            )
            emitted_skill = ""
            await self._persist_message(paths.transcript_path, session.id, assistant_msg, turn_idx)

            # Compute exact end-of-step cached prefix hash including the assistant message
            # so the next step/turn can test whether its prefix stayed 100% byte-identical.
            cached_assistant_dict: dict[str, Any] = {
                "role": "assistant",
                "content": parsed.content,
            }
            if session.preserve_thinking and parsed.thinking.strip():
                cached_assistant_dict["reasoning_content"] = parsed.thinking
            if parsed.tool_calls:
                cached_assistant_dict["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                        },
                    }
                    for tc in parsed.tool_calls
                ]
            post_messages = [*assembled.messages, cached_assistant_dict]
            prev_prefix_hash = AssembledPrompt.hash_prefix(
                post_messages, assembled.tools
            )
            prev_prefix_len = len(post_messages)

            session = await self.store.update_session_settings(
                session.id,
                last_prompt_tokens=prompt_toks,
                last_prefix_hash=prev_prefix_hash,
                last_prefix_len=prev_prefix_len,
            )

            context_limit = min(long_from, engine_context_length) if engine_context_length else long_from
            telemetry = TelemetrySnapshot(
                provider=session.provider,
                active_model_id=session.active_model_id,
                dialect=dialect,
                timing=timing,
                prompt_tokens=prompt_toks,
                completion_tokens=timing.written_tokens,
                thinking_tokens=think_toks,
                hot_tokens_estimate=prompt_toks,
                soft_token_cap=long_from,
                engine_context_length=engine_context_length,
                kv_cache_status=kv_status,
                reasoning_level=effective_level,
                preserve_thinking=session.preserve_thinking,
                context_breakdown=scale_context_breakdown(assembled.breakdown, prompt_toks, context_limit),
            )
            yield StreamEvent(type="telemetry", data=telemetry.model_dump())

            if looped and parsed.content.strip() and not (parsed.tool_calls or session.chat_only or looped_before) and loop_idx < last_step:
                # In the middle of some work, it can go on when somebody tells it
                looped_before = True
                note = ChatMessage(role="user", name=ACT_NOW, content=_WROTE_THE_SAME_TEXT, model_id=session.active_model_id)
                await self._persist_message(paths.transcript_path, session.id, note, turn_idx)
                yield StreamEvent(type="content_delta", data={"delta": "\n\n"})
                continue
            if looped and not parsed.tool_calls and (parsed.content.strip() or only_thought or loop_idx >= last_step):
                yield await self._record_stop(
                    session=session, paths=paths, turn_index=turn_idx, stopped_by="repeats", steps=loop_idx, content=parsed.content
                )
                return
            if parsed.thinking.strip() and not (parsed.tool_calls or parsed.content.strip() or cut_off and not looped):
                # Otherwise the message would just end, and the user would not know why
                if not only_thought and loop_idx < last_step:
                    only_thought = True
                    note = ChatMessage(role="user", name=ACT_NOW, content=_ONLY_THOUGHT_TEXT, model_id=session.active_model_id)
                    await self._persist_message(paths.transcript_path, session.id, note, turn_idx)
                    continue
                if not in_job and not steps_so_far.changed_files:
                    yield await self._record_stop(
                        session=session, paths=paths, turn_index=turn_idx, stopped_by="only_thought", steps=loop_idx
                    )
                    return
            if not parsed.tool_calls and must_act and not steps_so_far.changed_files and "```" in parsed.content:
                # Small models often explain the right change and stop there, or say "I will do it now"
                must_act = False
                note = ChatMessage(role="user", name=ACT_NOW, content=_ACT_NOW_TEXT, model_id=session.active_model_id)
                await self._persist_message(paths.transcript_path, session.id, note, turn_idx)
                yield StreamEvent(type="content_delta", data={"delta": "\n\n"})
                continue
            if not parsed.tool_calls and checking and checking.ready and steps_so_far.changed_files:
                yield StreamEvent(type="status", data={"stage": "tests", "label": "Running the tests"})
                verdict = await checking.after()
                unverified_code_files.clear()
                if cancel_event is not None and cancel_event.is_set():
                    yield StreamEvent(type="aborted", data={"reason": "cancelled_by_user"})
                    return
                yield StreamEvent(type="test_check", data={"good": verdict.good, "for_user": verdict.for_user})
                if not verdict.good and not repair_asked and loop_idx < very_last_step:
                    repair_asked = True
                    last_step = min(loop_idx + most_steps, very_last_step)
                    content = f"{verdict.for_user}\n\n{verdict.for_model}"
                    note = ChatMessage(role="user", name=TEST_CHECK, content=content, model_id=session.active_model_id)
                    await self._persist_message(paths.transcript_path, session.id, note, turn_idx)
                    continue
            if not parsed.tool_calls and finishing:
                found = None
                async with aclosing(finishing.look()) as looks:
                    async for seen_now in looks:
                        if isinstance(seen_now, StreamEvent):
                            yield seen_now
                        else:
                            found = seen_now
                if cancel_event is not None and cancel_event.is_set():
                    yield StreamEvent(type="aborted", data={"reason": "cancelled_by_user"})
                    return
                unverified_code_files -= finishing.good_files
                if found:
                    yield await self._give_back(session, paths, turn_idx, found)
                    last_step = min(loop_idx + most_steps, very_last_step)
                    continue
            if (
                not parsed.tool_calls
                and self.config.verify_after_edit
                and not in_job
                and not plan_mode
                and not session.chat_only
                and session.terminal_mode != TerminalMode.BASIC
                and unverified_code_files
                and not (checking and checking.ready)
                and not verify_nudged
                and loop_idx < last_step
            ):
                verify_nudged = True
                files_list = sorted(unverified_code_files)
                yield StreamEvent(type="verify_nudge", data={"files": files_list})
                note = ChatMessage(
                    role="user",
                    name=VERIFY_EDIT,
                    content=_VERIFY_EDIT_TEXT,
                    model_id=session.active_model_id,
                )
                await self._persist_message(paths.transcript_path, session.id, note, turn_idx)
                yield StreamEvent(type="content_delta", data={"delta": "\n\n"})
                continue
            if (
                not parsed.tool_calls
                and self.config.code_craft_review
                and not in_job
                and not plan_mode
                and not session.chat_only
                and not craft_reviewed
                and loop_idx < last_step
                and (
                    len(craft_changed_files) >= _CRAFT_REVIEW_MIN_FILES
                    or craft_changed_lines >= _CRAFT_REVIEW_MIN_LINES
                )
            ):
                craft_reviewed = True
                note = ChatMessage(
                    role="user",
                    name=CRAFT_REVIEW,
                    content=_CRAFT_REVIEW_TEXT,
                    model_id=session.active_model_id,
                )
                await self._persist_message(paths.transcript_path, session.id, note, turn_idx)
                yield StreamEvent(type="content_delta", data={"delta": "\n\n"})
                continue
            if not parsed.tool_calls and finishing and finishing.compares and loop_idx < very_last_step:
                found = None
                async with aclosing(finishing.compare(self.adapter, session, engine_context_length)) as looks:
                    async for seen_now in looks:
                        if isinstance(seen_now, StreamEvent):
                            yield seen_now
                        else:
                            found = seen_now
                if cancel_event is not None and cancel_event.is_set():
                    yield StreamEvent(type="aborted", data={"reason": "cancelled_by_user"})
                    return
                if found:
                    yield await self._give_back(session, paths, turn_idx, found)
                    last_step = min(loop_idx + most_steps, very_last_step)
                    continue
            if not parsed.tool_calls and finishing and (left_over := finishing.left_over):
                yield await self._record_stop(
                    session=session,
                    paths=paths,
                    turn_index=turn_idx,
                    stopped_by="rules_left",
                    steps=loop_idx,
                    content=parsed.content,
                    reason=left_over,
                )
                return
            if not parsed.tool_calls:
                done_data: dict[str, Any] = {
                    "content": parsed.content,
                    "thinking": parsed.thinking,
                    "steps_executed": loop_idx - 1,
                    "cut_off": cut_off,
                }
                if in_plain_chat:
                    inline_docs = [
                        doc_text.in_message(a)
                        for a in attached
                        if a.kind != "image" and a.use == "whole"
                    ]
                    grounding = chat_grounding.verify_chat_answer(
                        parsed.content,
                        user_text=user_text,
                        sources=sources,
                        inline_doc_texts=inline_docs,
                        web_outputs=turn_web_outputs,
                        calc_note=calc_check.formatted if calc_check else "",
                        freshness_nudge=freshness_nudge,
                        doc_miss=doc_lookup.DOC_MISS_NOTE in from_files,
                    )
                    if grounding is not None:
                        done_data["grounding"] = grounding.model_dump()
                yield StreamEvent(type="done", data=done_data)
                return

            # Emit parsed tool_calls and execute with parallel read / sequential write
            for tc in parsed.tool_calls:
                yield StreamEvent(type="tool_call", data=tc.model_dump())

            tool_names = ", ".join(tc.name for tc in parsed.tool_calls[:3])
            if len(parsed.tool_calls) > 3:
                tool_names += f" +{len(parsed.tool_calls) - 3}"
            yield StreamEvent(
                type="status",
                data={
                    "stage": "tools",
                    "label": f"Executing {tool_names}...",
                    "step": loop_idx,
                    "model_id": session.active_model_id,
                },
            )

            extra = [tool.name for tool in basis["extra_tools"]]
            results_by_id: dict[str, ToolExecutionResult] = {}
            read_batch = [tc for tc in parsed.tool_calls if tc.name in READ_ONLY_TOOLS]
            write_batch = [
                tc for tc in parsed.tool_calls if tc.name not in READ_ONLY_TOOLS
            ]

            blocked_calls: set[str] = set()
            if cut_off:
                # The repair step can make half a call look complete, for example half a file
                last = parsed.tool_calls[-1]
                blocked_calls.add(last.id)
                results_by_id[last.id] = ToolExecutionResult(
                    tool_call_id=last.id,
                    tool_name=last.name,
                    ok=False,
                    output="",
                    error=(
                        "You wrote the same text again and again, so the app stopped you, and this call was not run. "
                        "Send it again, and write every line once."
                        if looped
                        else f"Your reply hit the {request.max_tokens}-token limit, so this call was cut "
                        "off and not run. Send it again in smaller parts."
                    ),
                    is_mutating=last.name in MUTATING_TOOLS,
                )

            # Check Doom-Loop breaker BEFORE executing repeated identical failures
            for tc in parsed.tool_calls:
                sig = call_signature(tc)
                if failure_counts.get(sig, 0) >= self.config.doom_loop_threshold:
                    blocked_calls.add(tc.id)
                    msg = (
                        f"Not run again: you sent exactly this `{tc.name}` {failure_counts[sig]} times before, and it "
                        "failed every time. The error is above. Change something: another path, other text or another tool."
                    )
                    results_by_id[tc.id] = ToolExecutionResult(
                        tool_call_id=tc.id,
                        tool_name=tc.name,
                        ok=False,
                        output="",
                        error=msg,
                        is_mutating=tc.name in MUTATING_TOOLS,
                    )

            run_reads = [tc for tc in read_batch if tc.id not in blocked_calls]
            if run_reads:
                read_results = await asyncio.gather(
                    *(
                        self._run_tool(tc, session, cancel_event, extra, data_enabled=data_enabled)
                        for tc in run_reads
                    )
                )
                for tc, res in zip(run_reads, read_results):
                    results_by_id[tc.id] = res

            if checking and checking.command is None and any(tc.name in _EDIT_TOOLS for tc in write_batch):
                yield StreamEvent(
                    type="status", data={"stage": "tests", "label": "Running the tests once before the change"}
                )
                await checking.before()

            mut_failed = False
            for tc in write_batch:
                if tc.id in blocked_calls:
                    mut_failed = True
                    continue
                if mut_failed:
                    results_by_id[tc.id] = ToolExecutionResult(
                        tool_call_id=tc.id,
                        tool_name=tc.name,
                        ok=False,
                        output="",
                        error="Skipped remaining mutating call after previous failure in batch.",
                        is_mutating=True,
                    )
                    continue
                if finishing and tc.name in _EDIT_TOOLS:
                    finishing.before_edit(str(tc.argument("path", "file_path") or ""))
                res = await self._run_tool(tc, session, cancel_event, extra)
                results_by_id[tc.id] = res
                if not res.ok:
                    mut_failed = True

            # Record worklog, check error cycles, persist tool results, inject mistake hook
            stopped = cancel_event is not None and cancel_event.is_set()
            doom_tripped = False
            steps_so_far.add_step(parsed.tool_calls, [results_by_id[tc.id] for tc in parsed.tool_calls])
            for tc in parsed.tool_calls:
                res = results_by_id[tc.id]
                canon_tool = tool_name(tc.name)
                if changed_a_file(res):
                    warned = False
                    written = res.files or [str(tc.argument("path", "file_path") or "").strip()]
                    craft_changed_files |= {name for name in written if name}
                    if finishing:
                        finishing.after_change(written)
                    if res.files and not res.output.startswith("(command exited with code 0"):
                        unverified_code_files.clear()  # it wrote something and ran it too
                    else:
                        unverified_code_files |= {name for name in written if name and _is_verifiable_code_path(name)}
                elif canon_tool in ("run", "inspect_page") and tc.id not in blocked_calls:
                    unverified_code_files.clear()
                if res.ok and res.diff:
                    craft_changed_lines += sum(
                        1
                        for ln in res.diff.splitlines()
                        if (ln.startswith("+") and not ln.startswith("+++"))
                        or (ln.startswith("-") and not ln.startswith("---"))
                    )
            for tc in parsed.tool_calls:
                res = results_by_id[tc.id]
                if in_plain_chat and res.ok and tool_name(tc.name) == "web" and res.output:
                    turn_web_outputs.append(res.output)
                yield StreamEvent(type="tool_result", data=res.model_dump())

                sig = call_signature(tc)
                if not res.ok:
                    failure_counts[sig] = failure_counts.get(sig, 0) + 1
                    recent_err_cycle.append(_error_signature(res))
                else:
                    failure_counts.pop(sig, None)
                if changed_a_file(res):  # what failed before can work now, such as a test
                    failure_counts.clear()
                    recent_err_cycle.clear()

                step_num = await self.store.next_step_number(session.id)
                target_val = str(
                    tc.arguments.get("path")
                    or tc.arguments.get("command")
                    or tc.arguments.get("target")
                    or tc.arguments.get("pattern")
                    or tc.arguments.get("query")
                    or tc.arguments.get("question")
                    or ""
                )[:160]
                if tc.id in blocked_calls:
                    status = "BLOCKED"
                elif res.ok:
                    status = "OK"
                else:
                    status = "ABORTED" if stopped else "ERROR"
                err_snip = res.error
                if not res.ok and res.output:
                    tail = " | ".join(
                        ln.strip() for ln in res.output.splitlines() if ln.strip()
                    )[-160:]
                    if tail and tail not in (err_snip or ""):
                        err_snip = f"{err_snip} — {tail}" if err_snip else tail
                step_rec = StepRecord(
                    step_number=step_num,
                    model_id=session.active_model_id,
                    intent=parsed.intent or f"Invoke {tc.name}",
                    action=tc.name,
                    target=target_val,
                    status=status,
                    mistake_diagnosis=parsed.mistake_diagnosis,
                    error_snippet=err_snip,
                    scratch_log_path=res.scratch_path,
                )
                await self.store.append_step(session.id, step_rec)
                recent_steps.append(step_rec)
                WorklogManager.append_step(
                    paths.worklog_path, ws_layout.handoff_path, step_rec, recent_steps
                )
                yield StreamEvent(
                    type="worklog_appended",
                    data={
                        "step_number": step_num,
                        "status": status,
                        "worklog_path": str(paths.worklog_path),
                    },
                )

                if res.ok:
                    tool_payload = res.output
                    if mended and tc is parsed.tool_calls[-1]:
                        tool_payload += f"\n{_KEPT_ONCE}"
                    # In `python x.py | head` the command counts as done, because `head` worked
                    if tc.name in COMMAND_TOOLS and (right_name := _right_name_hint(res.output)):
                        tool_payload += f"\n[{right_name}]"
                else:
                    tool_payload = f"ERROR: {res.error}"
                    if res.output and res.output not in (res.error or ""):
                        tool_payload += f"\n{res.output}"
                if not res.ok and not stopped and tc.id not in blocked_calls:
                    hint = _targeted_recovery_hint(res)
                    tool_payload += (
                        f"\n[Step failed — diagnose the exact mistake before retrying. "
                        f"Begin with `Mistake:`.]{hint}"
                    )
                    yield StreamEvent(
                        type="mistake_reflection",
                        data={"tool": tc.name, "error": res.error or ""},
                    )

                # Cyclic 3-error check (`A -> B -> A` or `A -> A -> A`)
                if (tc.id in blocked_calls and not cut_off) or (
                    len(recent_err_cycle) >= 3
                    and (
                        recent_err_cycle[-1] == recent_err_cycle[-2]
                        or recent_err_cycle[-1] == recent_err_cycle[-3]
                    )
                    and failure_counts.get(sig, 0) >= self.config.doom_loop_threshold
                ):
                    if warned:
                        doom_tripped = True
                    else:
                        warned = True
                        tool_payload += f"\n{_LAST_WARNING_TEXT}"

                if tc is parsed.tool_calls[-1] and steps_so_far.reminder and not session.chat_only:
                    tool_payload += f"\n{steps_so_far.reminder}"

                tool_msg = ChatMessage(
                    role="tool",
                    content=tool_payload,
                    tool_call_id=tc.id,
                    name=tc.name,
                    model_id=session.active_model_id,
                    diff=res.diff,
                )
                await self._persist_message(paths.transcript_path, session.id, tool_msg, turn_idx)

            if doom_tripped:
                yield StreamEvent(
                    type="doom_loop",
                    data={
                        "message": "Repeated identical tool failure detected; stopping loop so you can pivot or switch models.",
                        "recent_errors": recent_err_cycle[-3:],
                    },
                )
            if doom_tripped or (steps_so_far.circling and not stopped):
                yield await self._record_stop(
                    session=session,
                    paths=paths,
                    turn_index=turn_idx,
                    stopped_by="doom_loop_breaker" if doom_tripped else "circling",
                    steps=loop_idx,
                    content=parsed.content,
                )
                return

        if finishing:  # so that the user knows where it stands, and the model does after "continue"
            async with aclosing(finishing.look()) as looks:
                async for seen_now in looks:
                    is_event = isinstance(seen_now, StreamEvent)
                    yield seen_now if is_event else await self._give_back(session, paths, turn_idx, seen_now)
        yield await self._record_stop(
            session=session,
            paths=paths,
            turn_index=turn_idx,
            stopped_by="max_steps_per_turn",
            steps=loop_idx,
        )
