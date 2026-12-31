"""Routes for the hidden browser that the model drives: what it did, and closing it."""

from __future__ import annotations

from fastapi import APIRouter

from harnass.config import HarnessConfig
from harnass.runtime.devtools import find_browser
from harnass.server.sessions import find_session
from harnass.storage import SessionStore
from harnass.tools.browser import BrowserState, BrowserTools


def build_browser_router(cfg: HarnessConfig, store: SessionStore, browsers: BrowserTools) -> APIRouter:
    router = APIRouter()

    def _state(session_id: str) -> BrowserState:
        return browsers.state(session_id, available=find_browser() is not None, enabled=cfg.browser_tool)

    @router.get("/sessions/{session_id}/browser", response_model=BrowserState)
    async def browser_state(session_id: str) -> BrowserState:
        await find_session(store, session_id)
        return _state(session_id)

    @router.post("/sessions/{session_id}/browser/close", response_model=BrowserState)
    async def close_browser(session_id: str) -> BrowserState:
        await find_session(store, session_id)
        await browsers.close(session_id, "Closed by you.")
        return _state(session_id)

    return router
