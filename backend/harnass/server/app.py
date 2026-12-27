"""FastAPI daemon exposing model discovery, preflight checks, sessions, and SSE chat."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import shutil
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints, field_validator

from harnass import __version__
from harnass.config import (
    mask_key,
    USER_SETTINGS,
    HarnessConfig,
    ProviderType,
    ReasoningMode,
    RolloverMode,
    TerminalMode,
)
from harnass.engine.animation_runner import AnimationRunner, asks_for_animation
from harnass.engine.archive import ChunkArchiver, build_archive_manifest
from harnass.engine.loop import AgentLoop
from harnass.engine.prompt import PromptAssembler, estimate_tokens
from harnass.engine.session_start import profile_text, read_project_notes
from harnass.engine.worklog import EnginePreflightCheck
from harnass.engine.dialects import ModelDialectRegistry
from harnass.models import (
    ArchiveChunkRecord,
    Attachment,
    LoadedModelInfo,
    PreflightReport,
    RolloverOutcome,
    SessionInfo,
    StoredMessage,
    StreamEvent,
    ToolCall,
)
from harnass.permissions.broker import (
    ApprovalScope,
    PermissionDecision,
    PermissionPromptRequest,
    StoredPermissionRule,
)
from harnass.permissions.policy import TerminalPolicyEngine
from harnass.providers import BaseProviderAdapter, ProviderError, create_provider_adapter
from harnass.runtime.app_installer import AppInstaller, own_appimage, own_helper
from harnass.runtime.app_updates import AppUpdates
from harnass.runtime.downloads import DownloadError, usable_folder
from harnass.runtime.first_setup import FirstSetup
from harnass.runtime.manager import EngineManager
from harnass.runtime.problem_report import LastErrors
from harnass.server.routes_app_updates import build_app_updates_router
from harnass.server.routes_chats import build_chat_router, load_attachments
from harnass.server.routes_cloud import build_cloud_router
from harnass.server.routes_engine import build_engine_router
from harnass.server.routes_files import build_files_router
from harnass.server.routes_git import build_git_router
from harnass.server.routes_job import Busy, JobWork, build_job_router
from harnass.server.routes_memory import build_memory_router
from harnass.engine.research_runner import Web
from harnass.server.routes_research import PublicWeb, ResearchWork, build_research_router
from harnass.server.routes_mcp import build_mcp_router
from harnass.server.routes_models_search import build_models_search_router
from harnass.server.routes_read_chats import build_read_chats_router
from harnass.server.routes_report import build_report_router
from harnass.server.routes_servers import build_servers_router
from harnass.server.routes_setup import build_setup_router
from harnass.server.routes_skills import build_skill_router
from harnass.server.routes_spaces import build_spaces_router
from harnass.server.routes_voice import build_voice_router
from harnass.storage import SessionStore, TranscriptLogger, WorkspaceLayout
from harnass.tools import (
    GraphBuildResult,
    MapView,
    SnapshotEntry,
    build_phase2_bundle,
    git_ops,
    wire_code_loop,
)
from harnass.tools.save_points import SavePointError, SavePoints


class CreateSessionRequest(BaseModel):
    """Payload to create a new harness session."""

    workspace_root: str | None = None
    title: str = "New Session"
    provider: ProviderType = ProviderType.LM_STUDIO
    active_model_id: str
    web_enabled: bool = False
    shell_enabled: bool = False
    chat_only: bool = False
    research: bool = False  # begins with a research, and is a chat
    terminal_mode: TerminalMode = TerminalMode.ADVANCED
    reasoning_mode: ReasoningMode = ReasoningMode.FAST
    reasoning_level: str = ""
    preserve_thinking: bool = False
    rollover_mode: RolloverMode = RolloverMode.AUTO
    space_id: str = ""
    data_analysis_enabled: bool = False
    isolate_worktree: bool = False


class UpdateSessionRequest(BaseModel):
    """Payload to mutate session runtime settings or switch models."""

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = None
    pinned: bool | None = None
    provider: ProviderType | None = None
    active_model_id: str | None = None
    web_enabled: bool | None = None
    shell_enabled: bool | None = None
    chat_only: bool | None = None
    space_id: str | None = None
    data_analysis_enabled: bool | None = None
    terminal_mode: TerminalMode | None = None
    reasoning_mode: ReasoningMode | None = None
    reasoning_level: str | None = None
    preserve_thinking: bool | None = None
    rollover_mode: RolloverMode | None = None


class CheckpointRequest(BaseModel):
    """Optional note for archiving the active subtask via `/checkpoint`."""

    note: str = ""


class ArchiveRequest(BaseModel):
    """Parameters for manual `/archive` lossless chunk rollover."""

    all_turns: bool = False
    keep_recent_turns: int | None = None


class CompressRequest(BaseModel):
    """Parameters for manual `/compress` or `/fast-compress` summarization + archive."""

    mode: Literal["llm", "fast", "archive"] = "llm"
    focus: str = ""
    all_turns: bool = False
    keep_recent_turns: int | None = None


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


class PreflightRequest(BaseModel):
    """Payload to run an iGPU engine preflight check."""

    provider: ProviderType = ProviderType.LM_STUDIO
    model_id: str


class LoadModelRequest(BaseModel):
    """Payload to load an on-disk model into LM Studio with safe iGPU context."""

    provider: ProviderType = ProviderType.LM_STUDIO
    model_id: str
    context_length: int | None = 24_576


class PermissionResolveRequest(BaseModel):
    """User resolution for a pending permission request."""

    scope: ApprovalScope
    note: str | None = None


class HealthResponse(BaseModel):
    """Daemon liveness and auth status."""

    status: str
    version: str
    auth_required: bool = False


class WorklogResponse(BaseModel):
    """Session worklog and workspace handoff document contents."""

    session_id: str
    worklog_path: str
    handoff_path: str
    worklog: str
    handoff: str


class TranscriptResponse(BaseModel):
    """Full lossless session transcript metadata and messages."""

    session_id: str
    transcript_path: str
    message_count: int
    messages: list[StoredMessage]
    jsonl_count: int


class ArchivesResponse(BaseModel):
    """Archived rollover chunks, compressed summary card, and compact Slot 3 manifest."""

    session_id: str
    chunks: list[ArchiveChunkRecord]
    manifest: str
    compressed_summary: str = ""
    compressed_summary_mode: str = ""
    compressed_summary_updated_at: str = ""


class GraphViewResponse(BaseModel):
    """Graphify AST build summary, overview markdown, and statistics."""

    session_id: str
    build: GraphBuildResult
    overview: str
    stats: str
    view: MapView = Field(default_factory=MapView)


class WorkspaceFilesResponse(BaseModel):
    """Filtered workspace file paths for `@file` composer autocomplete."""

    workspace_root: str
    files: list[str]


class ScratchFileEntry(BaseModel):
    """Metadata for a single file under `.harness/scratch/`."""

    name: str
    path: str
    size_bytes: int
    line_count: int


class ScratchListResponse(BaseModel):
    """List of `.harness/scratch/` logs and cached web pages."""

    session_id: str
    files: list[ScratchFileEntry]


class TextSliceResponse(BaseModel):
    """Bounded line slice read from a scratch or archive file."""

    name: str
    path: str
    start_line: int
    end_line: int
    total_lines: int
    content: str


class TerminalExecRequest(BaseModel):
    """Execute one command inside the session's isolated Linux PTY."""

    command: str
    cwd: str | None = None
    timeout_s: int = 30


