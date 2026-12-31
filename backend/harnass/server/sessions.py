"""What several routes do with a session: finding it, stopping its work and removing its files."""

from __future__ import annotations

import shutil
from contextlib import suppress
from pathlib import Path

from fastapi import HTTPException

from harnass.config import HarnessConfig
from harnass.models import SessionInfo
from harnass.server.live_turns import LiveTurns
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import Phase2ToolBundle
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
