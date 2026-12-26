"""Routes for built-in Git panel and isolated Git worktrees (Code mode)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig
from harnass.models import SessionInfo
from harnass.storage import SessionStore
from harnass.tools import git_ops


class GitPathsRequest(BaseModel):
    workspace_root: str | None = None
    paths: list[str] = Field(default_factory=list)


class GitCommitRequest(BaseModel):
    workspace_root: str | None = None
    message: str = Field(min_length=1, max_length=2_000)


class GitCheckoutRequest(BaseModel):
    workspace_root: str | None = None
    branch: str = Field(min_length=1, max_length=160)
    create: bool = False


class GitDiffResponse(BaseModel):
    diff: str


class GitActionResponse(BaseModel):
    ok: bool = True
    message: str = ""


def build_git_router(cfg: HarnessConfig, store: SessionStore) -> APIRouter:
    router = APIRouter()

    def _resolve(raw: str | None) -> Path:
        return Path(raw).expanduser().resolve() if raw else cfg.resolve_workspace()

    @router.get("/workspaces/git/status", response_model=git_ops.GitStatusResponse)
    async def git_status(workspace_root: str | None = Query(default=None)) -> git_ops.GitStatusResponse:
        try:
            return await git_ops.get_status(_resolve(workspace_root))
        except git_ops.GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/workspaces/git/diff", response_model=GitDiffResponse)
    async def git_diff(
        workspace_root: str | None = Query(default=None),
        path: str = Query(default=""),
        staged: bool = Query(default=False),
    ) -> GitDiffResponse:
        try:
            return GitDiffResponse(diff=await git_ops.get_diff(_resolve(workspace_root), path=path, staged=staged))
        except git_ops.GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/workspaces/git/stage", response_model=GitActionResponse)
    async def git_stage(body: GitPathsRequest) -> GitActionResponse:
        try:
            await git_ops.stage_paths(_resolve(body.workspace_root), body.paths)
            return GitActionResponse(message="Staged.")
        except git_ops.GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/workspaces/git/unstage", response_model=GitActionResponse)
    async def git_unstage(body: GitPathsRequest) -> GitActionResponse:
        try:
            await git_ops.unstage_paths(_resolve(body.workspace_root), body.paths)
            return GitActionResponse(message="Unstaged.")
        except git_ops.GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/workspaces/git/discard", response_model=GitActionResponse)
    async def git_discard(body: GitPathsRequest) -> GitActionResponse:
        try:
            await git_ops.discard_paths(_resolve(body.workspace_root), body.paths)
            return GitActionResponse(message="Discarded.")
        except git_ops.GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/workspaces/git/commit", response_model=GitActionResponse)
    async def git_commit(body: GitCommitRequest) -> GitActionResponse:
        try:
            out = await git_ops.commit(_resolve(body.workspace_root), body.message)
            return GitActionResponse(message=out or "Committed.")
        except git_ops.GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/workspaces/git/branches", response_model=list[git_ops.GitBranchInfo])
    async def git_branches(workspace_root: str | None = Query(default=None)) -> list[git_ops.GitBranchInfo]:
        try:
            return await git_ops.list_branches(_resolve(workspace_root))
        except git_ops.GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/workspaces/git/checkout", response_model=GitActionResponse)
    async def git_checkout(body: GitCheckoutRequest) -> GitActionResponse:
        try:
            await git_ops.checkout_branch(_resolve(body.workspace_root), body.branch, create=body.create)
            return GitActionResponse(message=f"Switched to {body.branch}.")
        except git_ops.GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/workspaces/git/log", response_model=list[git_ops.GitLogEntry])
    async def git_log(
        workspace_root: str | None = Query(default=None),
        limit: int = Query(default=20, ge=1, le=100),
    ) -> list[git_ops.GitLogEntry]:
        try:
            return await git_ops.get_log(_resolve(workspace_root), limit=limit)
        except git_ops.GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ---------------------------------------------------------------- worktrees

    @router.get("/sessions/{session_id}/worktree/diff", response_model=GitDiffResponse)
    async def worktree_diff(session_id: str) -> GitDiffResponse:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        if not session.worktree_branch or not session.worktree_base_root:
            raise HTTPException(status_code=400, detail="This session is not running in a worktree.")
        try:
            return GitDiffResponse(
                diff=await git_ops.diff_worktree(Path(session.worktree_base_root), session.worktree_branch)
            )
        except git_ops.GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/sessions/{session_id}/worktree/merge", response_model=dict[str, Any])
    async def worktree_merge(session_id: str) -> dict[str, Any]:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        if not session.worktree_branch or not session.worktree_base_root:
            raise HTTPException(status_code=400, detail="This session is not running in a worktree.")
        try:
            result = await git_ops.merge_worktree(
                Path(session.worktree_base_root),
                Path(session.workspace_root),
                session.worktree_branch,
            )
            return result
        except git_ops.GitError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/sessions/{session_id}/worktree/discard", response_model=SessionInfo)
    async def worktree_discard(session_id: str) -> SessionInfo:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        if not session.worktree_branch or not session.worktree_base_root:
            raise HTTPException(status_code=400, detail="This session is not running in a worktree.")
        try:
            await git_ops.discard_worktree(
                Path(session.worktree_base_root),
                Path(session.workspace_root),
                session.worktree_branch,
            )
        except git_ops.GitError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        updated = await store.update_session_settings(
            session_id,
            worktree_branch="",
            worktree_base_root="",
        )
        return updated

    return router
