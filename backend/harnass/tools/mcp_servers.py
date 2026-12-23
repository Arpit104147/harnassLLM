"""The MCP servers the user added: starting and ending them, and running their tools."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
from collections import deque
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from harnass.config import TerminalMode
from harnass.engine.extra_tools import ExtraTool, as_extra_tools, as_prompt_text, shorten_tool
from harnass.engine.parser import repair_json_args
from harnass.engine.prompt import estimate_tokens
from harnass.models import SessionInfo, ToolCall, ToolExecutionResult
from harnass.permissions.broker import PermissionManager
from harnass.scrubber import SecretScrubber
from harnass.storage.layout import WorkspaceLayout
from harnass.storage.mcp_file import McpTool, SavedServer, read_servers, write_servers
from harnass.tools.mcp_client import (
    AddressLink,
    McpConnection,
    McpError,
    McpForgotten,
    McpRefusal,
    ProgramLink,
    mirrored_arguments,
)
from harnass.tools.pty_runner import build_command_env, clean_terminal_output


_OPEN_S = 180.0  # greeting and list of tools together
_KEPT_NOTES = 40
_MAX_TOOL_CHARS = 100_000  # as the server describes it
_MAX_KEPT_CHARS = 1_000_000  # of a result, also in the file
_MAX_RESULT_CHARS = 4_200  # like a page from the web
_MAX_CHAT_RESULT_CHARS = 8_000  # Chat mode cannot open the file with the rest
_HIDDEN = "•••"

_KEY_NAME = r"[\w-]*(?:key|token|secret|passw|auth|credential|cookie)[\w-]*"
_KEY_NAME_RE = re.compile(_KEY_NAME, re.IGNORECASE)
_KEY_IN_TEXT_RE = re.compile(rf"(?i)((?:^|[?&]|--?){_KEY_NAME}=)[^&\s]+|(://)[^/@\s]+@")
# What guides write where the user's own key belongs
_PLACEHOLDER_RE = re.compile(r"\s*|<.*>|\[[\w -]*\]|\$\{.*\}|your[-_ ].*|x{3,}|\.{3}|…", re.IGNORECASE)


# "waiting" is switched on, but nothing has needed it since the app started
ServerState = Literal["off", "waiting", "starting", "ready", "failed"]


class McpToolInfo(BaseModel):
    """A tool, what the model reads about it, and what that costs."""

    name: str
    description: str
    tokens: int
    ticked: bool


class McpKeyInfo(BaseModel):
    """A value that a server gets. The value itself stays in the file."""

    name: str
    missing: bool  # empty, or still the example from a guide


class McpServerInfo(BaseModel):
    """A server as the settings show it."""

    name: str
    command: str = ""
    url: str = ""
    keys: list[McpKeyInfo] = Field(default_factory=list)
    enabled: bool
    state: ServerState
    problem: str = ""
    notes: list[str] = Field(default_factory=list)  # the last things the program wrote
    tools: list[McpToolInfo] = Field(default_factory=list)


def _looks_like_key(name: str, value: str) -> bool:
    """Tell keys from other values, such as a folder, which results have to keep."""
    if len(value) < 6:
        return False
    is_random = len(value) >= 16 and re.fullmatch(r"[\w+=-]*\d[\w+=-]*", value) is not None
    return bool(_KEY_NAME_RE.search(name)) or is_random or re.search(r"://[^/@]*:[^/@]*@", value) is not None


def _read_values(raw: Any) -> dict[str, str]:
    """Read `env` or `headers`. Guides also write numbers and true or false there."""
    if not isinstance(raw, dict):
        return {}
    return {str(k): v if isinstance(v, str) else "" if v is None else json.dumps(v) for k, v in raw.items()}


def read_config(text: str) -> dict[str, SavedServer]:
    """Read servers from the text that guides show. Everything starts switched off."""
    text = re.sub(r"(?m)^\s*//.*$", "", text).strip()  # some guides have notes in between
    data: dict[str, Any] = {}
    for candidate in (text, "{" + text.strip(",") + "}"):  # some guides leave out the outer brackets
        data, _, _ = repair_json_args(candidate)
        if "_raw" not in data:
            break
    if not data or "_raw" in data:
        raise McpError('This text cannot be read. It should start with { "mcpServers": and end with a bracket.')
    entries = data.get("mcpServers") or data.get("servers") or data
    if not isinstance(entries, dict) or "command" in entries or "url" in entries:
        raise McpError('The server needs a name: { "mcpServers": { "a-name": { … } } }')
    servers: dict[str, SavedServer] = {}
    for raw_name, entry in entries.items():
        # The name becomes part of an address and of a permission
        name = re.sub(r"[^\w .-]+", "-", str(raw_name)).strip(" .-")[:40]
        if not name or not isinstance(entry, dict):
            raise McpError("Every server needs a name, and a command or an address.")
        args = entry.get("args")
        servers[name] = make_server(
            str(entry.get("command") or ""),
            [str(a) for a in args] if isinstance(args, list) else [],
            str(entry.get("url") or entry.get("serverUrl") or entry.get("httpUrl") or ""),
            env=_read_values(entry.get("env")),
            headers=_read_values(entry.get("headers")),
        )
    return servers


def make_server(
    command: str, args: list[str], url: str, *, env: dict[str, str], headers: dict[str, str]
) -> SavedServer:
    """Check the parts of a server and put them together."""
    command, url = command.strip(), url.strip()
    if command:
        if not args and " " in command and not os.path.exists(os.path.expanduser(command)):
            try:
                command, *args = shlex.split(command)  # a whole line, as people type it
            except ValueError:
                raise McpError("A quotation mark is missing in the command.") from None
        command, *args = [os.path.expanduser(w) if w.startswith("~/") else w for w in (command, *args)]
        return SavedServer(command=command, args=args, env=env)
    if not url:
        raise McpError("Every server needs a name, and a command or an address.")
    try:
        parts = urlsplit(url)
        is_address = parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        is_address = False
    if not is_address:
        raise McpError("The address has to start with https:// or http://.")
    return SavedServer(url=url, headers=headers)


def _shown_command(saved: SavedServer) -> str:
    """Return the command line without keys in it."""
    shown: list[str] = []
    for word in [saved.command, *saved.args] if saved.command else []:
        after_key = shown and re.fullmatch(rf"--?{_KEY_NAME}", shown[-1], re.IGNORECASE)
        shown.append(_HIDDEN if after_key else _hide_in_text(word))
    return " ".join(w if _HIDDEN in w else shlex.quote(w) for w in shown)


def _hide_in_text(text: str) -> str:
    return SecretScrubber.scrub(_KEY_IN_TEXT_RE.sub(lambda m: f"{m[1] or m[2]}{_HIDDEN}{'' if m[1] else '@'}", text))


def _keys_of(saved: SavedServer) -> list[str]:
    """Return everything that must not be seen, longest first."""
    keys: set[str] = set()
    for name, value in (saved.env | saved.headers).items():
        if _looks_like_key(name, value):
            keys |= {value, *(word for word in value.split() if len(word) >= 6)}  # also without "Bearer"
    before = ""
    for word in saved.args:
        if re.fullmatch(rf"--?{_KEY_NAME}", before, re.IGNORECASE):
            keys.add(word)
        before = word
    for text in [*saved.args, saved.url]:
        keys |= {m[0].removeprefix(m[1] or m[2]).rstrip("@") for m in _KEY_IN_TEXT_RE.finditer(text)}
    return sorted((k for k in keys if len(k) >= 6), key=len, reverse=True)


def _fit(value: Any, wanted: dict[str, Any]) -> Any:
    """Give an argument the kind the tool wants. Small models write "5" for 5 and the other way round."""
    kind = wanted.get("type")
    if kind == "string" and value is not None and not isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, str) and kind in ("number", "integer", "boolean", "object", "array"):
        try:
            read = json.loads(value)
        except ValueError:
            return value
        kinds = {"number": (int, float), "integer": int, "boolean": bool, "object": dict, "array": list}
        if isinstance(read, kinds[kind]) and (kind == "boolean" or not isinstance(read, bool)):
            return read
    return value


def _readable(value: Any) -> str:
    """Write an argument for the question to the user. Characters that hide become visible."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    return "".join(c if c.isprintable() or c in "\n\t" else f"\\u{ord(c):04x}" for c in text)


