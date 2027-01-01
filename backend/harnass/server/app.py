"""Puts the server together: what it needs, who may talk to it, and all its routes."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from harnass import __version__
from harnass.config import HarnessConfig, ProviderType
from harnass.engine.agent_policy import WindowKeys
from harnass.engine.agents import AgentRuns
from harnass.engine.mutation import clear_old
from harnass.engine.research_runner import Web
from harnass.providers import BaseProviderAdapter
from harnass.runtime.app_installer import AppInstaller, own_appimage, own_helper
from harnass.runtime.app_updates import AppUpdates
from harnass.runtime.first_setup import FirstSetup
from harnass.runtime.manager import EngineManager
from harnass.runtime.problem_report import LastErrors
from harnass.server.adapters import Adapters
from harnass.server.guards import add_guards
from harnass.server.live_turns import LiveTurns
from harnass.server.routes_agents import LoopAgentRunner, build_agents_router
from harnass.server.routes_analytics import build_analytics_router
from harnass.server.routes_app_updates import build_app_updates_router
from harnass.server.routes_browser import build_browser_router
from harnass.server.routes_chats import build_chat_router
from harnass.server.routes_cloud import build_cloud_router
from harnass.server.routes_effort import build_effort_router
from harnass.server.routes_engine import build_engine_router
from harnass.server.routes_files import build_files_router
from harnass.server.routes_git import build_git_router
from harnass.server.routes_job import build_job_router
from harnass.server.routes_requirements import build_requirements_router
from harnass.server.routes_mcp import build_mcp_router
from harnass.server.routes_memory import build_memory_router
from harnass.server.routes_messages import Beginnings, build_messages_router
from harnass.server.routes_models import build_models_router
from harnass.server.routes_models_search import build_models_search_router
from harnass.server.routes_read_chats import build_read_chats_router
from harnass.server.routes_report import build_report_router
from harnass.server.routes_research import build_research_router
from harnass.server.routes_running import build_running_router
from harnass.server.routes_servers import build_servers_router
from harnass.server.routes_session_history import build_session_history_router
from harnass.server.routes_session_tools import build_session_tools_router
from harnass.server.routes_sessions import build_sessions_router
from harnass.server.routes_settings import build_settings_router
from harnass.server.routes_setup import build_setup_router
from harnass.server.routes_skills import build_skill_router
from harnass.server.routes_small_mistakes import build_small_mistakes_router
from harnass.server.routes_spaces import build_spaces_router
from harnass.server.routes_voice import build_voice_router
from harnass.server.routes_workspaces import all_known_workspaces, build_workspaces_router
from harnass.storage import ProjectGone, SessionStore, WorkspaceLayout
from harnass.tools import build_phase2_bundle, lsp
from harnass.voice.host import Voice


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
    token = auth_token if auth_token is not None else cfg.auth_token or os.environ.get("HARNASS_AUTH_TOKEN") or None
    layout = WorkspaceLayout(cfg.resolve_workspace(), cfg.global_config_dir)
    store = SessionStore(layout.sessions_db_path, config=cfg)
    turns = LiveTurns(sse_keepalive_s)
    bundle = build_phase2_bundle(cfg, layout, store=store, approval_callback=turns.ask_user)
    engine_manager = EngineManager(cfg)
    voice = Voice(cfg, engine_manager.hub, engine_manager.official.hardware)
    first_setup = FirstSetup(engine_manager)
    app_updates = AppUpdates(cfg)
    app_installer = AppInstaller(cfg, app_updates, appimage=own_appimage(), helper=own_helper())
    last_errors = LastErrors()
    adapters = Adapters(cfg, engine_manager, store, adapter_overrides)
    beginnings = Beginnings(cfg, store, bundle, turns, engine_manager, adapters.get)
    agent_runs = AgentRuns()  # 0.9.4 phase 11: Multi-Agent Mode, cloud models only
    window_keys = WindowKeys(has_password=bool(token))
    if not token:  # any program could have changed it
        cfg._agents_confirmed = ""

    async def look_at(request: Request) -> None:
        window_keys.look_at(request.method, request.url.path)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        last_errors.listen()
        with suppress(ProjectGone):  # the app starts without the project it was opened with
            layout.ensure_initialized()
        await store.initialize()
        await bundle.initialize()
        engine_manager.watch_for_updates()
        voice.watch()
        clearing = asyncio.create_task(asyncio.to_thread(clear_old))  # copies that a crash has left
        try:
            yield
        finally:
            await turns.stop_all("Server shutting down.")
            await clearing
            await lsp.shutdown_all()
            await agent_runs.close()
            await app_installer.close()
            await first_setup.close()
            await voice.close()
            await engine_manager.close()
            await bundle.close()
            await store.close()
            await adapters.close()
            last_errors.close()

    app = FastAPI(title="harnassLLM Daemon", version=__version__, lifespan=lifespan)
    add_guards(app, token, allowed_hosts)

    @app.exception_handler(ProjectGone)
    async def say_that_it_is_gone(_request: Request, problem: ProjectGone) -> JSONResponse:
        return JSONResponse({"detail": str(problem)}, status_code=410)
    app.state.config = cfg
    app.state.layout = layout
    app.state.store = store
    app.state.bundle = bundle
    app.state.agent_runs = agent_runs

    async def known_folders() -> list[str]:
        return await all_known_workspaces(cfg, store)

    # The first route that fits an address answers, so the order counts
    for router in (
        build_settings_router(cfg, engine_manager, adapters.forget, auth_required=bool(token)),
        build_workspaces_router(cfg, store, bundle, turns, engine_manager),
        build_models_router(cfg, store, engine_manager, adapters.get),
        build_sessions_router(cfg, store, bundle, turns, engine_manager),
        build_session_history_router(cfg, store, turns, adapters.get),
        build_running_router(turns, bundle),
        build_session_tools_router(store, bundle),
        build_messages_router(cfg, store, turns, beginnings),
        build_chat_router(cfg, store, turns.is_running),
        build_job_router(cfg, store, bundle, beginnings.start_job, turns.busy_with),
        build_agents_router(cfg, store, agent_runs, LoopAgentRunner(cfg, store, bundle, adapters.get, turns), turns, window_keys),
        build_effort_router(cfg, store, adapters.get),
        build_requirements_router(cfg, store),
        build_small_mistakes_router(cfg, store, bundle, turns),
        build_research_router(cfg, store, bundle, adapters.get, research_web, beginnings.start_research, turns.is_running),
        build_engine_router(engine_manager),
        build_cloud_router(cfg, store, adapters.forget),
        build_analytics_router(store),
        build_setup_router(first_setup),
        build_app_updates_router(app_updates, app_installer, lambda: bool(turns.running)),
        build_read_chats_router(engine_manager),
        build_report_router(cfg, engine_manager, last_errors, app_installer.kind),
        build_models_search_router(engine_manager),
        build_skill_router(cfg, store, layout, adapters.get),
        build_mcp_router(bundle.mcp),
        build_files_router(known_folders),
        build_memory_router(store),
        build_spaces_router(cfg, store),
        build_git_router(cfg, store),
        build_servers_router(cfg, store, bundle.dev_servers),
        build_browser_router(cfg, store, bundle.browsers, bundle.browser_runtime),
        build_voice_router(cfg, voice),
    ):
        app.include_router(router, dependencies=[Depends(look_at)])
    return app
