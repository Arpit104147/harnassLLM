"""Routes for the tools a user has in a session: the way back, the map of the project, and the terminal."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from harnass.models import ToolCall
from harnass.permissions.policy import TerminalPolicyEngine
from harnass.server.sessions import find_session
from harnass.storage import SessionStore
from harnass.tools import GraphBuildResult, MapView, Phase2ToolBundle, SnapshotEntry


class GraphViewResponse(BaseModel):
    """Graphify AST build summary, overview markdown, and statistics."""

    session_id: str
    build: GraphBuildResult
    overview: str
    stats: str
    view: MapView = Field(default_factory=MapView)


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


def build_session_tools_router(store: SessionStore, bundle: Phase2ToolBundle) -> APIRouter:
    router = APIRouter()

    @router.get("/sessions/{session_id}/snapshots", response_model=list[SnapshotEntry])
    async def list_session_snapshots(session_id: str) -> list[SnapshotEntry]:
        session = await find_session(store, session_id)
        if not Path(session.workspace_root).is_dir():
            return []  # the chat of a project that is gone can still be read
        tools = bundle.for_workspace(session.workspace_root)
        return tools.snapshots.list_snapshots(session_id)

    @router.post(
        "/sessions/{session_id}/snapshots/{step_id}/restore",
        response_model=SnapshotEntry,
    )
    async def restore_session_snapshot(session_id: str, step_id: int) -> SnapshotEntry:
        session = await find_session(store, session_id)
        tools = bundle.for_workspace(session.workspace_root)
        try:
            entry = tools.snapshots.restore_snapshot(session_id, step_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=409, detail=f"The file could not be put back: {exc.strerror or exc}. It is unchanged.") from exc
        bundle.graph_manager.invalidate(Path(session.workspace_root))
        return entry

    @router.get("/sessions/{session_id}/graph", response_model=GraphViewResponse)
    async def get_session_graph(session_id: str) -> GraphViewResponse:
        session = await find_session(store, session_id)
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

    @router.post(
        "/sessions/{session_id}/terminal/exec",
        response_model=TerminalExecResponse,
    )
    async def run_drawer_terminal(
        session_id: str, body: TerminalExecRequest
    ) -> TerminalExecResponse:
        session = await find_session(store, session_id)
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

    @router.post(
        "/sessions/{session_id}/command",
        response_model=ChatCommandResponse,
    )
    async def run_chat_command(
        session_id: str, body: ChatCommandRequest
    ) -> ChatCommandResponse:
        session = await find_session(store, session_id)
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

    @router.post("/sessions/{session_id}/graph/refresh", response_model=GraphBuildResult)
    async def refresh_session_graph(session_id: str) -> GraphBuildResult:
        session = await find_session(store, session_id)
        return await bundle.graph_manager.ensure_graph(
            Path(session.workspace_root), force=True
        )

    return router