def _read_result(result: dict[str, Any]) -> str:
    """Return the text of a result. Pictures and other parts are only named."""

    def _named(what: str, part: dict[str, Any], data: object) -> str:
        kind = part.get("mimeType") or "unknown kind"
        size = len(data) * 3 // 4096 if isinstance(data, str) else 0
        return f"[{what}, {kind}, {max(1, size)} KB. Only text can be shown here]"

    texts: list[str] = []
    content = result.get("content")
    for part in content if isinstance(content, list) else []:
        if not isinstance(part, dict):
            continue
        inner = part.get("resource")
        match part.get("type"):
            case "text":
                texts.append(str(part.get("text") or ""))
            case "image":
                texts.append(_named("A picture", part, part.get("data")))
            case "audio":
                texts.append(_named("A sound", part, part.get("data")))
            case "resource_link":
                texts.append(f"[A link: {part.get('name') or ''} {part.get('uri') or ''}]")
            case "resource" if isinstance(inner, dict):
                name = f"File {inner.get('uri') or 'without a name'}"
                text = inner.get("text")
                texts.append(f"[{name}]\n{text}" if isinstance(text, str) else _named(name, inner, inner.get("blob")))
            case other:
                texts.append(f"[Something this app does not know: {str(other)[:40]}]")
    if not texts and result.get("structuredContent") is not None:
        texts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    return "\n".join(texts).strip()


