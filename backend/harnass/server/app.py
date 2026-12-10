"""FastAPI daemon exposing model discovery, preflight checks, sessions, and SSE chat."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from harnass import __version__
from harnass.config import (
    HarnessConfig,
    ProviderType,
    ReasoningMode,
    RolloverMode,
    TerminalMode,
)
from harnass.engine.archive import ChunkArchiver, build_archive_manifest
from harnass.engine.loop import AgentLoop
from harnass.engine.skills import SkillDocument, SkillRegistry
from harnass.engine.worklog import EnginePreflightCheck
from harnass.models import (
    LoadedModelInfo,
    PreflightReport,
    RolloverOutcome,
    SessionInfo,
    StreamEvent,
    ToolCall,
)
from harnass.permissions.broker import (
    ApprovalScope,
    PermissionDecision,
    PermissionPromptRequest,
    StoredPermissionRule,
)
from harnass.providers import BaseProviderAdapter, ProviderError, create_provider_adapter
from harnass.storage import SessionStore, TranscriptLogger, WorkspaceLayout
from harnass.tools import (
    GraphBuildResult,
    SnapshotEntry,
    attach_phase2_tools,
    build_phase2_bundle,
)


class CreateSessionRequest(BaseModel):
    """Payload to create a new harness session."""

    workspace_root: str | None = None
    title: str = "New Session"
    provider: ProviderType = ProviderType.LM_STUDIO
    active_model_id: str
    web_enabled: bool = False
    terminal_mode: TerminalMode = TerminalMode.ADVANCED
    reasoning_mode: ReasoningMode = ReasoningMode.FAST
    rollover_mode: RolloverMode = RolloverMode.AUTO


class UpdateSessionRequest(BaseModel):
    """Payload to mutate session runtime settings or switch models."""

    provider: ProviderType | None = None
    active_model_id: str | None = None
    web_enabled: bool | None = None
    terminal_mode: TerminalMode | None = None
    reasoning_mode: ReasoningMode | None = None
    rollover_mode: RolloverMode | None = None


class CheckpointRequest(BaseModel):
    """Optional note for archiving the active subtask via `/checkpoint`."""

    note: str = ""


class CompressRequest(BaseModel):
    """Parameters for manual `/compress` chunk rollover."""

    keep_recent_turns: int | None = None


class ChatTurnRequest(BaseModel):
    """Payload to stream a user message through AgentLoop."""

    message: str
    engine_context_length: int | None = None
    plan_mode: bool = False
    skill: str | None = None
    reasoning_mode: ReasoningMode | None = None


class SaveSkillRequest(BaseModel):
    """Payload to create or update an editable `.md` skill template."""

    content: str
    scope: Literal["workspace", "global"] = "workspace"


class PreflightRequest(BaseModel):
    """Payload to run an iGPU engine preflight check."""

    provider: ProviderType = ProviderType.LM_STUDIO
    model_id: str


class PermissionResolveRequest(BaseModel):
    """User resolution for a pending permission request."""

    scope: ApprovalScope
    note: str | None = None


def create_app(
    config: HarnessConfig | None = None,
    adapter_overrides: dict[ProviderType, BaseProviderAdapter] | None = None,
    auto_allow_workspace_edits: bool = False,
) -> FastAPI:
    """Create configured FastAPI app instance."""
    cfg = config or HarnessConfig()
    layout = WorkspaceLayout(cfg.resolve_workspace(), cfg.global_config_dir)
    store = SessionStore(layout.sessions_db_path)
    adapters: dict[ProviderType, BaseProviderAdapter] = dict(adapter_overrides or {})
    active_cancels: dict[str, asyncio.Event] = {}
    session_event_queues: dict[str, asyncio.Queue[StreamEvent | None]] = {}
    pending_approvals: dict[
        str, tuple[str, dict[str, Any], asyncio.Future[PermissionDecision]]
    ] = {}

    async def _http_approval_callback(
        req: PermissionPromptRequest,
    ) -> PermissionDecision:
        queue = session_event_queues.get(req.session_id)
        if queue is None:
            return PermissionDecision(
                allowed=False,
                scope=ApprovalScope.DENY,
                reason="No interactive approval stream attached to session.",
            )
        req_id = uuid.uuid4().hex[:12]
        fut: asyncio.Future[PermissionDecision] = asyncio.get_running_loop().create_future()
        payload = {"request_id": req_id, **req.model_dump()}
        pending_approvals[req_id] = (req.session_id, payload, fut)
        await queue.put(StreamEvent(type="permission_request", data=payload))
        try:
            return await asyncio.wait_for(fut, timeout=300.0)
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
        auto_allow_workspace_edits=auto_allow_workspace_edits,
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

    def get_adapter(provider: ProviderType) -> BaseProviderAdapter:
        if provider not in adapters:
            adapters[provider] = create_provider_adapter(provider, cfg)
        return adapters[provider]

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        layout.ensure_initialized()
        await store.initialize()
        await bundle.initialize()
        try:
            yield
        finally:
            for req_id, (_, _, fut) in list(pending_approvals.items()):
                pending_approvals.pop(req_id, None)
                if not fut.done():
                    fut.set_result(
                        PermissionDecision(
                            allowed=False,
                            scope=ApprovalScope.DENY,
                            reason="Server shutting down.",
                        )
                    )
            await bundle.close()
            await store.close()
            for adapter in adapters.values():
                close_fn = getattr(adapter, "close", None)
                if callable(close_fn):
                    res = close_fn()
                    if asyncio.iscoroutine(res):
                        await res

    app = FastAPI(title="harnassLLM Daemon", version=__version__, lifespan=lifespan)
    app.state.config = cfg
    app.state.layout = layout
    app.state.store = store
    app.state.bundle = bundle

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/models", response_model=list[LoadedModelInfo])
    async def list_models(
        provider: ProviderType = Query(default=ProviderType.LM_STUDIO),
    ) -> list[LoadedModelInfo]:
        adapter = get_adapter(provider)
        try:
            return await adapter.list_models()
        except ProviderError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/preflight", response_model=PreflightReport)
    async def run_preflight(body: PreflightRequest) -> PreflightReport:
        adapter = get_adapter(body.provider)
        return await EnginePreflightCheck.run(adapter, body.provider, body.model_id, cfg)

    @app.post("/sessions", response_model=SessionInfo)
    async def create_session(body: CreateSessionRequest) -> SessionInfo:
        ws_path = (
            Path(body.workspace_root).expanduser().resolve()
            if body.workspace_root
            else cfg.resolve_workspace()
        )
        ws_layout = WorkspaceLayout(ws_path, cfg.global_config_dir)
        ws_layout.ensure_initialized()
        session = await store.create_session(
            workspace_root=ws_path,
            provider=body.provider,
            active_model_id=body.active_model_id,
            title=body.title,
            web_enabled=body.web_enabled,
            terminal_mode=body.terminal_mode,
            reasoning_mode=body.reasoning_mode,
            rollover_mode=body.rollover_mode,
        )
        ws_layout.session_paths(session.id)
        if cfg.auto_index_graph:
            await bundle.graph_manager.ensure_graph(ws_path)
        return session

    @app.get("/sessions", response_model=list[SessionInfo])
    async def list_sessions() -> list[SessionInfo]:
        return await store.list_sessions()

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
            return await store.update_session_settings(
                session_id,
                provider=body.provider,
                active_model_id=body.active_model_id,
                web_enabled=body.web_enabled,
                terminal_mode=body.terminal_mode,
                reasoning_mode=body.reasoning_mode,
                rollover_mode=body.rollover_mode,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/sessions/{session_id}/worklog")
    async def get_worklog(session_id: str) -> dict[str, Any]:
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
        return {
            "session_id": session_id,
            "worklog_path": str(paths.worklog_path),
            "handoff_path": str(ws_layout.handoff_path),
            "worklog": worklog,
            "handoff": handoff,
        }

    @app.get("/sessions/{session_id}/transcript")
    async def get_transcript(session_id: str) -> dict[str, Any]:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        paths = ws_layout.session_paths(session_id)
        messages = await store.get_all_messages(session_id, include_archived=True)
        entries = TranscriptLogger.read_entries(paths.transcript_path)
        return {
            "session_id": session_id,
            "transcript_path": str(paths.transcript_path),
            "message_count": len(messages),
            "messages": [m.model_dump() for m in messages],
            "jsonl_count": len(entries),
        }

    @app.get("/sessions/{session_id}/archives")
    async def list_session_archives(session_id: str) -> dict[str, Any]:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        chunks = await store.list_archive_chunks(session_id)
        return {
            "session_id": session_id,
            "chunks": [c.model_dump() for c in chunks],
            "manifest": build_archive_manifest(chunks),
        }

    @app.post("/sessions/{session_id}/compress", response_model=RolloverOutcome)
    async def compress_session(
        session_id: str, body: CompressRequest | None = None
    ) -> RolloverOutcome:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        ws_root = Path(session.workspace_root)
        ws_layout = WorkspaceLayout(ws_root, cfg.global_config_dir)
        archiver = ChunkArchiver(config=cfg, store=store)
        graph_ready = (ws_root / "graphify-out" / "graph.json").exists()
        return await archiver.compress_turns(
            session=session,
            layout=ws_layout,
            force=True,
            keep_recent_turns=body.keep_recent_turns if body else None,
            graph_ready=graph_ready,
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
        graph_ready = (ws_root / "graphify-out" / "graph.json").exists()
        return await archiver.checkpoint(
            session=session,
            layout=ws_layout,
            note=body.note if body else "",
            graph_ready=graph_ready,
        )

    @app.post("/sessions/{session_id}/abort")
    async def abort_session(session_id: str) -> dict[str, Any]:
        ev = active_cancels.get(session_id)
        _cancel_session_approvals(session_id, "Session aborted by user.")
        if ev is not None:
            ev.set()
            return {"session_id": session_id, "aborted": True}
        return {"session_id": session_id, "aborted": False}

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

    @app.get("/sessions/{session_id}/graph")
    async def get_session_graph(session_id: str) -> dict[str, Any]:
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
        return {
            "session_id": session_id,
            "build": build_res.model_dump(),
            "overview": overview_res.output if overview_res.ok else overview_res.error,
            "stats": stats_res.output if stats_res.ok else "",
        }

    @app.post("/sessions/{session_id}/graph/refresh", response_model=GraphBuildResult)
    async def refresh_session_graph(session_id: str) -> GraphBuildResult:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return await bundle.graph_manager.ensure_graph(
            Path(session.workspace_root), force=True
        )

    @app.get("/skills", response_model=list[SkillDocument])
    async def list_skills(
        workspace_root: str | None = Query(default=None),
    ) -> list[SkillDocument]:
        ws_layout = (
            WorkspaceLayout(Path(workspace_root).expanduser().resolve(), cfg.global_config_dir)
            if workspace_root
            else layout
        )
        return list(SkillRegistry.load_all(ws_layout).values())

    @app.put("/skills/{skill_name}", response_model=SkillDocument)
    async def upsert_skill(
        skill_name: str,
        body: SaveSkillRequest,
        workspace_root: str | None = Query(default=None),
    ) -> SkillDocument:
        ws_layout = (
            WorkspaceLayout(Path(workspace_root).expanduser().resolve(), cfg.global_config_dir)
            if workspace_root
            else layout
        )
        try:
            return SkillRegistry.save_skill(
                ws_layout, skill_name, body.content, scope=body.scope
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/sessions/{session_id}/chat")
    async def chat_stream(session_id: str, body: ChatTurnRequest) -> StreamingResponse:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        if body.reasoning_mode is not None and body.reasoning_mode != session.reasoning_mode:
            session = await store.update_session_settings(
                session_id, reasoning_mode=body.reasoning_mode
            )

        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        adapter = get_adapter(session.provider)
        cancel_ev = asyncio.Event()
        active_cancels[session_id] = cancel_ev
        event_queue: asyncio.Queue[StreamEvent | None] = asyncio.Queue()
        session_event_queues[session_id] = event_queue

        loop = AgentLoop(
            config=cfg,
            layout=ws_layout,
            store=store,
            adapter=adapter,
        )

        async def _on_terminal_output(delta: str) -> None:
            await event_queue.put(
                StreamEvent(type="terminal_delta", data={"delta": delta})
            )

        attach_phase2_tools(
            loop,
            session,
            bundle,
            store,
            cancel_event=cancel_ev,
            on_terminal_output=_on_terminal_output,
        )

        async def _drive_turn() -> None:
            try:
                async for ev in loop.run_turn(
                    session=session,
                    user_text=body.message,
                    cancel_event=cancel_ev,
                    forced_skill=body.skill,
                    plan_mode=body.plan_mode,
                    engine_context_length=body.engine_context_length,
                ):
                    await event_queue.put(ev)
            except Exception as exc:  # pragma: no cover - defensive SSE error boundary
                await event_queue.put(
                    StreamEvent(
                        type="error",
                        data={"message": f"{type(exc).__name__}: {exc}"},
                    )
                )
            finally:
                await event_queue.put(None)

        async def event_generator() -> AsyncIterator[str]:
            driver = asyncio.create_task(_drive_turn())
            try:
                while True:
                    ev = await event_queue.get()
                    if ev is None:
                        break
                    payload = json.dumps(ev.data, ensure_ascii=False)
                    yield f"event: {ev.type}\ndata: {payload}\n\n"
            finally:
                cancel_ev.set()
                _cancel_session_approvals(session_id, "Stream disconnected.")
                if not driver.done():
                    driver.cancel()
                    with suppress(asyncio.CancelledError):
                        await driver
                active_cancels.pop(session_id, None)
                session_event_queues.pop(session_id, None)

        return StreamingResponse(event_generator(), media_type="text/event-stream")

    return app
