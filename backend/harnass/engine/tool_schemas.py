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

_CODE_TOOLS = (
    _tool(
        "read", "Read a file, or only lines start to end", "path",
        path="string", start="integer", end="integer",
    ),
    _tool(
        "edit", "Replace the exact text old with new. If old is empty, new becomes the whole file",
        "path", "old", "new",  # a small model forgets what it may leave out, and old most of all
        path="string", old="string", new="string",
    ),
    _tool(
        "search", "Find a regex in files, or files by name like *.py", "pattern",
        pattern="string", path="string",
    ),
    _RUN_TOOL,
)  # fmt: skip
_MAP_TOOL = _tool("map", "Who uses a name and what it uses, or a -> b. Empty: overview", query="string")
_WEB_TOOL = _tool("web", "Search the web, or open a URL", "target", target="string", start="integer")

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
    for tool in (*_CODE_TOOLS, _MAP_TOOL, _WEB_TOOL)
    for key, value in tool["function"]["parameters"]["properties"].items()
    if value["type"] == "string"
) | {"content", "old_string", "new_string"}


#: The parameters of each tool in the order in which they are described
PARAMETERS = {
    tool["function"]["name"]: tuple(tool["function"]["parameters"]["properties"])
    for tool in (*_CODE_TOOLS, _MAP_TOOL, _WEB_TOOL)
}


def tool_name(name: str) -> str:
    """Return today's name of a tool."""
    return _EARLIER_NAMES.get(name, name)


def _with_earlier_names(*names: str) -> frozenset[str]:
    return frozenset({*names, *(old for old, new in _EARLIER_NAMES.items() if new in names)})


READ_ONLY_TOOLS = _with_earlier_names("read", "search", "map", "web")
MUTATING_TOOLS = _with_earlier_names("edit", "run")
COMMAND_TOOLS = _with_earlier_names("run")


def build_tool_schemas(
    web_enabled: bool = False,
    chat_only: bool = False,
    has_map: bool = False,
    extra: Sequence[dict[str, Any]] = (),
    shell_enabled: bool = False,
) -> list[dict[str, Any]]:
    """Return the tools a model is told about. Toggleable tools come last."""
    tools = [] if chat_only else [*_CODE_TOOLS, *([_MAP_TOOL] if has_map else [])]
    chat_run = [_RUN_TOOL] if chat_only and shell_enabled else []
    return [*tools, *extra, *chat_run, *([_WEB_TOOL] if web_enabled else [])]
