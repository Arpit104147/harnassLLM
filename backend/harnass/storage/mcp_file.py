"""The MCP servers the user added, with their keys, in a file that only the user can read."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from harnass.config import read_json_object, write_private


_FILE_NAME = "mcp.json"


class McpTool(BaseModel):
    """A tool of a server, already shortened for the model."""

    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)
    # Arguments the server wants as HTTP headers too: the header's name, and where the value is
    mirrored: dict[str, list[str]] = Field(default_factory=dict)


class SavedServer(BaseModel):
    """A program to start, or an address. The first five fields are the format that all guides show."""

    command: str = ""
    args: list[str] = Field(default_factory=list, repr=False)
    env: dict[str, str] = Field(default_factory=dict, repr=False)
    url: str = Field(default="", repr=False)
    headers: dict[str, str] = Field(default_factory=dict, repr=False)

    enabled: bool = False
    ticked: list[str] = Field(default_factory=list)  # names of the tools the model may use
    tools: list[McpTool] = Field(default_factory=list)  # as the server listed them last time
    protocol: str = ""  # the version it spoke last time


def _read(folder: Path) -> tuple[dict[str, SavedServer], dict[str, Any]]:
    """The servers by name, and the entries that nobody can use, for example with a mistake made by hand."""
    saved = read_json_object(folder / _FILE_NAME).get("mcpServers")
    servers: dict[str, SavedServer] = {}
    broken: dict[str, Any] = {}
    for name, entry in saved.items() if isinstance(saved, dict) else ():
        try:
            servers[name] = SavedServer.model_validate(entry)
        except ValidationError:
            broken[name] = entry
    return servers, broken


def read_servers(folder: Path) -> dict[str, SavedServer]:
    """Read the servers by name. A missing or damaged file counts as empty."""
    return _read(folder)[0]


def write_servers(folder: Path, servers: dict[str, SavedServer]) -> None:
    """Save all servers. Entries that cannot be used stay in the file, because they may hold a key."""
    entries = _read(folder)[1] | {name: server.model_dump(exclude_defaults=True) for name, server in servers.items()}
    write_private(folder / _FILE_NAME, json.dumps({"mcpServers": entries}, indent=2) + "\n")