class TerminalExecResponse(BaseModel):
    """Outcome of a direct PTY drawer terminal command."""

    ok: bool
    output: str
    error: str | None = None
    exit_code: int | None = None
    scratch_path: str | None = None


class ChatCommandRequest(BaseModel):
    """Run a suggested shell command directly from a chat message."""

    command: str
    confirmed: bool = False
    timeout_s: int = 120


class ChatCommandResponse(BaseModel):
    """Confirmation prompt or execution outcome for an inline chat command."""

    needs_confirmation: bool = False
    risk: str = "safe"
    reason: str = ""
    ok: bool = False
    output: str = ""
    error: str | None = None
    exit_code: int | None = None


class RuntimeSettingsResponse(BaseModel):
    """User-editable daemon configuration with masked secret previews."""

    default_provider: ProviderType
    lmstudio_url: str
    lmstudio_api_key_preview: str
    unsloth_url: str
    unsloth_api_key_preview: str
    custom_url: str
    custom_api_key_preview: str
    cloud_connected: int = 0  # services on the internet with a key
    model_folders: list[str] | None
    download_folder: str
    default_engine: str
    custom_engines: list[str]
    engine_channel: Literal["stable", "nightly"]
    engine_auto_update: bool
    check_app_updates: bool
    keep_read_chats: bool
    keep_read_chats_gb: int
    prefer_anthropic_endpoint: bool
    soft_token_cap: int
    rollover_floor_tokens: int
    checkpoint_floor_tokens: int
    rollover_mode: RolloverMode
    auto_rollover_strategy: Literal["archive", "fast_compress"] = "archive"
    rollover_keep_recent_turns: int
    max_output_tokens: int
    max_steps_per_turn: int
    max_skills: int
    fs_read_line_cap: int
    scratch_line_cap: int
    recall_line_cap: int
    web_line_cap: int
    auto_index_graph: bool
    terminal_mode: TerminalMode
    saved_workspaces: list[str] = Field(default_factory=list)
    profile_name: str = ""
    profile_call: str = ""
    profile_work: str = ""
    chat_instructions: str = ""
    profile_in_code: bool = True
    second_look: bool = True
    test_after_answer: bool = False
    verify_after_edit: bool = True
    explore_tool: bool = True
    code_craft_review: bool = False
    page_check: bool = True
    rule_check: bool = True
    memory_enabled: bool = True
    data_analysis_enabled: bool = False
    voice_preset: Literal["fast", "studio", "multilingual"] = "fast"
    voice_speed: float = 1.0
    voice_cues: bool = True
    voice_silence_ms: int = 400
    profile_tokens: int = 0  # what the profile adds to every new chat
    ignored_notes: list[str] = Field(default_factory=list)
    settings_path: str


class UpdateSettingsRequest(BaseModel):
    """Partial update payload for runtime settings persisted in settings.json."""

    default_provider: ProviderType | None = None
    lmstudio_url: str | None = None
    lmstudio_api_key: str | None = None
    unsloth_url: str | None = None
    unsloth_api_key: str | None = None
    prefer_anthropic_endpoint: bool | None = None
    soft_token_cap: int | None = Field(default=None, ge=2_000, le=1_000_000)
    rollover_floor_tokens: int | None = Field(default=None, ge=500, le=1_000_000)
    checkpoint_floor_tokens: int | None = Field(default=None, ge=200, le=1_000_000)
    rollover_mode: RolloverMode | None = None
    auto_rollover_strategy: Literal["archive", "fast_compress"] | None = None
    rollover_keep_recent_turns: int | None = Field(default=None, ge=1, le=50)
    max_output_tokens: int | None = Field(default=None, ge=256, le=131_072)
    max_steps_per_turn: int | None = Field(default=None, ge=10, le=500)
    max_skills: int | None = Field(default=None, ge=1, le=10)
    fs_read_line_cap: int | None = Field(default=None, ge=20, le=5_000)
    scratch_line_cap: int | None = Field(default=None, ge=20, le=5_000)
    recall_line_cap: int | None = Field(default=None, ge=20, le=5_000)
    web_line_cap: int | None = Field(default=None, ge=20, le=5_000)
    auto_index_graph: bool | None = None
    terminal_mode: TerminalMode | None = None
    saved_workspaces: list[str] | None = None
    profile_name: str | None = Field(default=None, max_length=100)
    profile_call: str | None = Field(default=None, max_length=50)
    profile_work: str | None = Field(default=None, max_length=200)
    chat_instructions: str | None = Field(default=None, max_length=2_000)
    profile_in_code: bool | None = None
    second_look: bool | None = None
    test_after_answer: bool | None = None
    verify_after_edit: bool | None = None
    explore_tool: bool | None = None
    code_craft_review: bool | None = None
    page_check: bool | None = None
    rule_check: bool | None = None
    memory_enabled: bool | None = None
    data_analysis_enabled: bool | None = None
    voice_preset: Literal["fast", "studio", "multilingual"] | None = None
    voice_speed: float | None = Field(default=None, ge=0.7, le=1.5)
    voice_cues: bool | None = None
    voice_silence_ms: int | None = Field(default=None, ge=250, le=1500)
    disabled_skills: list[str] | None = None
    ignored_notes: list[str] | None = None
    custom_url: str | None = None
    custom_api_key: str | None = None
    model_folders: list[str] | None = None
    download_folder: str | None = None  # empty means the app's own folder
    default_engine: str | None = None
    custom_engines: list[str] | None = None
    engine_channel: Literal["stable", "nightly"] | None = None
    engine_auto_update: bool | None = None
    check_app_updates: bool | None = None
    keep_read_chats: bool | None = None
    keep_read_chats_gb: int | None = Field(default=None, ge=1, le=100)

    @field_validator("profile_name", "profile_call", "profile_work", "chat_instructions", mode="before")
    @classmethod
    def _trim(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class WorkspaceRegisterRequest(BaseModel):
    """Validate and register a workspace directory."""

    workspace_root: str


class WorkspacesResponse(BaseModel):
    """Active workspace root and all known isolated workspaces."""

    workspace_root: str
    workspaces: list[str]


class DeleteSessionResponse(BaseModel):
    """Confirmation payload after deleting a chat session."""

    deleted: bool
    id: str
    workspace_root: str


class ProjectPromptsResponse(BaseModel):
    """Per-project agent rules prompt and project brief stored in `<ws>/.harness/`."""

    workspace_root: str
    project_rules: str
    project_brief: str
    rules_path: str
    brief_path: str
    estimated_tokens: int
    # From the project's own AGENTS.md or CLAUDE.md. Empty when it has none
    notes_file: str = ""
    notes: str = ""
    notes_shortened: bool = False
    notes_tokens: int = 0


class UpdateProjectPromptsRequest(BaseModel):
    """Partial update for workspace-scoped agent project rules and brief."""

    workspace_root: str | None = None
    project_rules: str | None = None
    project_brief: str | None = None


def _host_name(header: str) -> str:
    """Return the name in a Host header such as `localhost:8765` or `[::1]:8765`."""
    name = header[1:].partition("]")[0] if header.startswith("[") else header.partition(":")[0]
    return name.lower()


# How long a question to the user stays open. In a long job it waits until the user is back
_ANSWER_TIMEOUT_S = 300.0
# How long a stopped turn may take to save its partial answer and clean up
_STOP_GRACE_S = 8.0
# How much of a saved file the side panel shows. The model gets far less at once
_LINES_TO_SHOW = 2_000


@dataclass
class _LiveTurn:
    """A message that is being answered or a job that runs, and the events waiting to reach the client."""

    session_id: str
    job: str = ""  # of a job or a research: what to tell who wants to do something else
    events: asyncio.Queue[StreamEvent | None] = field(default_factory=asyncio.Queue)
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] = field(init=False)