class McpServer:
    """One server, and the connection to it while there is one."""

    def __init__(self, name: str, saved: SavedServer, folder: Path) -> None:
        self.name = name
        self.saved = saved
        self._folder = folder
        self._notes: deque[str] = deque(maxlen=_KEPT_NOTES)
        self._opening: asyncio.Task[McpConnection] | None = None
        self._ending: asyncio.Task[None] | None = None

    def save(self, **fields: Any) -> None:
        """Change some fields, in the file as it is now, because the command line can be open too."""
        self.saved = self.saved.model_copy(update=fields)
        servers = read_servers(self._folder)
        if self.name in servers:
            servers[self.name] = servers[self.name].model_copy(update=fields)
            write_servers(self._folder, servers)

    def hide(self, text: str) -> str:
        """Take this server's keys out of something that it said, and halves of characters, which break files."""
        text = text.encode("utf-8", "replace").decode()
        for key in _keys_of(self.saved):
            text = text.replace(key, _HIDDEN)
        return clean_terminal_output(text)

    @property
    def info(self) -> McpServerInfo:
        """Describe the server for the settings."""
        saved = self.saved
        state, problem = self._state()
        return McpServerInfo(
            name=self.name,
            command=_shown_command(saved),
            url=_hide_in_text(saved.url),
            keys=[
                McpKeyInfo(name=name, missing=_PLACEHOLDER_RE.fullmatch(value.removeprefix("Bearer ")) is not None)
                for name, value in (saved.env | saved.headers).items()
            ],
            enabled=saved.enabled,
            state=state,
            problem=self.hide(problem),
            notes=[self.hide(line) for line in self._notes],
            tools=[
                McpToolInfo(
                    name=tool.tool,
                    description=tool.description,
                    tokens=estimate_tokens(as_prompt_text(tool)),
                    ticked=tool.tool in saved.ticked,
                )
                for tool in as_extra_tools(self.name, saved.tools)
            ],
        )

    def _state(self) -> tuple[ServerState, str]:
        opening = self._opening
        if not self.saved.enabled:
            return "off", ""
        if opening is None:
            return "waiting", ""
        if not opening.done():
            return "starting", ""
        if (error := opening.exception()) is not None:
            return "failed", str(error)
        link = opening.result().link
        return ("ready", "") if link.alive else ("failed", link.problem)

    def begin(self) -> None:
        """Start the server, or start it again. Does not wait for it."""
        ended = self.end()
        self._opening = asyncio.create_task(self._open(ended))
        # An error stays in the task for whoever looks at it, and nobody has to
        self._opening.add_done_callback(lambda task: task.cancelled() or task.exception())

    def end(self) -> asyncio.Task[None]:
        """End the connection, and the program if there is one. Nobody has to wait for it."""
        self._ending = asyncio.create_task(_end(self._opening, self._ending))
        self._opening = None
        return self._ending

    async def _open(self, ended: asyncio.Task[None]) -> McpConnection:
        await asyncio.wait({ended})
        saved = self.saved
        link: ProgramLink | AddressLink
        if saved.command:
            environment = build_command_env(Path.home(), TerminalMode.ADVANCED) | saved.env
            link = ProgramLink([saved.command, *saved.args], environment, self._notes)
        else:
            self._notes.clear()
            link = AddressLink(saved.url, saved.headers, self._notes)
        connection = McpConnection(link, saved.protocol)
        try:
            async with asyncio.timeout(_OPEN_S):
                await connection.open()
                tools = await self._usable(await connection.list_tools())
        except BaseException as exc:
            await connection.close()
            if isinstance(exc, McpRefusal):
                raise McpError(f"It refused: {exc}") from None
            if isinstance(exc, TimeoutError):
                raise McpError("It took too long to start.") from None
            if isinstance(exc, Exception) and not isinstance(exc, McpError):
                raise McpError("It sent something that this app cannot read.") from exc
            raise
        self.save(protocol=connection.protocol, tools=tools)
        return connection

    async def _usable(self, listed: list[dict[str, Any]]) -> list[McpTool]:
        """Shorten the tools for the model, and leave out those that break the rules."""
        tools: dict[str, McpTool] = {}
        for raw in listed:
            await asyncio.sleep(0)  # a long list must not hold up the rest of the app
            try:
                if len(json.dumps(raw)) > _MAX_TOOL_CHARS:
                    raise ValueError("its description is far too long")
                tool = shorten_tool(raw)
                if tool is not None and self.saved.url:
                    tool.mirrored = mirrored_arguments(raw.get("inputSchema"))
            except (ValueError, TypeError, RecursionError) as exc:
                reason = exc if type(exc) is ValueError else "its description is broken"
                self._notes.append(f"The tool {str(raw.get('name'))[:80]} was left out: {reason}")
                continue
            if tool is not None:
                tools.setdefault(tool.name, tool)
        return list(tools.values())

    async def _connection(self) -> McpConnection:
        """Return the open connection. If there is none, it is made once for everybody who waits."""
        if self._state()[0] in ("waiting", "failed"):
            self.begin()
        opening = self._opening
        if opening is None:
            raise McpError("It is switched off.")
        await asyncio.wait({opening})  # whoever stops waiting does not stop the start for the others
        if opening.cancelled():
            raise McpError("It was switched off.")
        return opening.result()

    async def call(self, tool: McpTool, arguments: dict[str, Any]) -> dict[str, Any]:
        """Run a tool, starting the server first if it does not run."""
        try:
            return await (await self._connection()).call_tool(tool.name, arguments, tool.mirrored)
        except McpForgotten:
            return await (await self._connection()).call_tool(tool.name, arguments, tool.mirrored)


