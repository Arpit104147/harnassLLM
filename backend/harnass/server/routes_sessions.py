"""Routes for sessions: a new one, the list of all, their settings, and deleting one."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, StringConstraints

from harnass.config import HarnessConfig, ProviderType, ReasoningMode, RolloverMode, TerminalMode
from harnass.engine.dialects import ModelDialectRegistry
from harnass.models import SessionInfo
from harnass.runtime.manager import EngineManager
from harnass.server.live_turns import LiveTurns
from harnass.server.routes_workspaces import dedupe_workspaces, resolve_workspace
from harnass.server.sessions import delete_agents_of, find_session, remove_session_files, stop_session
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import Phase2ToolBundle, git_ops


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
    # How the chat shortens itself when rollover_mode is auto. Empty: as in the settings
    auto_rollover_strategy: Literal["", "archive", "fast_compress", "smart_compress"] = ""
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
    auto_rollover_strategy: Literal["", "archive", "fast_compress", "smart_compress"] | None = None


class DeleteSessionResponse(BaseModel):
    """Confirmation payload after deleting a chat session."""

    deleted: bool
    id: str
    workspace_root: str


def build_sessions_router(
    cfg: HarnessConfig, store: SessionStore, bundle: Phase2ToolBundle, turns: LiveTurns, engine_manager: EngineManager
) -> APIRouter:
    router = APIRouter()

    @router.post("/sessions", response_model=SessionInfo)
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
            auto_rollover_strategy=body.auto_rollover_strategy,
            session_id=new_id,
        )
        ws_layout.session_paths(session.id)
        if ws_path != cfg.chats_dir and not wt_base_root:
            cfg.saved_workspaces = dedupe_workspaces([str(ws_path), *cfg.saved_workspaces])
        if cfg.auto_index_graph and not session.chat_only:
            await bundle.graph_manager.ensure_graph(ws_path)
        return session

    @router.get("/sessions", response_model=list[SessionInfo])
    async def list_sessions(
        workspace_root: str | None = Query(default=None),
    ) -> list[SessionInfo]:
        ws_filter = resolve_workspace(cfg, workspace_root) if workspace_root else None
        sessions = await store.list_sessions(workspace_root=ws_filter, agents=False)  # agents show in their own chat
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

    @router.delete("/sessions/{session_id}", response_model=DeleteSessionResponse)
    async def delete_session(session_id: str) -> DeleteSessionResponse:
        await stop_session(turns, bundle, session_id, "Session deleted.")
        deleted = await store.delete_session(session_id)
        if deleted is None:
            raise HTTPException(status_code=404, detail="Session not found")
        await remove_session_files(cfg, deleted.workspace_root, session_id)
        await delete_agents_of(cfg, store, session_id)
        engine_manager.forget_read_chats()
        return DeleteSessionResponse(
            deleted=True,
            id=session_id,
            workspace_root=deleted.workspace_root,
        )

    @router.get("/sessions/{session_id}", response_model=SessionInfo)
    async def get_session(session_id: str) -> SessionInfo:
        session = await find_session(store, session_id)
        return session

    @router.patch("/sessions/{session_id}", response_model=SessionInfo)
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
                auto_rollover_strategy=body.auto_rollover_strategy,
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

    return router