#: Prepares a turn and returns its events, ready to run
_Begin = Callable[[_LiveTurn], Awaitable[AsyncIterator[StreamEvent]]]


def create_app(
    config: HarnessConfig | None = None,
    adapter_overrides: dict[ProviderType, BaseProviderAdapter] | None = None,
    auth_token: str | None = None,
    sse_keepalive_s: float = 10.0,
    allowed_hosts: frozenset[str] | None = None,
    research_web: Web | None = None,
) -> FastAPI:
    """Create configured FastAPI app instance.

    With `allowed_hosts`, requests addressed to any other name are refused. A website can make
    its own name point at this computer, and would otherwise be let in like a local page.
    """
    cfg = config or HarnessConfig()
    effective_token = auth_token if auth_token is not None else (
        cfg.auth_token or os.environ.get("HARNASS_AUTH_TOKEN") or None
    )
    layout = WorkspaceLayout(cfg.resolve_workspace(), cfg.global_config_dir)
    store = SessionStore(layout.sessions_db_path)
    override_map = dict(adapter_overrides or {})
    adapters: dict[ProviderType, BaseProviderAdapter] = dict(override_map)
    for given in adapters.values():
        given.on_use = store.add_cloud_use
    live_turns: dict[str, _LiveTurn] = {}
    stopping_tasks: set[asyncio.Task[None]] = set()
    workspace_file_cache: dict[Path, tuple[float, list[str]]] = {}
    pending_approvals: dict[
        str, tuple[str, dict[str, Any], asyncio.Future[PermissionDecision]]
    ] = {}

    async def _http_approval_callback(
        req: PermissionPromptRequest,
    ) -> PermissionDecision:
        turn = live_turns.get(req.session_id)
        if turn is None or turn.cancel.is_set():
            return PermissionDecision(
                allowed=False,
                scope=ApprovalScope.DENY,
                reason="No interactive approval stream attached to session.",
            )
        req_id = uuid.uuid4().hex[:12]
        fut: asyncio.Future[PermissionDecision] = asyncio.get_running_loop().create_future()
        payload = {"request_id": req_id, **req.model_dump()}
        pending_approvals[req_id] = (req.session_id, payload, fut)
        await turn.events.put(StreamEvent(type="permission_request", data=payload))
        try:
            return await asyncio.wait_for(fut, timeout=None if turn.job else _ANSWER_TIMEOUT_S)
        except asyncio.TimeoutError:
            return PermissionDecision(
                allowed=False,
                scope=ApprovalScope.DENY,
                reason="Permission request timed out waiting for user decision.",
            )
        finally:
            pending_approvals.pop(req_id, None)

    bundle = build_phase2_bundle(
        cfg,
        layout,
        store=store,
        approval_callback=_http_approval_callback,
    )

    def _cancel_session_approvals(session_id: str, reason: str) -> None:
        for req_id, (sid, _, fut) in list(pending_approvals.items()):
            if sid == session_id:
                pending_approvals.pop(req_id, None)
                if not fut.done():
                    fut.set_result(
                        PermissionDecision(
                            allowed=False,
                            scope=ApprovalScope.DENY,
                            reason=reason,
                        )
                    )

    async def _finish_stopped_turn(turn: _LiveTurn) -> None:
        """Wait for a stopped turn to save its partial answer; end it by force if it is stuck."""
        _, unfinished = await asyncio.wait({turn.task}, timeout=_STOP_GRACE_S)
        if unfinished:
            turn.task.cancel()
            await asyncio.wait({turn.task}, timeout=_STOP_GRACE_S)

    def _stop_turn(turn: _LiveTurn, reason: str) -> None:
        """Ask a turn to stop. Does not wait, so it is safe while a request is being torn down."""
        if turn.cancel.is_set():
            return
        turn.cancel.set()
        if live_turns.get(turn.session_id) is turn:
            _cancel_session_approvals(turn.session_id, reason)
        task = asyncio.create_task(_finish_stopped_turn(turn))
        stopping_tasks.add(task)
        task.add_done_callback(stopping_tasks.discard)

    async def _start_turn(session_id: str, begin: _Begin, *, job: str = "") -> _LiveTurn:
        """Start answering, first letting a turn that was just stopped finish saving."""
        while (previous := live_turns.get(session_id)) is not None:
            if not previous.cancel.is_set():
                raise HTTPException(
                    status_code=409,
                    detail=previous.job
                    if previous.job
                    else "This chat is still answering. Stop it or wait for it to finish.",
                )
            await _finish_stopped_turn(previous)
            if live_turns.get(session_id) is previous:
                live_turns.pop(session_id)
        # No await from the check above to here, so two requests cannot both get through
        turn = _LiveTurn(session_id=session_id, job=job)
        turn.task = asyncio.create_task(_drive_turn(turn, begin))
        live_turns[session_id] = turn
        return turn

    engine_manager = EngineManager(cfg)
    first_setup = FirstSetup(engine_manager)
    app_updates = AppUpdates(cfg)
    app_installer = AppInstaller(cfg, app_updates, appimage=own_appimage(), helper=own_helper())
    last_errors = LastErrors()

    def get_adapter(provider: ProviderType) -> BaseProviderAdapter:
        if provider not in adapters:
            adapters[provider] = create_provider_adapter(provider, cfg, engine_manager)
            adapters[provider].on_use = store.add_cloud_use
        return adapters[provider]

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        last_errors.listen()
        layout.ensure_initialized()
        await store.initialize()
        await bundle.initialize()
        engine_manager.watch_for_updates()
        try:
            yield
        finally:
            for turn in list(live_turns.values()):
                _stop_turn(turn, "Server shutting down.")
            await asyncio.gather(*stopping_tasks, return_exceptions=True)
            await app_installer.close()
            await first_setup.close()
            await engine_manager.close()
            await bundle.close()
            await store.close()
            for adapter in adapters.values():
                close_fn = getattr(adapter, "close", None)
                if callable(close_fn):
                    res = close_fn()
                    if asyncio.iscoroutine(res):
                        await res
            last_errors.close()

    app = FastAPI(title="harnassLLM Daemon", version=__version__, lifespan=lifespan)
    if effective_token:

        @app.middleware("http")
        async def _bearer_auth_guard(request: Request, call_next: Any) -> Any:
            if request.method == "OPTIONS" or request.url.path == "/health":
                return await call_next(request)
            auth_header = request.headers.get("authorization", "")
            prefix = "Bearer "
            if not auth_header.startswith(prefix):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Missing or invalid Bearer token."},
                )
            supplied = auth_header[len(prefix) :].strip()
            if not secrets.compare_digest(supplied, effective_token):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Unauthorized Bearer token."},
                )
            return await call_next(request)

    # Around the check of the password, or a page could not read that its password is missing
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:15173",
            "http://127.0.0.1:15173",
            "tauri://localhost",
            "http://tauri.localhost",
            "https://tauri.localhost",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type"],
    )

    if allowed_hosts is not None:

        @app.middleware("http")
        async def _host_guard(request: Request, call_next: Any) -> Any:
            if _host_name(request.headers.get("host", "")) not in allowed_hosts:
                return JSONResponse(status_code=403, content={"detail": "Unknown host name."})
            return await call_next(request)

    app.state.config = cfg
    app.state.layout = layout
    app.state.store = store
    app.state.bundle = bundle

    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            version=__version__,
            auth_required=bool(effective_token),
        )

    def _settings_response() -> RuntimeSettingsResponse:
        shown = set(USER_SETTINGS) & RuntimeSettingsResponse.model_fields.keys()
        return RuntimeSettingsResponse(
            **cfg.model_dump(include=shown),
            lmstudio_api_key_preview=mask_key(cfg.lmstudio_api_key),
            unsloth_api_key_preview=mask_key(cfg.unsloth_api_key),
            custom_api_key_preview=mask_key(cfg.custom_api_key),
            cloud_connected=len(cfg.cloud_keys),
            settings_path=str(cfg.settings_json_path),
            profile_tokens=estimate_tokens(profile_text(cfg)),
        )

    def _normalize_workspace_str(raw: str | Path) -> str:
        return str(Path(raw).expanduser().resolve())

    def _dedupe_workspaces(items: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in items:
            norm = _normalize_workspace_str(item)
            if norm not in seen:
                seen.add(norm)
                out.append(norm)
        return out

    async def _all_known_workspaces() -> list[str]:
        session_ws = await store.list_workspaces()
        default_ws = _normalize_workspace_str(cfg.resolve_workspace())
        known = _dedupe_workspaces([default_ws, *cfg.saved_workspaces, *session_ws])
        return [ws for ws in known if ws != str(cfg.chats_dir)]

    async def _forget_adapters() -> None:
        """Connect anew with the next question, because an address or a key has changed."""
        for prov, adp in list(adapters.items()):
            if prov not in override_map and prov != ProviderType.LLAMA_CPP:
                adapters.pop(prov, None)
                close_fn = getattr(adp, "close", None)
                if callable(close_fn):
                    res = close_fn()
                    if asyncio.iscoroutine(res):
                        await res

    @app.get("/settings", response_model=RuntimeSettingsResponse)
    async def get_settings() -> RuntimeSettingsResponse:
        return _settings_response()

    @app.patch("/settings", response_model=RuntimeSettingsResponse)
    async def update_settings(body: UpdateSettingsRequest) -> RuntimeSettingsResponse:
        if body.download_folder:
            try:
                body.download_folder = str(usable_folder(body.download_folder))
            except DownloadError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        endpoint_changed = False
        library_changed = any(
            changed is not None for changed in (body.model_folders, body.custom_engines, body.download_folder)
        )
        for field_name in USER_SETTINGS:
            val = getattr(body, field_name, None)  # the keys of services have a page of their own
            if val is None:
                continue
            if field_name == "saved_workspaces":
                val = _dedupe_workspaces(val)
            endpoint_changed |= field_name.endswith(("_url", "_api_key", "_endpoint"))
            setattr(cfg, field_name, val)

        cfg.save_user_settings()
        if library_changed:
            await engine_manager.rescan()
        if endpoint_changed:
            await _forget_adapters()
        return _settings_response()

    def _resolve_ws(raw: str | None) -> Path:
        return Path(raw).expanduser().resolve() if raw else cfg.resolve_workspace()

    def _project_prompts_response(ws_root: Path) -> ProjectPromptsResponse:
        ws_layout = WorkspaceLayout(ws_root, cfg.global_config_dir)
        rules_txt, brief_txt = ws_layout.read_project_prompts()
        sections = PromptAssembler.format_project_sections(
            project_rules=rules_txt,
            project_brief=brief_txt,
        )
        est = estimate_tokens("\n\n".join(sections)) if sections else 0
        notes = read_project_notes(ws_layout.workspace_root)
        return ProjectPromptsResponse(
            workspace_root=str(ws_layout.workspace_root),
            project_rules=rules_txt,
            project_brief=brief_txt,
            rules_path=str(ws_layout.project_rules_path),
            brief_path=str(ws_layout.project_brief_path),
            estimated_tokens=est,
            notes_file=notes.file if notes else "",
            notes=notes.text if notes else "",
            notes_shortened=notes is not None and notes.shortened,
            notes_tokens=estimate_tokens(notes.section) if notes else 0,
        )

    @app.get("/workspaces", response_model=WorkspacesResponse)
    async def list_workspaces() -> WorkspacesResponse:
        return WorkspacesResponse(
            workspace_root=str(cfg.resolve_workspace()),
            workspaces=await _all_known_workspaces(),
        )

    @app.post("/workspaces", response_model=WorkspacesResponse)
    async def add_workspace(body: WorkspaceRegisterRequest) -> WorkspacesResponse:
        ws_root = _resolve_ws(body.workspace_root)
        if not ws_root.exists() or not ws_root.is_dir():
            raise HTTPException(
                status_code=404, detail=f"Workspace directory not found: {ws_root}"
            )
        WorkspaceLayout(ws_root, cfg.global_config_dir).ensure_initialized()
        prev_str = _normalize_workspace_str(cfg.resolve_workspace())
        ws_str = str(ws_root)
        cfg.workspace_root = ws_root
        cfg.saved_workspaces = _dedupe_workspaces([ws_str, prev_str, *cfg.saved_workspaces])
        cfg.save_user_settings()
        return WorkspacesResponse(
            workspace_root=ws_str,
            workspaces=await _all_known_workspaces(),
        )

    async def _abort_session_runtime(session_id: str, reason: str) -> None:
        """Stop a running turn and any managed dev servers so nothing lingers after a delete."""
        await bundle.dev_servers.stop_for_session(session_id)
        turn = live_turns.get(session_id)
        if turn is not None:
            _stop_turn(turn, reason)
            await _finish_stopped_turn(turn)

    async def _remove_session_files(ws_root: Path | str, session_id: str) -> None:
        ws_layout = WorkspaceLayout(Path(ws_root), cfg.global_config_dir)
        with suppress(SavePointError, ValueError):
            await SavePoints(ws_layout, session_id).forget()
        session_dir = (ws_layout.sessions_dir / session_id).resolve()
        if session_dir.parent == ws_layout.sessions_dir.resolve() and session_dir.exists():
            shutil.rmtree(session_dir, ignore_errors=True)

    @app.delete("/workspaces", response_model=WorkspacesResponse)
    async def remove_workspace(
        workspace_root: str = Query(...),
        delete_sessions: bool = Query(default=True),
    ) -> WorkspacesResponse:
        target = _normalize_workspace_str(workspace_root)
        target_path = Path(target)
        workspace_file_cache.pop(target_path, None)
        if delete_sessions:
            ws_sessions = await store.list_sessions(workspace_root=target_path)
            for s in ws_sessions:
                await _abort_session_runtime(s.id, "Workspace deleted.")
            deleted_sessions = await store.delete_sessions_for_workspace(target_path)
            for s in deleted_sessions:
                await _remove_session_files(s.workspace_root, s.id)
            if deleted_sessions:
                engine_manager.forget_read_chats()

        cfg.saved_workspaces = [
            ws for ws in cfg.saved_workspaces if _normalize_workspace_str(ws) != target
        ]
        if _normalize_workspace_str(cfg.resolve_workspace()) == target:
            remaining = [
                ws
                for ws in await store.list_workspaces()
                if _normalize_workspace_str(ws) != target
            ]
            fallback = (cfg.saved_workspaces[0] if cfg.saved_workspaces else None) or (
                remaining[0] if remaining else None
            )
            if fallback:
                cfg.workspace_root = Path(fallback).expanduser().resolve()
            else:
                cfg.workspace_root = Path.cwd().resolve()
        cfg.save_user_settings()
        return WorkspacesResponse(
            workspace_root=str(cfg.resolve_workspace()),
            workspaces=await _all_known_workspaces(),
        )

    @app.get("/workspace/prompts", response_model=ProjectPromptsResponse)
    async def get_project_prompts(
        workspace_root: str | None = Query(default=None),
    ) -> ProjectPromptsResponse:
        return _project_prompts_response(_resolve_ws(workspace_root))

    @app.put("/workspace/prompts", response_model=ProjectPromptsResponse)
    async def update_project_prompts(
        body: UpdateProjectPromptsRequest,
    ) -> ProjectPromptsResponse:
        ws_root = _resolve_ws(body.workspace_root)
        if not ws_root.exists() or not ws_root.is_dir():
            raise HTTPException(
                status_code=404, detail=f"Workspace directory not found: {ws_root}"
            )
        WorkspaceLayout(ws_root, cfg.global_config_dir).write_project_prompts(
            project_rules=body.project_rules,
            project_brief=body.project_brief,
        )
        return _project_prompts_response(ws_root)

    _WS_FILES_IGNORED = frozenset(
        {
            ".git",
            "node_modules",
            ".venv",
            "venv",
            "__pycache__",
            ".pytest_cache",
            "graphify-out",
            ".harness",
            "target",
            "dist",
        }
    )

    def _collect_workspace_files(ws_root: Path) -> list[str]:
        collected: list[str] = []
        for root, dirs, files in os.walk(ws_root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if d not in _WS_FILES_IGNORED)
            for fname in sorted(files):
                collected.append((Path(root) / fname).relative_to(ws_root).as_posix())
                if len(collected) >= 5000:
                    return collected
        return collected

    @app.get("/workspace/files", response_model=WorkspaceFilesResponse)
    async def list_workspace_files(
        workspace_root: str | None = Query(default=None),
        q: str = Query(default=""),
    ) -> WorkspaceFilesResponse:
        ws_root = _resolve_ws(workspace_root)
        if not ws_root.exists() or not ws_root.is_dir():
            workspace_file_cache.pop(ws_root, None)
            return WorkspaceFilesResponse(workspace_root=str(ws_root), files=[])

        now = time.monotonic()
        cached = workspace_file_cache.get(ws_root)
        if cached is not None and (now - cached[0]) < 5.0:
            all_paths = cached[1]
        else:
            all_paths = await asyncio.to_thread(_collect_workspace_files, ws_root)
            workspace_file_cache[ws_root] = (time.monotonic(), all_paths)

        q_low = q.strip().lower()
        found = (
            [rel for rel in all_paths if q_low in rel.lower()][:100]
            if q_low
            else all_paths[:100]
        )
        return WorkspaceFilesResponse(workspace_root=str(ws_root), files=found)

    def _with_exact_levels(info: LoadedModelInfo) -> LoadedModelInfo:
        """Use the thinking levels in the model file when a server does not report any."""
        known = engine_manager.library.find(info.model_id)
        if info.capability_source == "api" or known is None:
            return info
        return info.model_copy(
            update={
                "capability_source": "api",
                "reasoning_levels": list(known.thinking.levels),
                "default_reasoning_level": known.thinking.quick,
                "level_variables": known.thinking.levels,
                "supports_preserve_thinking": known.thinking.can_keep,
            }
        )

    @app.get("/models", response_model=list[LoadedModelInfo])
    async def list_models(
        provider: ProviderType = Query(default=ProviderType.LM_STUDIO),
    ) -> list[LoadedModelInfo]:
        adapter = get_adapter(provider)
        try:
            raw_models = [_with_exact_levels(m) for m in await adapter.list_models()]
            enriched = [ModelDialectRegistry.enrich_loaded_model(m) for m in raw_models]
            enriched.sort(key=lambda m: (not m.is_loaded, m.context_length is None, m.model_id.lower()))
            return enriched
        except ProviderError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/models/load", response_model=list[LoadedModelInfo])
    async def load_provider_model(body: LoadModelRequest) -> list[LoadedModelInfo]:
        adapter = get_adapter(body.provider)
        load_fn = getattr(adapter, "load_model", None)
        if not callable(load_fn):
            raise HTTPException(
                status_code=400,
                detail=f"{body.provider.value} does not support programmatic loading; load `{body.model_id}` inside its server UI.",
            )
        try:
            await load_fn(body.model_id, context_length=body.context_length)
            raw_models = await adapter.list_models()
            enriched = [ModelDialectRegistry.enrich_loaded_model(m) for m in raw_models]
            enriched.sort(key=lambda m: (not m.is_loaded, m.context_length is None, m.model_id.lower()))
            return enriched
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/preflight", response_model=PreflightReport)
    async def run_preflight(body: PreflightRequest) -> PreflightReport:
        adapter = get_adapter(body.provider)
        return await EnginePreflightCheck.run(adapter, body.provider, body.model_id, cfg)

    @app.post("/sessions", response_model=SessionInfo)
    async def create_session(body: CreateSessionRequest) -> SessionInfo:
        if body.workspace_root:
            ws_path = Path(body.workspace_root).expanduser().resolve()
        else:  # a chat needs no project
            ws_path = cfg.chats_dir if body.chat_only or body.research else cfg.resolve_workspace()
        ws_layout = WorkspaceLayout(ws_path, cfg.global_config_dir)
        ws_layout.ensure_initialized()
        eff_level = (
            ModelDialectRegistry.resolve_reasoning_level(
                body.active_model_id,
                body.reasoning_mode,
                body.reasoning_level or None,
            )
            if body.reasoning_level
            else ""
        )
        eff_mode = (
            ModelDialectRegistry.mode_from_level(eff_level)
            if eff_level
            else body.reasoning_mode
        )
        new_id = f"s_{uuid.uuid4().hex[:10]}"
        wt_branch = ""
        wt_base_root = ""
        if body.isolate_worktree and not body.chat_only and not body.research:
            try:
                wt_info = await git_ops.create_worktree(ws_path, session_id=new_id, title=body.title)
                wt_branch = wt_info.branch
                wt_base_root = wt_info.base_root
                ws_path = Path(wt_info.worktree_path).resolve()
                ws_layout = WorkspaceLayout(ws_path, cfg.global_config_dir)
                ws_layout.ensure_initialized()
            except git_ops.GitError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        session = await store.create_session(
            workspace_root=ws_path,
            provider=body.provider,
            active_model_id=body.active_model_id,
            title=body.title,
            web_enabled=body.web_enabled,
            shell_enabled=body.shell_enabled,
            chat_only=body.chat_only,
            research=body.research,
            space_id=body.space_id,
            worktree_branch=wt_branch,
            worktree_base_root=wt_base_root,
            data_analysis_enabled=body.data_analysis_enabled,
            terminal_mode=body.terminal_mode,
            reasoning_mode=eff_mode,
            reasoning_level=eff_level,
            preserve_thinking=body.preserve_thinking,
            rollover_mode=body.rollover_mode,
            session_id=new_id,
        )
        ws_layout.session_paths(session.id)
        if ws_path != cfg.chats_dir and not wt_base_root:
            cfg.saved_workspaces = _dedupe_workspaces([str(ws_path), *cfg.saved_workspaces])
        if cfg.auto_index_graph and not session.chat_only:
            await bundle.graph_manager.ensure_graph(ws_path)
        return session

    @app.get("/sessions", response_model=list[SessionInfo])
    async def list_sessions(
        workspace_root: str | None = Query(default=None),
    ) -> list[SessionInfo]:
        ws_filter = _resolve_ws(workspace_root) if workspace_root else None
        sessions = await store.list_sessions(workspace_root=ws_filter)
        out: list[SessionInfo] = []
        for s in sessions:
            s_dir = WorkspaceLayout(Path(s.workspace_root), cfg.global_config_dir).sessions_dir / s.id
            kind: Literal["", "job", "research"] = ""
            if s.research and (s_dir / "research.json").is_file():
                kind = "research"
            elif not s.chat_only and (s_dir / "job.json").is_file():
                kind = "job"
            out.append(s.model_copy(update={"active_kind": kind}) if kind else s)
        return out

    @app.delete("/sessions/{session_id}", response_model=DeleteSessionResponse)
    async def delete_session(session_id: str) -> DeleteSessionResponse:
        await _abort_session_runtime(session_id, "Session deleted.")
        deleted = await store.delete_session(session_id)
        if deleted is None:
            raise HTTPException(status_code=404, detail="Session not found")
        await _remove_session_files(deleted.workspace_root, session_id)
        engine_manager.forget_read_chats()
        return DeleteSessionResponse(
            deleted=True,
            id=session_id,
            workspace_root=deleted.workspace_root,
        )

    @app.get("/sessions/{session_id}", response_model=SessionInfo)
    async def get_session(session_id: str) -> SessionInfo:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return session

    @app.patch("/sessions/{session_id}", response_model=SessionInfo)
    async def update_session(
        session_id: str, body: UpdateSessionRequest
    ) -> SessionInfo:
        try:
            existing = await store.get_session(session_id)
            if existing is None:
                raise KeyError(f"Unknown session: {session_id}")
            target_model = body.active_model_id or existing.active_model_id
            next_level = body.reasoning_level
            next_mode = body.reasoning_mode
            if next_level is not None:
                next_level = ModelDialectRegistry.resolve_reasoning_level(
                    target_model,
                    next_mode or existing.reasoning_mode,
                    next_level,
                )
                if next_mode is None:
                    next_mode = ModelDialectRegistry.mode_from_level(next_level)
            elif body.active_model_id and existing.reasoning_level:
                # Re-clamp stored reasoning level smoothly when switching between models
                next_level = ModelDialectRegistry.resolve_reasoning_level(
                    target_model,
                    next_mode or existing.reasoning_mode,
                    existing.reasoning_level,
                )
            updated_session = await store.update_session_settings(
                session_id,
                title=body.title,
                pinned=body.pinned,
                provider=body.provider,
                active_model_id=body.active_model_id,
                web_enabled=body.web_enabled,
                shell_enabled=body.shell_enabled,
                chat_only=body.chat_only,
                space_id=body.space_id,
                data_analysis_enabled=body.data_analysis_enabled,
                terminal_mode=body.terminal_mode,
                reasoning_mode=next_mode,
                reasoning_level=next_level,
                preserve_thinking=body.preserve_thinking,
                rollover_mode=body.rollover_mode,
            )
            if (
                existing.chat_only
                and body.chat_only is False
                and cfg.auto_index_graph
            ):
                await bundle.graph_manager.ensure_graph(
                    Path(updated_session.workspace_root)
                )
            return updated_session
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/sessions/{session_id}/worklog", response_model=WorklogResponse)
    async def get_worklog(session_id: str) -> WorklogResponse:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        paths = ws_layout.session_paths(session_id)
        worklog = (
            paths.worklog_path.read_text(encoding="utf-8")
            if paths.worklog_path.exists()
            else ""
        )
        handoff = (
            ws_layout.handoff_path.read_text(encoding="utf-8")
            if ws_layout.handoff_path.exists()
            else ""
        )
        return WorklogResponse(
            session_id=session_id,
            worklog_path=str(paths.worklog_path),
            handoff_path=str(ws_layout.handoff_path),
            worklog=worklog,
            handoff=handoff,
        )

    @app.get("/sessions/{session_id}/transcript", response_model=TranscriptResponse)
    async def get_transcript(session_id: str) -> TranscriptResponse:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        paths = ws_layout.session_paths(session_id)
        messages = await store.get_all_messages(session_id, include_archived=True)
        entries = TranscriptLogger.read_entries(paths.transcript_path)
        return TranscriptResponse(
            session_id=session_id,
            transcript_path=str(paths.transcript_path),
            message_count=len(messages),
            messages=messages,
            jsonl_count=len(entries),
        )

    @app.get("/sessions/{session_id}/archives", response_model=ArchivesResponse)
    async def list_session_archives(session_id: str) -> ArchivesResponse:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        chunks = await store.list_archive_chunks(session_id)
        return ArchivesResponse(
            session_id=session_id,
            chunks=chunks,
            manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
            compressed_summary=session.compressed_summary,
            compressed_summary_mode=session.compressed_summary_mode,
            compressed_summary_updated_at=session.compressed_summary_updated_at,
        )

    @app.delete("/sessions/{session_id}/compressed-summary", response_model=ArchivesResponse)
    async def clear_session_compressed_summary(session_id: str) -> ArchivesResponse:
        if session_id in live_turns:
            raise HTTPException(status_code=409, detail="Cannot clear summary while a turn is running.")
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        updated = await store.update_session_settings(
            session_id,
            compressed_summary="",
            compressed_summary_mode="",
            compressed_summary_updated_at="",
            last_prefix_hash="",
            last_prefix_len=0,
        )
        chunks = await store.list_archive_chunks(session_id)
        return ArchivesResponse(
            session_id=session_id,
            chunks=chunks,
            manifest=build_archive_manifest(chunks, chat_only=updated.chat_only),
            compressed_summary=updated.compressed_summary,
            compressed_summary_mode=updated.compressed_summary_mode,
            compressed_summary_updated_at=updated.compressed_summary_updated_at,
        )

    @app.get("/sessions/{session_id}/archives/read", response_model=TextSliceResponse)
    async def read_archive_slice(
        session_id: str,
        chunk_name: str = Query(...),
        start_line: int = Query(default=1, ge=1),
    ) -> TextSliceResponse:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        paths = ws_layout.session_paths(session_id)
        target = (paths.archive_dir / Path(chunk_name).name).resolve()
        if target.parent != paths.archive_dir.resolve() or not target.exists():
            raise HTTPException(status_code=404, detail="Archive chunk not found")
        lines = target.read_text(encoding="utf-8").splitlines()
        total = len(lines)
        start = min(start_line, max(1, total))
        end = min(total, start + _LINES_TO_SHOW - 1)
        return TextSliceResponse(
            name=target.name,
            path=str(target),
            start_line=start,
            end_line=end,
            total_lines=total,
            content="\n".join(lines[start - 1 : end]),
        )

    @app.get("/sessions/{session_id}/scratch", response_model=ScratchListResponse)
    async def list_scratch_files(session_id: str) -> ScratchListResponse:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        items: list[ScratchFileEntry] = []
        if ws_layout.scratch_dir.exists():
            for f in sorted(
                ws_layout.scratch_dir.iterdir(),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            ):
                if not f.is_file():
                    continue
                txt = f.read_text(encoding="utf-8", errors="replace")
                items.append(
                    ScratchFileEntry(
                        name=f.name,
                        path=str(f),
                        size_bytes=f.stat().st_size,
                        line_count=len(txt.splitlines()),
                    )
                )
        return ScratchListResponse(session_id=session_id, files=items)

    @app.get("/sessions/{session_id}/scratch/read", response_model=TextSliceResponse)
    async def read_scratch_slice(
        session_id: str,
        name: str = Query(...),
        start_line: int = Query(default=1, ge=1),
    ) -> TextSliceResponse:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        target = (ws_layout.scratch_dir / Path(name).name).resolve()
        if target.parent != ws_layout.scratch_dir.resolve() or not target.exists():
            raise HTTPException(status_code=404, detail="Scratch file not found")
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        total = len(lines)
        start = min(start_line, max(1, total))
        end = min(total, start + _LINES_TO_SHOW - 1)
        return TextSliceResponse(
            name=target.name,
            path=str(target),
            start_line=start,
            end_line=end,
            total_lines=total,
            content="\n".join(lines[start - 1 : end]),
        )

    @app.post("/sessions/{session_id}/archive", response_model=RolloverOutcome)
    async def archive_session(
        session_id: str, body: ArchiveRequest | None = None
    ) -> RolloverOutcome:
        if session_id in live_turns:
            raise HTTPException(status_code=409, detail="Cannot archive while a turn is running.")
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        ws_root = Path(session.workspace_root)
        ws_layout = WorkspaceLayout(ws_root, cfg.global_config_dir)
        archiver = ChunkArchiver(config=cfg, store=store)
        outcome, _ = await archiver.archive_turns(
            session=session,
            layout=ws_layout,
            force=True,
            all_turns=bool(body and body.all_turns),
            keep_recent_turns=body.keep_recent_turns if body else None,
        )
        return outcome

    @app.post("/sessions/{session_id}/compress", response_model=RolloverOutcome)
    async def compress_session(
        session_id: str, body: CompressRequest | None = None
    ) -> RolloverOutcome:
        if session_id in live_turns:
            raise HTTPException(status_code=409, detail="Cannot compress while a turn is running.")
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        ws_root = Path(session.workspace_root)
        ws_layout = WorkspaceLayout(ws_root, cfg.global_config_dir)
        archiver = ChunkArchiver(config=cfg, store=store)
        mode = body.mode if body else "llm"
        focus = body.focus if body else ""
        all_turns = bool(body and body.all_turns)
        keep_recent = body.keep_recent_turns if body else None
        if mode == "archive":
            outcome, _ = await archiver.archive_turns(
                session=session,
                layout=ws_layout,
                force=True,
                all_turns=all_turns,
                keep_recent_turns=keep_recent,
            )
            return outcome
        if mode == "fast":
            return await archiver.fast_compress(
                session=session,
                layout=ws_layout,
                focus=focus,
                all_turns=all_turns,
                keep_recent_turns=keep_recent,
            )
        return await archiver.llm_compress(
            session=session,
            layout=ws_layout,
            adapter=get_adapter(session.provider),
            focus=focus,
            all_turns=all_turns,
            keep_recent_turns=keep_recent,
        )

    @app.post("/sessions/{session_id}/checkpoint", response_model=RolloverOutcome)
    async def checkpoint_session(
        session_id: str, body: CheckpointRequest | None = None
    ) -> RolloverOutcome:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        ws_root = Path(session.workspace_root)
        ws_layout = WorkspaceLayout(ws_root, cfg.global_config_dir)
        archiver = ChunkArchiver(config=cfg, store=store)
        return await archiver.checkpoint(
            session=session,
            layout=ws_layout,
            note=body.note if body else "",
        )

    @app.post("/sessions/{session_id}/abort")
    async def abort_session(session_id: str) -> dict[str, Any]:
        turn = live_turns.get(session_id)
        if turn is not None:
            _stop_turn(turn, "Session aborted by user.")
        return {"session_id": session_id, "aborted": turn is not None}

    @app.get("/sessions/{session_id}/permissions")
    async def list_pending_permissions(session_id: str) -> list[dict[str, Any]]:
        return [
            payload
            for sid, payload, fut in pending_approvals.values()
            if sid == session_id and not fut.done()
        ]

    @app.post("/sessions/{session_id}/permissions/{request_id}")
    async def resolve_permission(
        session_id: str, request_id: str, body: PermissionResolveRequest
    ) -> dict[str, Any]:
        entry = pending_approvals.get(request_id)
        if entry is None or entry[0] != session_id:
            raise HTTPException(status_code=404, detail="Pending permission request not found")
        _, _, fut = entry
        if fut.done():
            raise HTTPException(status_code=409, detail="Permission request already resolved")
        allowed = body.scope != ApprovalScope.DENY
        reason = "Approved by user." if allowed else "Denied by user."
        decision = PermissionDecision(
            allowed=allowed,
            scope=body.scope,
            reason=reason,
            user_note=body.note,
        )
        fut.set_result(decision)
        return {"resolved": True, "allowed": allowed, "scope": body.scope.value}

    @app.get("/permissions/rules", response_model=list[StoredPermissionRule])
    async def list_permission_rules() -> list[StoredPermissionRule]:
        return await bundle.permissions.list_rules()

    @app.delete("/permissions/rules/{rule_id}")
    async def delete_permission_rule(rule_id: int) -> dict[str, Any]:
        await bundle.permissions.revoke_rule(rule_id)
        return {"deleted": True, "id": rule_id}

    @app.get("/sessions/{session_id}/snapshots", response_model=list[SnapshotEntry])
    async def list_session_snapshots(session_id: str) -> list[SnapshotEntry]:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        tools = bundle.for_workspace(session.workspace_root)
        return tools.snapshots.list_snapshots(session_id)

    @app.post(
        "/sessions/{session_id}/snapshots/{step_id}/restore",
        response_model=SnapshotEntry,
    )
    async def restore_session_snapshot(session_id: str, step_id: int) -> SnapshotEntry:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        tools = bundle.for_workspace(session.workspace_root)
        try:
            entry = tools.snapshots.restore_snapshot(session_id, step_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        bundle.graph_manager.invalidate(Path(session.workspace_root))
        return entry

    @app.get("/sessions/{session_id}/graph", response_model=GraphViewResponse)
    async def get_session_graph(session_id: str) -> GraphViewResponse:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        ws_root = Path(session.workspace_root)
        build_res = await bundle.graph_manager.ensure_graph(ws_root)
        overview_res = await bundle.graph_manager.graph_query(
            session, ToolCall(id="ui_overview", name="graph_query", arguments={"mode": "overview"})
        )
        stats_res = await bundle.graph_manager.graph_query(
            session, ToolCall(id="ui_stats", name="graph_query", arguments={"mode": "stats"})
        )
        return GraphViewResponse(
            session_id=session_id,
            build=build_res,
            overview=overview_res.output if overview_res.ok else (overview_res.error or ""),
            stats=stats_res.output if stats_res.ok else "",
            view=await asyncio.to_thread(bundle.graph_manager.map_view, ws_root),
        )

    @app.post(
        "/sessions/{session_id}/terminal/exec",
        response_model=TerminalExecResponse,
    )
    async def run_drawer_terminal(
        session_id: str, body: TerminalExecRequest
    ) -> TerminalExecResponse:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        tools = bundle.for_workspace(session.workspace_root)
        res = await tools.pty_runner.exec_cmd(
            session,
            ToolCall(
                id=f"term_{uuid.uuid4().hex[:8]}",
                name="exec_cmd",
                arguments={
                    "command": body.command,
                    "cwd": body.cwd,
                    "timeout_s": body.timeout_s,
                },
            ),
            typed_by_user=True,
        )
        return TerminalExecResponse(
            ok=res.ok,
            output=res.output,
            error=res.error,
            exit_code=res.exit_code,
            scratch_path=res.scratch_path,
        )

    @app.post(
        "/sessions/{session_id}/command",
        response_model=ChatCommandResponse,
    )
    async def run_chat_command(
        session_id: str, body: ChatCommandRequest
    ) -> ChatCommandResponse:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        ws_root = Path(session.workspace_root).resolve()
        cwd = Path.home().resolve() if session.chat_only else ws_root
        pol = TerminalPolicyEngine.evaluate(
            body.command,
            cwd,
            ws_root,
            session.terminal_mode,
            allow_elevated=session.chat_only,
            relax_cwd=session.chat_only,
        )
        if not pol.allowed:
            return ChatCommandResponse(
                ok=False,
                risk=pol.risk,
                reason=pol.reason,
                error=pol.reason,
            )
        if pol.requires_approval and not body.confirmed:
            return ChatCommandResponse(
                needs_confirmation=True,
                risk=pol.risk,
                reason=pol.reason,
            )
        tools = bundle.for_workspace(session.workspace_root)
        res = await tools.pty_runner.exec_cmd(
            session,
            ToolCall(
                id=f"inline_{uuid.uuid4().hex[:8]}",
                name="exec_cmd",
                arguments={"command": body.command, "timeout_s": body.timeout_s},
            ),
            typed_by_user=True,
        )
        return ChatCommandResponse(
            ok=res.ok,
            risk=pol.risk,
            reason=pol.reason,
            output=res.output,
            error=res.error,
            exit_code=res.exit_code,
        )

    @app.post("/sessions/{session_id}/graph/refresh", response_model=GraphBuildResult)
    async def refresh_session_graph(session_id: str) -> GraphBuildResult:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return await bundle.graph_manager.ensure_graph(
            Path(session.workspace_root), force=True
        )

    def _new_loop(
        turn: _LiveTurn,
        session: SessionInfo,
        terminal_mode: TerminalMode | None = None,
        *,
        attach_tests: bool = False,
    ) -> AgentLoop:
        """Create the loop for a message, with all tools. A mode given here overrides the session's."""
        loop = AgentLoop(
            config=cfg,
            layout=WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir),
            store=store,
            adapter=get_adapter(session.provider),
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
            bundle,
            store,
            cancel_event=turn.cancel,
            on_terminal_output=_on_terminal_output,
            on_explore_step=_on_explore_step,
            terminal_mode=terminal_mode,
            attach_tests=attach_tests,
        )
        return loop

    async def _prepare_turn(
        turn: _LiveTurn, body: ChatTurnRequest, attachments: list[Attachment]
    ) -> AsyncIterator[StreamEvent]:
        """Apply per-message settings and return the turn's event stream, ready to run."""
        session = await store.get_session(turn.session_id)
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
            session = await store.update_session_settings(
                session.id,
                reasoning_mode=next_mode,
                reasoning_level=next_level,
                preserve_thinking=body.preserve_thinking,
                chat_only=body.chat_only,
            )

        if session.chat_only and (body.animation or (body.animation is None and asks_for_animation(body.message) and all(a.kind != "image" for a in attachments))):
            root = Path(session.workspace_root)
            web = research_web or PublicWeb(bundle.for_workspace(root).web_tools.fetch_page)
            return AnimationRunner(
                adapter=get_adapter(session.provider),
                session=session,
                store=store,
                layout=WorkspaceLayout(root, cfg.global_config_dir),
                cancel=turn.cancel,
                web=web if session.web_enabled else None,
            ).run(body.message, attachments)
        loop = _new_loop(turn, session, attach_tests=True)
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
                engine_manager.context_of(session.active_model_id)
                if session.provider == ProviderType.LLAMA_CPP
                else None
            ),
        )

    async def _drive_turn(turn: _LiveTurn, begin: _Begin) -> None:
        """Run a turn to its end, independent of whether the client is still connected."""
        try:
            async for ev in await begin(turn):
                turn.events.put_nowait(ev)
        except asyncio.CancelledError:
            turn.events.put_nowait(
                StreamEvent(type="aborted", data={"reason": "cancelled_by_user"})
            )
            raise
        except Exception as exc:  # pragma: no cover - defensive SSE error boundary
            logging.getLogger(__name__).exception("An answer ended with an error")
            turn.events.put_nowait(
                StreamEvent(
                    type="error",
                    data={"message": f"{type(exc).__name__}: {exc}"},
                )
            )
        finally:
            if live_turns.get(turn.session_id) is turn:
                live_turns.pop(turn.session_id)
            turn.events.put_nowait(None)

    @app.post("/sessions/{session_id}/chat")
    async def chat_stream(session_id: str, body: ChatTurnRequest) -> StreamingResponse:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        folder = ws_layout.session_paths(session_id).attachments_dir
        attachments = load_attachments(folder, body.attachments)
        return _stream(
            await _start_turn(session_id, lambda turn: _prepare_turn(turn, body, attachments))
        )

    def _stream(turn: _LiveTurn) -> StreamingResponse:
        """Send the events of a turn to the client. The turn stops when the client goes away."""

        async def event_generator() -> AsyncIterator[str]:
            finished = False
            try:
                while True:
                    try:
                        ev = await asyncio.wait_for(
                            turn.events.get(), timeout=sse_keepalive_s
                        )
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    if ev is None:
                        finished = True
                        break
                    payload = json.dumps(ev.data, ensure_ascii=False)
                    yield f"event: {ev.type}\ndata: {payload}\n\n"
            finally:
                if not finished:
                    _stop_turn(turn, "Stream disconnected.")

        return StreamingResponse(event_generator(), media_type="text/event-stream")

    async def _start_research(session_id: str, work: ResearchWork) -> StreamingResponse:
        """Let a research take the place of a message, so that Stop works the same way."""

        async def begin(turn: _LiveTurn) -> AsyncIterator[StreamEvent]:
            return work(turn.cancel)

        return _stream(await _start_turn(session_id, begin, job="The research is running. Stop it first."))

    async def _start_job(session_id: str, work: JobWork) -> StreamingResponse:
        """Let a job take the place of a message, so that Stop and questions work the same way."""

        async def begin(turn: _LiveTurn) -> AsyncIterator[StreamEvent]:
            return work(lambda session, mode: _new_loop(turn, session, mode), turn.cancel)

        return _stream(await _start_turn(session_id, begin, job="The job is running. Pause it first."))

    def _busy_with(session_id: str) -> Busy | None:
        turn = live_turns.get(session_id)
        if turn is None or not turn.job:
            return "message" if turn else None
        return "stopping" if turn.cancel.is_set() else "job"

    app.include_router(build_chat_router(cfg, store, lambda sid: sid in live_turns))
    app.include_router(build_job_router(cfg, store, bundle, _start_job, _busy_with))
    app.include_router(
        build_research_router(cfg, store, bundle, get_adapter, research_web, _start_research, lambda sid: sid in live_turns)
    )
    app.include_router(build_engine_router(engine_manager))
    app.include_router(build_cloud_router(cfg, store, _forget_adapters))
    app.include_router(build_setup_router(first_setup))
    app.include_router(build_app_updates_router(app_updates, app_installer, lambda: bool(live_turns)))
    app.include_router(build_read_chats_router(engine_manager))
    app.include_router(build_report_router(cfg, engine_manager, last_errors, app_installer.kind))
    app.include_router(build_models_search_router(engine_manager))
    app.include_router(build_skill_router(cfg, store, layout, get_adapter))
    app.include_router(build_mcp_router(bundle.mcp))
    app.include_router(build_files_router(_all_known_workspaces))
    app.include_router(build_memory_router(store))
    app.include_router(build_spaces_router(cfg, store))
    app.include_router(build_git_router(cfg, store))
    app.include_router(build_servers_router(cfg, store, bundle.dev_servers))
    app.include_router(build_voice_router(cfg, auth_token=effective_token))
    return app
