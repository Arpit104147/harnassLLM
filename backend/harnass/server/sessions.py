"""What several routes do with a session: finding it, stopping its work and removing its files."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel

from harnass.config import HarnessConfig
from harnass.models import SessionInfo
from harnass.server.live_turns import LiveTurns
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import Phase2ToolBundle, git_ops
from harnass.tools.save_points import SavePointError, SavePoints


async def find_session(store: SessionStore, session_id: str) -> SessionInfo:
    """Return a session, or answer the request with 404."""
    session = await store.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


async def stop_session(turns: LiveTurns, bundle: Phase2ToolBundle, session_id: str, reason: str) -> None:
    """Stop a running turn and any managed dev servers so nothing lingers after a delete."""
    await bundle.dev_servers.stop_for_session(session_id)
    await bundle.browsers.close(session_id)
    bundle.browsers.forget(session_id)
    turn = turns.running.get(session_id)
    if turn is not None:
        turns.stop(turn, reason)
        await turns.finish_stopped(turn)


async def remove_session_files(cfg: HarnessConfig, ws_root: Path | str, session_id: str) -> None:
    ws_layout = WorkspaceLayout(Path(ws_root), cfg.global_config_dir)
    with suppress(SavePointError, ValueError):
        await SavePoints(ws_layout, session_id).forget()
    session_dir = (ws_layout.sessions_dir / session_id).resolve()
    if session_dir.parent == ws_layout.sessions_dir.resolve() and session_dir.exists():
        shutil.rmtree(session_dir, ignore_errors=True)


# ---------------------------------------------------------------- the agents of Multi-Agent Mode


class AgentWork(BaseModel):
    """Work of an agent that was not merged. It is on a branch of the project."""

    session_id: str
    chat_id: str
    title: str
    role: str
    branch: str
    project: str
    folder: str = ""  # where the branch is checked out


async def work_of_agents(
    store: SessionStore, chat_id: str | None = None, *, at_work: Callable[[str], bool] = lambda _: False
) -> list[AgentWork]:
    """What agents left on their branches, without those of chats whose agents are `at_work`.

    A branch that never held anything, such as after a crash, is taken away here.
    """
    found = []
    for session, role in await store.agent_sessions(chat_id):
        if not session.worktree_branch or at_work(session.parent_session_id) or not Path(session.worktree_base_root).is_dir():
            continue
        root = Path(session.worktree_base_root)
        with suppress(git_ops.GitError):
            if await git_ops.holds_work(root, session.worktree_branch):
                folder = await git_ops.worktree_of(root, session.worktree_branch)
                found.append(
                    AgentWork(
                        session_id=session.id, chat_id=session.parent_session_id, title=session.title, role=role,
                        branch=session.worktree_branch, project=session.worktree_base_root, folder=str(folder or ""),
                    )
                )  # fmt: skip
            else:
                await git_ops.discard_branch(root, session.worktree_branch)
                await store.update_session_settings(session.id, worktree_branch="", worktree_base_root="")
    return found


async def forget_agent(cfg: HarnessConfig, store: SessionStore, session_id: str) -> None:
    """The work of an agent is decided about. When its chat is deleted, its session goes, too."""
    session = await store.update_session_settings(session_id, worktree_branch="", worktree_base_root="")
    if await store.get_session(session.parent_session_id) is None:
        await _delete_agent(cfg, store, session)


async def _delete_agent(cfg: HarnessConfig, store: SessionStore, session: SessionInfo) -> None:
    await store.delete_session(session.id)
    if Path(session.workspace_root).is_dir():
        await remove_session_files(cfg, session.workspace_root, session.id)


async def delete_agents_of(cfg: HarnessConfig, store: SessionStore, chat_id: str) -> None:
    """Delete the agents of a deleted chat, which no list shows. Those with work that was not merged stay until it is decided about."""
    left = {work.session_id for work in await work_of_agents(store, chat_id)}
    for session, _ in await store.agent_sessions(chat_id):
        if session.id not in left:
            await _delete_agent(cfg, store, session)
