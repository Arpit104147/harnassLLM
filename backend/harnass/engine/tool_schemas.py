"""The tools of Code mode: what a model is told about them, and the names it may use.

A model reads the descriptions again in every new session, so they only say what it would
otherwise get wrong. What it needs after a mistake is in the error message instead.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def _tool(name: str, description: str, *required: str, **parameters: str) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {key: {"type": kind} for key, kind in parameters.items()},
    }
    if required:
        schema["required"] = list(required)
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": schema},
    }


_RUN_TOOL = _tool("run", "Run a shell command", "command", command="string")

_EDIT_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "edit",
        "description": "Replace old with new (empty old writes file), or pass edits:[{old,new}] for multiple changes in one file",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old": {"type": "string"},
                "new": {"type": "string"},
                "edits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "old": {"type": "string"},
                            "new": {"type": "string"},
                            "all": {"type": "boolean"},
                        },
                        "required": ["old", "new"],
                    },
                },
            },
            "required": ["path"],
        },
    },
}

_CODE_TOOLS = (
    _tool(
        "read", "Read a file, or only lines start to end", "path",
        path="string", start="integer", end="integer",
    ),
    _EDIT_TOOL,
    _tool(
        "search", "Find a regex in files, or files by name like *.py", "pattern",
        pattern="string", path="string",
    ),
    _RUN_TOOL,
)  # fmt: skip
_MAP_TOOL = _tool("map", "Who uses a name and what it uses, or a -> b. Empty: overview", query="string")
_EXPLORE_TOOL = _tool(
    "explore",
    "Read-only lookup in a separate context; returns paths, lines, and symbols",
    "question",
    question="string",
    path="string",
)
_WEB_TOOL = _tool("web", "Search the web, or open a URL", "target", target="string", start="integer")
_ANALYZE_TOOL = _tool(
    "analyze",
    "Run Python on attached CSV/TSV/XLSX/JSON files in DATA_DIR; save SVG/PNG charts in OUT_DIR using harnass_plot",
    "code",
    code="string",
    title="string",
)
_SERVER_START_TOOL = _tool(
    "server_start", "Start a background dev server (max 3)", "command", command="string", cwd="string"
)
_SERVER_LOGS_TOOL = _tool("server_logs", "Read recent logs from a dev server", "server_id", server_id="string", lines="integer")
_SERVER_STOP_TOOL = _tool("server_stop", "Stop a running background dev server", "server_id", server_id="string")
_INSPECT_PAGE_TOOL = _tool(
    "inspect_page",
    "Inspect an active localhost dev server page (DOM, console errors, optional screenshot)",
    "url",
    url="string",
    screenshot="boolean",
)

# The app's earlier names. Saved sessions are full of them, and models repeat what they see
_EARLIER_NAMES = {
    "fs_read": "read",
    "fs_edit": "edit",
    "fs_search": "search",
    "exec_cmd": "run",
    "graph_query": "map",
}


# These hold text, also when it looks like a number or like JSON
TEXT_ARGUMENTS = frozenset(
    key
    for tool in (*_CODE_TOOLS, _MAP_TOOL, _EXPLORE_TOOL, _WEB_TOOL, _ANALYZE_TOOL, _SERVER_START_TOOL, _SERVER_LOGS_TOOL, _SERVER_STOP_TOOL, _INSPECT_PAGE_TOOL)
    for key, value in tool["function"]["parameters"]["properties"].items()
    if value["type"] == "string"
) | {"content", "old_string", "new_string"}


#: The parameters of each tool in the order in which they are described
PARAMETERS = {
    tool["function"]["name"]: tuple(tool["function"]["parameters"]["properties"])
    for tool in (*_CODE_TOOLS, _MAP_TOOL, _EXPLORE_TOOL, _WEB_TOOL, _ANALYZE_TOOL, _SERVER_START_TOOL, _SERVER_LOGS_TOOL, _SERVER_STOP_TOOL, _INSPECT_PAGE_TOOL)
}


def tool_name(name: str) -> str:
    """Return today's name of a tool."""
    return _EARLIER_NAMES.get(name, name)


def _with_earlier_names(*names: str) -> frozenset[str]:
    return frozenset({*names, *(old for old, new in _EARLIER_NAMES.items() if new in names)})


READ_ONLY_TOOLS = _with_earlier_names("read", "search", "map", "explore", "web", "analyze", "server_logs", "inspect_page")
MUTATING_TOOLS = _with_earlier_names("edit", "run", "server_start", "server_stop")
COMMAND_TOOLS = _with_earlier_names("run")


def build_tool_schemas(
    web_enabled: bool = False,
    chat_only: bool = False,
    has_map: bool = False,
    extra: Sequence[dict[str, Any]] = (),
    shell_enabled: bool = False,
    data_enabled: bool = False,
    servers_enabled: bool = False,
    explore_enabled: bool = False,
) -> list[dict[str, Any]]:
    """Return the tools a model is told about. Toggleable tools come last."""
    tools = (
        []
        if chat_only
        else [
            *_CODE_TOOLS,
            *([_MAP_TOOL] if has_map else []),
            *([_EXPLORE_TOOL] if explore_enabled else []),
        ]
    )
    chat_run = [_RUN_TOOL] if chat_only and shell_enabled else []
    data_tools = [_ANALYZE_TOOL] if data_enabled else []
    server_tools = (
        [_SERVER_START_TOOL, _SERVER_LOGS_TOOL, _SERVER_STOP_TOOL, _INSPECT_PAGE_TOOL]
        if servers_enabled and not chat_only
        else []
    )
    return [*tools, *extra, *chat_run, *data_tools, *server_tools, *([_WEB_TOOL] if web_enabled else [])]