async def _end(opening: asyncio.Task[McpConnection] | None, earlier: asyncio.Task[None] | None) -> None:
    """Close a connection, also one that is still being made, after what is already ending."""
    if earlier is not None:
        await asyncio.wait({earlier})
    if opening is None:
        return
    opening.cancel()
    await asyncio.wait({opening})
    if not opening.cancelled() and opening.exception() is None:
        await opening.result().close()


class McpServers:
    """All servers the user added."""

    def __init__(self, folder: Path, permissions: PermissionManager) -> None:
        self._folder = folder.expanduser().resolve()
        self._permissions = permissions
        self._servers = {name: McpServer(name, saved, self._folder) for name, saved in read_servers(self._folder).items()}
        self._ending: list[asyncio.Task[None]] = []  # of servers that were removed

    def infos(self) -> list[McpServerInfo]:
        """Describe all servers for the settings."""
        return [server.info for server in self._servers.values()]

    def _get(self, name: str) -> McpServer:
        if name not in self._servers:
            raise McpError(f'There is no server called "{name}".')
        return self._servers[name]

    def add(self, text: str) -> None:
        """Add servers from pasted text. They stay switched off, so nothing runs yet."""
        found = read_config(text)
        if known := next((name for name in found if name in self._servers), None):
            raise McpError(f'There already is a server called "{known}". Remove it first, or use another name.')
        write_servers(self._folder, read_servers(self._folder) | found)
        self._servers |= {name: McpServer(name, saved, self._folder) for name, saved in found.items()}

    async def change(self, name: str, command: str, url: str, env: dict[str, str], headers: dict[str, str]) -> None:
        """Change what a server is. What the user left hidden stays as it was."""
        server = self._get(name)
        old = server.saved
        env = {key: value or old.env.get(key, "") for key, value in env.items()}
        headers = {key: value or old.headers.get(key, "") for key, value in headers.items()}
        is_same = (command, url) == (_shown_command(old), _hide_in_text(old.url))
        if is_same:
            new = old.model_copy(update={"env": env, "headers": headers})
        elif _HIDDEN in command + url:
            raise McpError(f"Type the hidden part again, where it says {_HIDDEN}.")
        else:
            new = make_server(command, [], url, env=env, headers=headers)
            await self._permissions.forget_tools(name)  # they were given to something else
        server.save(**{field: getattr(new, field) for field in ("command", "args", "url", "env", "headers")}, protocol="")
        if server.saved.enabled:
            server.begin()

    async def remove(self, name: str) -> None:
        """Forget a server, its keys and what its tools were allowed to do."""
        self._get(name)
        self._ending.append(self._servers.pop(name).end())
        write_servers(self._folder, {n: s for n, s in read_servers(self._folder).items() if n != name})
        await self._permissions.forget_tools(name)

    def switch(self, name: str, enabled: bool) -> None:
        """Switch a server on, which starts it, or off, which ends it."""
        server = self._get(name)
        server.save(enabled=enabled)
        if enabled:
            server.begin()
        else:
            server.end()

    def restart(self, name: str) -> None:
        """Start a server again, for example after a problem."""
        server = self._get(name)
        if not server.saved.enabled:
            raise McpError("Switch the server on first.")
        server.begin()

    def tick(self, name: str, tools: list[str]) -> None:
        """Choose the tools that new sessions get."""
        self._get(name).save(ticked=sorted(set(tools)))

    async def run(
        self, session: SessionInfo, tc: ToolCall, extra: ExtraTool, layout: WorkspaceLayout
    ) -> ToolExecutionResult:
        """Run a tool for the model, after asking the user."""

        def _refuse(error: str) -> ToolExecutionResult:
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name=tc.name, ok=False, output="", error=error, is_mutating=True
            )

        server = self._servers.get(extra.server)
        saved = server.saved if server else SavedServer()
        tool = next((t for t in saved.tools if t.name == extra.tool), None)
        if server is None or tool is None or not saved.enabled or tool.name not in saved.ticked:
            return _refuse("The user switched this tool off. Continue without it.")
        if "_raw" in tc.arguments or "_positional" in tc.arguments:
            return _refuse("The arguments could not be read. Send them as a JSON object.")
        wanted = tool.parameters.get("properties", {})
        needed = tool.parameters.get("required", ())
        arguments = {
            key: _fit(value, wanted.get(key, {}))
            for key, value in tc.arguments.items()
            if value is not None or key in needed  # many models write null for what they leave out
        }

        decision = await self._permissions.authorize_tool(
            session.id,
            Path(session.workspace_root),
            server.name,
            tool.name,
            {_readable(key): _readable(value) for key, value in arguments.items()},
            # Chat mode has no menu for permissions, so it always asks
            TerminalMode.ADVANCED if session.chat_only else session.terminal_mode,
        )
        if not decision.allowed:
            return _refuse(decision.reason + (f" (User note: {decision.user_note})" if decision.user_note else ""))

        try:
            result = await server.call(tool, arguments)
        except McpError as exc:
            return _refuse(server.hide(f"The server {server.name} has a problem. {exc}"))
        text = server.hide(_read_result(result)[:_MAX_KEPT_CHARS])
        shown, path = _limit(text, layout, can_open=not session.chat_only)
        if result.get("isError") is True:
            refused = _refuse(shown or "The tool failed without saying why.")
            return refused.model_copy(update={"scratch_path": path})
        return ToolExecutionResult(
            tool_call_id=tc.id,
            tool_name=tc.name,
            ok=True,
            output=shown or "Done. The tool returned nothing.",
            scratch_path=path,
            is_mutating=True,
        )

    async def close(self) -> None:
        """End all servers."""
        endings = [*self._ending, *(server.end() for server in self._servers.values())]
        await asyncio.gather(*endings, return_exceptions=True)


def _limit(text: str, layout: WorkspaceLayout, *, can_open: bool) -> tuple[str, str | None]:
    """Keep the start of a long result, and put all of it into a file."""
    limit = _MAX_RESULT_CHARS if can_open else _MAX_CHAT_RESULT_CHARS
    if len(text) <= limit:
        return text, None
    name = f"tool_{hashlib.sha1(text.encode('utf-8', 'replace')).hexdigest()[:10]}.txt"
    layout.scratch_dir.mkdir(parents=True, exist_ok=True)
    path = layout.scratch_dir / name
    path.write_text(text, encoding="utf-8", errors="replace")
    line_end = text.rfind("\n", limit - 400, limit)
    start = text[: line_end if line_end > 0 else limit]
    where = f"are in .harness/scratch/{name}" if can_open else "were left out"
    return f"{start}\n[{len(text) - len(start):,} more characters {where}]", str(path)
