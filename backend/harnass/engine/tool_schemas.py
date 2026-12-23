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


_CODE_TOOLS = (
    _tool(
        "read", "Read a file, or only lines start to end", "path",
        path="string", start="integer", end="integer",
    ),
    _tool(
        "edit", "Replace the exact text old with new. Without old, new becomes the whole file", "path", "new",
        path="string", old="string", new="string",
    ),
    _tool(
        "search", "Find a regex in files, or files by name like *.py", "pattern",
        pattern="string", path="string",
    ),
    _tool("run", "Run a shell command", "command", command="string"),
)  # fmt: skip
_MAP_TOOL = _tool("map", "Who uses a name and what it uses, or a -> b. Empty: overview", query="string")
_RECALL_TOOL = _tool("recall", "Read earlier messages of this chat that fit a few words", "query", query="string")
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
    for tool in (*_CODE_TOOLS, _MAP_TOOL, _RECALL_TOOL, _WEB_TOOL)
    for key, value in tool["function"]["parameters"]["properties"].items()
    if value["type"] == "string"
) | {"content", "old_string", "new_string"}


def tool_name(name: str) -> str:
    """Return today's name of a tool."""
    return _EARLIER_NAMES.get(name, name)


def _with_earlier_names(*names: str) -> frozenset[str]:
    return frozenset({*names, *(old for old, new in _EARLIER_NAMES.items() if new in names)})


READ_ONLY_TOOLS = _with_earlier_names("read", "search", "map", "recall", "web")
CHAT_TOOLS = _with_earlier_names("recall", "web")
MUTATING_TOOLS = _with_earlier_names("edit", "run")
COMMAND_TOOLS = _with_earlier_names("run")


def build_tool_schemas(
    web_enabled: bool = False,
    chat_only: bool = False,
    has_map: bool = False,
    extra: Sequence[dict[str, Any]] = (),
    *,
    can_recall: bool = False,
) -> list[dict[str, Any]]:
    """Return the tools a model is told about. The web comes last, because it can be switched at any time.

    A chat gets `recall` once it has messages that were put away. In Code mode, `search` and
    `read` find those too.
    """
    if chat_only:
        tools = [_RECALL_TOOL] if can_recall else []
    else:
        tools = [*_CODE_TOOLS, *([_MAP_TOOL] if has_map else [])]
    return [*tools, *extra, *([_WEB_TOOL] if web_enabled else [])]
