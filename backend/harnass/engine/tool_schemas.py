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

_EDIT_TOOL = _tool(
    "edit", "Replace the exact text old with new. If old is empty, new becomes the whole file",
    "path", "old", "new",  # a small model forgets what it may leave out, and old most of all
    path="string", old="string", new="string",
)  # fmt: skip


def _with_more_edits(edit: dict[str, Any]) -> dict[str, Any]:
    """Let a bigger model make several changes to one file in one call. A small one mixes the two ways up."""
    function = edit["function"]
    change = {
        "type": "object",
        "properties": {"old": {"type": "string"}, "new": {"type": "string"}},
        "required": ["old", "new"],
    }
    more = {"type": "array", "items": change, "description": "Further changes in the same file"}
    parameters = function["parameters"]
    properties = {**parameters["properties"], "edits": more}
    return {**edit, "function": {**function, "parameters": {**parameters, "properties": properties}}}


_EDIT_MANY_TOOL = _with_more_edits(_EDIT_TOOL)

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

_SERVER_TOOLS = (_SERVER_START_TOOL, _SERVER_LOGS_TOOL, _SERVER_STOP_TOOL, _INSPECT_PAGE_TOOL)


BROWSER_ACTIONS = (
    "open", "tabs", "new_tab", "switch", "back", "forward", "reload", "dom", "styles", "screenshot",
    "console", "network", "click", "type", "press", "drag", "scroll", "select", "dialog", "mouse",
    "wait", "resize", "assert", "measure", "close",
)  # fmt: skip
_BROWSER_TOOL = _tool(
    "browser",
    "Use a hidden browser on project files or allowed localhost dev servers. Target: [n] from dom, CSS or text",
    "action",
    action="string", url="string", target="string", text="string", key="string", x="number", y="number",
    to="string", value="string", width="integer", height="integer", ms="integer", code="string", full="boolean",
)  # fmt: skip
_BROWSER_TOOL["function"]["parameters"]["properties"]["action"]["enum"] = list(BROWSER_ACTIONS)
# With every parameter that a tool can have
_ALL_TOOLS = (
    *_CODE_TOOLS, _EDIT_MANY_TOOL, _MAP_TOOL, _EXPLORE_TOOL, _WEB_TOOL, _ANALYZE_TOOL, *_SERVER_TOOLS, _BROWSER_TOOL
)  # fmt: skip

# The app's earlier names. Saved sessions are full of them, and models repeat what they see
_EARLIER_NAMES = {
    "fs_read": "read",
    "fs_edit": "edit",
    "fs_search": "search",
    "exec_cmd": "run",
    "graph_query": "map",
    # Many models know a tool with this name from other programs. A call without `old` writes the whole file
    "write": "edit",
    "write_file": "edit",
    "create_file": "edit",
}


# These hold text, also when it looks like a number or like JSON
TEXT_ARGUMENTS = frozenset(
    key
    for tool in _ALL_TOOLS
    for key, value in tool["function"]["parameters"]["properties"].items()
    if value["type"] == "string"
) | {"content", "old_string", "new_string"}


#: The parameters of each tool in the order in which they are described
PARAMETERS = {
    tool["function"]["name"]: tuple(tool["function"]["parameters"]["properties"])
    for tool in _ALL_TOOLS
}


#: Other names under which the tools take an argument. Models mix them up, and that is no mistake
ARGUMENT_ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "read": {"path": ("file_path",), "start": ("start_line", "offset"), "end": ("end_line",)},
    "edit": {"path": ("file_path",), "old": ("old_string", "old_str"), "new": ("content", "new_string", "new_str")},
    "search": {"pattern": ("query",)},
    "map": {"query": ("target",)},
    "web": {"start": ("start_line",)},
}
#: Arguments the tools take without telling the model about them, with their kinds
QUIET_ARGUMENTS: dict[str, dict[str, str]] = {
    "read": {"limit": "integer", "line_count": "integer"},
    "edit": {"all": "boolean", "replace_all": "boolean", "edits": "array"},
    "search": {"mode": "string"},
    "map": {"mode": "string", "depth": "integer", "from": "string", "to": "string"},
    "run": {"timeout": "integer", "timeout_s": "integer", "cwd": "string"},
}
#: What a tool really cannot do without. `edit` without old writes the whole file, so only the path is needed
NEEDED_ARGUMENTS: dict[str, tuple[str, ...]] = {"edit": ("path",)}


def constrained(tools: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the tools so that an engine which makes a grammar of them allows no argument they do not name.

    Only the app's own tools are locked like that. A tool of another program may take names of its own choice.
    """
    return [
        {**tool, "function": {**fn, "parameters": {**fn["parameters"], "additionalProperties": False}}}
        if isinstance(fn := tool.get("function"), dict) and fn.get("name") in PARAMETERS and isinstance(fn.get("parameters"), dict)
        else tool
        for tool in tools
    ]


def tool_name(name: str) -> str:
    """Return today's name of a tool."""
    return _EARLIER_NAMES.get(name, name)


def _with_earlier_names(*names: str) -> frozenset[str]:
    return frozenset({*names, *(old for old, new in _EARLIER_NAMES.items() if new in names)})


READ_ONLY_TOOLS = _with_earlier_names("read", "search", "map", "explore", "web", "analyze", "server_logs", "inspect_page")
MUTATING_TOOLS = _with_earlier_names("edit", "run", "server_start", "server_stop")
COMMAND_TOOLS = _with_earlier_names("run")
# They change only the hidden browser, not a file. They run one after the other, and Stop leaves them
BROWSER_TOOLS = frozenset({"browser"})
EDIT_TOOLS = MUTATING_TOOLS - COMMAND_TOOLS


def build_tool_schemas(
    web_enabled: bool = False,
    chat_only: bool = False,
    has_map: bool = False,
    extra: Sequence[dict[str, Any]] = (),
    shell_enabled: bool = False,
    data_enabled: bool = False,
    servers_enabled: bool = False,
    explore_enabled: bool = False,
    many_edits: bool = False,
    browser_enabled: bool = False,
) -> list[dict[str, Any]]:
    """Return the tools a model is told about. Toggleable tools come last."""
    tools = (
        []
        if chat_only
        else [
            *(_EDIT_MANY_TOOL if many_edits and tool is _EDIT_TOOL else tool for tool in _CODE_TOOLS),
            *([_MAP_TOOL] if has_map else []),
            *([_EXPLORE_TOOL] if explore_enabled else []),
        ]
    )
    chat_run = [_RUN_TOOL] if chat_only and shell_enabled else []
    data_tools = [_ANALYZE_TOOL] if data_enabled else []
    server_tools = _SERVER_TOOLS if servers_enabled and not chat_only else ()
    browser = [_BROWSER_TOOL] if browser_enabled and not chat_only else []
    return [*tools, *extra, *chat_run, *data_tools, *server_tools, *browser, *([_WEB_TOOL] if web_enabled else [])]
