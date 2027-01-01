"""Routes for managed background dev servers and localhost-only page inspection."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig
from harnass.runtime.dev_servers import DevServerInfo, DevServerManager, InspectResult
from harnass.server.sessions import find_session
from harnass.storage import SessionStore, WorkspaceLayout


class StartServerRequest(BaseModel):
    command: str = Field(min_length=1, max_length=400)
    cwd: str | None = None
    wait_s: float = Field(default=5.0, ge=0.2, le=15.0)


class ServerStartResponse(BaseModel):
    server: DevServerInfo
    logs: str = ""


class ServerLogsResponse(BaseModel):
    server: DevServerInfo
    logs: str = ""


class InspectPageRequest(BaseModel):
    url: str = Field(min_length=7, max_length=500)
    screenshot: bool = False
    confirm_port: bool = False  # the user allows the port for the project of this chat


class AllowPortRequest(BaseModel):
    port: int = Field(ge=1, le=65535)


class AllowedPorts(BaseModel):
    """Ports that the user allowed by hand for all chats of one project, until the app closes."""

    ports: list[int]


def build_servers_router(
    cfg: HarnessConfig, store: SessionStore, servers: DevServerManager
) -> APIRouter:
    router = APIRouter()

    @router.get("/servers", response_model=list[DevServerInfo])
    async def list_servers(session_id: str | None = Query(default=None)) -> list[DevServerInfo]:
        return servers.list_servers(session_id=session_id)

    @router.post("/sessions/{session_id}/servers", response_model=ServerStartResponse)
    async def start_server(session_id: str, body: StartServerRequest) -> ServerStartResponse:
        session = await find_session(store, session_id)
        try:
            info, logs = await servers.start(
                session, body.command, cwd=body.cwd, wait_s=body.wait_s, typed_by_user=True
            )
            return ServerStartResponse(server=info, logs=logs)
        except (ValueError, RuntimeError, PermissionError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/servers/{server_id}/logs", response_model=ServerLogsResponse)
    async def server_logs(server_id: str, lines: int = Query(default=120, ge=1, le=500)) -> ServerLogsResponse:
        try:
            info, log_text = servers.get_logs(server_id, lines=lines)
            return ServerLogsResponse(server=info, logs=log_text)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/servers/{server_id}/stop", response_model=DevServerInfo)
    async def stop_server(server_id: str) -> DevServerInfo:
        try:
            return await servers.stop(server_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/servers/{server_id}/restart", response_model=ServerStartResponse)
    async def restart_server(server_id: str) -> ServerStartResponse:
        target = next((s for s in servers.list_servers() if s.id == server_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail="Server not found")
        session = await find_session(store, target.session_id)
        try:
            info, logs = await servers.restart(session, server_id)
            return ServerStartResponse(server=info, logs=logs)
        except (KeyError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/sessions/{session_id}/servers/inspect", response_model=InspectResult)
    async def inspect_page(session_id: str, body: InspectPageRequest) -> InspectResult:
        session = await find_session(store, session_id)
        if body.confirm_port:
            parsed = urlparse(body.url)
            if (parsed.hostname or "").lower() in ("127.0.0.1", "localhost", "::1") and parsed.port:
                servers.allow_port(session, parsed.port)
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        save_dir = ws_layout.session_paths(session_id).attachments_dir
        return await servers.inspect_page(session, body.url, screenshot=body.screenshot, save_dir=save_dir)

    # Only the Servers tab calls these. No tool of a model allows a port
    @router.get("/sessions/{session_id}/servers/allowed", response_model=AllowedPorts)
    async def allowed_ports(session_id: str) -> AllowedPorts:
        return AllowedPorts(ports=servers.allowed_ports(await find_session(store, session_id)))

    @router.post("/sessions/{session_id}/servers/allowed", response_model=AllowedPorts)
    async def allow_port(session_id: str, body: AllowPortRequest) -> AllowedPorts:
        session = await find_session(store, session_id)
        servers.allow_port(session, body.port)
        return AllowedPorts(ports=servers.allowed_ports(session))

    @router.delete("/sessions/{session_id}/servers/allowed/{port}", response_model=AllowedPorts)
    async def take_back_port(session_id: str, port: int) -> AllowedPorts:
        session = await find_session(store, session_id)
        servers.take_back_port(session, port)
        return AllowedPorts(ports=servers.allowed_ports(session))

    return router
