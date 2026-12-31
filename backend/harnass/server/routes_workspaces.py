"""Routes for project folders: which ones the app knows, their notes for the model, and their files."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from harnass.config import HarnessConfig
from harnass.engine.prompt import PromptAssembler, estimate_tokens
from harnass.engine.retrieval import close_indexes
from harnass.engine.session_start import read_project_notes
from harnass.letters import whole
from harnass.runtime.manager import EngineManager
from harnass.server.live_turns import LiveTurns
from harnass.server.sessions import delete_agents_of, remove_session_files, stop_session
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import Phase2ToolBundle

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


class WorkspaceFilesResponse(BaseModel):
    """Filtered workspace file paths for `@file` composer autocomplete."""

    workspace_root: str
    files: list[str]


class WorkspaceRegisterRequest(BaseModel):
    """Validate and register a workspace directory."""

    workspace_root: str


class WorkspacesResponse(BaseModel):
    """Active workspace root and all known isolated workspaces."""

    workspace_root: str
    workspaces: list[str]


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


def normalize_workspace(raw: str | Path) -> str:
    return str(Path(raw).expanduser().resolve())


def dedupe_workspaces(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        norm = normalize_workspace(item)
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def resolve_workspace(cfg: HarnessConfig, raw: str | None) -> Path:
    return Path(raw).expanduser().resolve() if raw else cfg.resolve_workspace()


async def all_known_workspaces(cfg: HarnessConfig, store: SessionStore) -> list[str]:
    session_ws = await store.list_workspaces()
    default_ws = normalize_workspace(cfg.resolve_workspace())
    known = dedupe_workspaces([default_ws, *cfg.saved_workspaces, *session_ws])
    return [ws for ws in known if ws != str(cfg.chats_dir)]


def _project_prompts_response(cfg: HarnessConfig, ws_root: Path) -> ProjectPromptsResponse:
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


def _collect_workspace_files(ws_root: Path) -> list[str]:
    collected: list[str] = []
    for root, dirs, files in os.walk(ws_root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in _WS_FILES_IGNORED)
        for fname in sorted(files):
            collected.append(whole((Path(root) / fname).relative_to(ws_root).as_posix()))
            if len(collected) >= 5000:
                return collected
    return collected


def build_workspaces_router(
    cfg: HarnessConfig, store: SessionStore, bundle: Phase2ToolBundle, turns: LiveTurns, engine_manager: EngineManager
) -> APIRouter:
    router = APIRouter()
    files_seen: dict[Path, tuple[float, list[str]]] = {}  # when a folder was looked through, and what was there

    @router.get("/workspaces", response_model=WorkspacesResponse)
    async def list_workspaces() -> WorkspacesResponse:
        return WorkspacesResponse(
            workspace_root=str(cfg.resolve_workspace()),
            workspaces=await all_known_workspaces(cfg, store),
        )

    @router.post("/workspaces", response_model=WorkspacesResponse)
    async def add_workspace(body: WorkspaceRegisterRequest) -> WorkspacesResponse:
        ws_root = resolve_workspace(cfg, body.workspace_root)
        if not ws_root.exists() or not ws_root.is_dir():
            raise HTTPException(
                status_code=404, detail=f"Workspace directory not found: {ws_root}"
            )
        WorkspaceLayout(ws_root, cfg.global_config_dir).ensure_initialized()
        prev_str = normalize_workspace(cfg.resolve_workspace())
        ws_str = str(ws_root)
        cfg.workspace_root = ws_root
        cfg.saved_workspaces = dedupe_workspaces([ws_str, prev_str, *cfg.saved_workspaces])
        cfg.save_user_settings()
        return WorkspacesResponse(
            workspace_root=ws_str,
            workspaces=await all_known_workspaces(cfg, store),
        )

    @router.delete("/workspaces", response_model=WorkspacesResponse)
    async def remove_workspace(
        workspace_root: str = Query(...),
        delete_sessions: bool = Query(default=True),
    ) -> WorkspacesResponse:
        target = normalize_workspace(workspace_root)
        target_path = Path(target)
        files_seen.pop(target_path, None)
        await asyncio.to_thread(close_indexes, target_path)
        if delete_sessions:
            ws_sessions = await store.list_sessions(workspace_root=target_path)
            for s in ws_sessions:
                await stop_session(turns, bundle, s.id, "Workspace deleted.")
            deleted_sessions = await store.delete_sessions_for_workspace(target_path)
            for s in deleted_sessions:
                await remove_session_files(cfg, s.workspace_root, s.id)
                await delete_agents_of(cfg, store, s.id)
            if deleted_sessions:
                engine_manager.forget_read_chats()

        cfg.saved_workspaces = [
            ws for ws in cfg.saved_workspaces if normalize_workspace(ws) != target
        ]
        if normalize_workspace(cfg.resolve_workspace()) == target:
            remaining = [
                ws
                for ws in await store.list_workspaces()
                if normalize_workspace(ws) != target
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
            workspaces=await all_known_workspaces(cfg, store),
        )

    @router.get("/workspace/prompts", response_model=ProjectPromptsResponse)
    async def get_project_prompts(
        workspace_root: str | None = Query(default=None),
    ) -> ProjectPromptsResponse:
        return _project_prompts_response(cfg, resolve_workspace(cfg, workspace_root))

    @router.put("/workspace/prompts", response_model=ProjectPromptsResponse)
    async def update_project_prompts(
        body: UpdateProjectPromptsRequest,
    ) -> ProjectPromptsResponse:
        ws_root = resolve_workspace(cfg, body.workspace_root)
        if not ws_root.exists() or not ws_root.is_dir():
            raise HTTPException(
                status_code=404, detail=f"Workspace directory not found: {ws_root}"
            )
        WorkspaceLayout(ws_root, cfg.global_config_dir).write_project_prompts(
            project_rules=body.project_rules,
            project_brief=body.project_brief,
        )
        return _project_prompts_response(cfg, ws_root)

    @router.get("/workspace/files", response_model=WorkspaceFilesResponse)
    async def list_workspace_files(
        workspace_root: str | None = Query(default=None),
        q: str = Query(default=""),
    ) -> WorkspaceFilesResponse:
        ws_root = resolve_workspace(cfg, workspace_root)
        if not ws_root.exists() or not ws_root.is_dir():
            files_seen.pop(ws_root, None)
            return WorkspaceFilesResponse(workspace_root=str(ws_root), files=[])

        now = time.monotonic()
        cached = files_seen.get(ws_root)
        if cached is not None and (now - cached[0]) < 5.0:
            all_paths = cached[1]
        else:
            all_paths = await asyncio.to_thread(_collect_workspace_files, ws_root)
            files_seen[ws_root] = (time.monotonic(), all_paths)

        q_low = q.strip().lower()
        found = (
            [rel for rel in all_paths if q_low in rel.lower()][:100]
            if q_low
            else all_paths[:100]
        )
        return WorkspaceFilesResponse(workspace_root=str(ws_root), files=found)

    return router
