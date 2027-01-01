"""Routes for the browser: what the model did with it, and the one that the app gets for itself."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from harnass.config import HarnessConfig
from harnass.runtime.browser_builds import BuildError
from harnass.runtime.browser_runtime import AppBrowser, BrowserRuntime
from harnass.server.sessions import find_session
from harnass.storage import SessionStore
from harnass.tools.browser import BrowserState, BrowserTools


def build_browser_router(cfg: HarnessConfig, store: SessionStore, browsers: BrowserTools, runtime: BrowserRuntime) -> APIRouter:
    router = APIRouter()

    def _state(session_id: str) -> BrowserState:
        return browsers.state(session_id, available=runtime.available(), enabled=cfg.browser_tool)

    @router.get("/sessions/{session_id}/browser", response_model=BrowserState)
    async def browser_state(session_id: str) -> BrowserState:
        await find_session(store, session_id)
        return _state(session_id)

    @router.post("/sessions/{session_id}/browser/close", response_model=BrowserState)
    async def close_browser(session_id: str) -> BrowserState:
        await find_session(store, session_id)
        await browsers.close(session_id, "Closed by you.")
        return _state(session_id)

    # ------------------------------------------------------------ the app's own browser

    @router.get("/browser", response_model=AppBrowser)
    async def app_browser() -> AppBrowser:
        """Which browser the app uses, and how a download goes. Cheap enough to ask every second."""
        return runtime.state()

    @router.post("/browser/download", response_model=AppBrowser)
    async def get_browser() -> AppBrowser:
        """Get the app's own browser, or try the one again that is here. Progress is in the state."""
        try:
            runtime.start_download()
        except BuildError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return runtime.state()

    @router.delete("/browser/download", response_model=AppBrowser)
    async def stop_download() -> AppBrowser:
        """Stop a download. Nothing of it stays."""
        await runtime.stop_download()
        return runtime.state()

    async def _change(*, remove: bool) -> AppBrowser:
        try:
            await runtime.change_build(remove=remove)
        except BuildError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return runtime.state()

    @router.post("/browser/back", response_model=AppBrowser)
    async def go_back() -> AppBrowser:
        """Use the version before the current one. The current one is deleted."""
        return await _change(remove=False)

    @router.delete("/browser", response_model=AppBrowser)
    async def remove_browser() -> AppBrowser:
        """Delete the app's own browser. What is installed on this computer is never touched."""
        return await _change(remove=True)

    return router
