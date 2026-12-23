"""Routes for extra tools from MCP servers: add and remove servers, switch them on, choose tools."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from harnass.tools.mcp_client import McpError
from harnass.tools.mcp_servers import McpServerInfo, McpServers


class AddServersRequest(BaseModel):
    """Servers as guides show them: {"mcpServers": {"name": {"command", "args", "env"} or {"url", "headers"}}}."""

    text: str = Field(max_length=200_000)


class ChangeServerRequest(BaseModel):
    """A command line or an address, and the values it gets. An empty value keeps the saved one."""

    command: str = Field(default="", max_length=20_000)
    url: str = Field(default="", max_length=8_000)
    env: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)


class SwitchServerRequest(BaseModel):
    """Whether the server may run."""

    enabled: bool


class TickToolsRequest(BaseModel):
    """The tools that new sessions get."""

    tools: list[str] = Field(max_length=1_000)


@contextmanager
def _in_plain_words() -> Iterator[None]:
    try:
        yield
    except McpError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def build_mcp_router(servers: McpServers) -> APIRouter:
    """Create the routes for MCP servers. Each one returns all servers as they are afterwards."""
    router = APIRouter()

    @router.get("/mcp/servers", response_model=list[McpServerInfo])
    async def list_servers() -> list[McpServerInfo]:
        """List the servers with their tools. Keys are never part of it."""
        return servers.infos()

    @router.post("/mcp/servers", response_model=list[McpServerInfo])
    async def add_servers(body: AddServersRequest) -> list[McpServerInfo]:
        """Add servers. They stay switched off, so nothing runs and nothing is sent yet."""
        with _in_plain_words():
            servers.add(body.text)
        return servers.infos()

    @router.put("/mcp/servers/{name}", response_model=list[McpServerInfo])
    async def change_server(name: str, body: ChangeServerRequest) -> list[McpServerInfo]:
        """Change a server. It starts again if it is switched on."""
        with _in_plain_words():
            await servers.change(name, **body.model_dump())
        return servers.infos()

    @router.delete("/mcp/servers/{name}", response_model=list[McpServerInfo])
    async def remove_server(name: str) -> list[McpServerInfo]:
        """Forget a server with its keys and permissions, and end it."""
        with _in_plain_words():
            await servers.remove(name)
        return servers.infos()

    @router.put("/mcp/servers/{name}/enabled", response_model=list[McpServerInfo])
    async def switch_server(name: str, body: SwitchServerRequest) -> list[McpServerInfo]:
        """Switch a server on or off. It starts in the background."""
        with _in_plain_words():
            servers.switch(name, body.enabled)
        return servers.infos()

    @router.post("/mcp/servers/{name}/restart", response_model=list[McpServerInfo])
    async def restart_server(name: str) -> list[McpServerInfo]:
        """Start a server again in the background and read its tools."""
        with _in_plain_words():
            servers.restart(name)
        return servers.infos()

    @router.put("/mcp/servers/{name}/tools", response_model=list[McpServerInfo])
    async def tick_tools(name: str, body: TickToolsRequest) -> list[McpServerInfo]:
        """Choose the tools that the model may use in new sessions."""
        with _in_plain_words():
            servers.tick(name, body.tools)
        return servers.infos()

    return router
