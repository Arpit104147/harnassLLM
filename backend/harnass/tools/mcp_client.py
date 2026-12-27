"""A small client for the Model Context Protocol (MCP), with which other programs offer tools.

The messages are JSON-RPC 2.0, one per line to a program or one per HTTP request to an address.
Since version 2026-07-28 every request says which version it speaks. Servers from before that want
a greeting first ("initialize"), and most still do, so a new connection finds out what it has.

Specification: https://modelcontextprotocol.io/specification/2026-07-28
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import itertools
import json
import os
import re
import shutil
import signal
import sys
from collections import deque
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from harnass import __version__


NEWEST = "2026-07-28"
WITH_GREETING = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

_ME = {"name": "harnassLLM", "version": __version__}
_PROBE_S = 5.0  # some older servers say nothing at all when they do not know a request
_START_S = 120.0  # starters such as npx may have to download the program first
_LIST_S = 30.0
_CALL_S = 120.0
_CONNECT_S = 10.0
_MAX_ANSWER_BYTES = 16 * 1024 * 1024  # a large picture
_MAX_OTHER_LINES = 1_000
_MAX_TOOLS = 500

_UNREADABLE = "It sent an answer that this app cannot read."
_TOO_LONG = "It sent an answer that is far too long."
_FAILURE_RE = re.compile(r"error|fail|cannot|can't|not found|missing|required|denied|invalid", re.IGNORECASE)


class McpError(Exception):
    """Something went wrong with a server, in words for the user."""


class McpRefusal(McpError):
    """The server understood the message and answered with an error."""


class McpForgotten(McpError):
    """The server does not know this connection any more. It did nothing yet, so asking again is safe."""


def _messages(raw: bytes) -> list[dict[str, Any]]:
    """Read one message, or several that came together. Other text gives an empty list."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return []
    return [m for m in (data if isinstance(data, list) else [data]) if isinstance(m, dict) and "jsonrpc" in m]


def _answer_to_server(request: dict[str, Any]) -> dict[str, Any]:
    """Older servers may ask back. This app says that it is there, and otherwise offers nothing."""
    answer: dict[str, Any] = {"jsonrpc": "2.0", "id": request["id"]}
    if request["method"] == "ping":
        return answer | {"result": {}}
    return answer | {"error": {"code": -32601, "message": "Method not found"}}


# --------------------------------------------------------------------------- programs

# Ends a server with everything it started, because starters such as npx and uvx run the real program
# as their child. The system sends TERM when this app is gone, also after a crash. Then the whole
# group is asked to end, and killed two seconds later. A program that ends by itself takes the rest along
_KEEPER = """
trap 'trap "" TERM; kill -TERM 0; n=0
while [ $n -lt 20 ] && kill -0 $! 2>/dev/null; do sleep 0.1; n=$((n+1)); done
kill -KILL 0' TERM
exec 3<&0
"$@" <&3 3<&- &
exec 3<&- 0</dev/null
wait $!; code=$?
trap "" TERM; kill -TERM 0
exit $code
"""
# Installers put programs here and tell only the terminal about it, not apps from the start menu
_USUAL_PLACES = (".local/bin", ".cargo/bin", ".bun/bin", ".deno/bin", ".volta/bin", ".nvm/versions/node/*/bin")
_COMES_WITH = {"npx": "Node.js", "node": "Node.js", "npm": "Node.js", "uvx": "uv", "bunx": "Bun"}

# Windows has no such signal, and ends programs in another way anyhow
_KILL = getattr(signal, "SIGKILL", signal.SIGTERM)


def _search_path(path: str) -> str:
    """Add the usual places to a search path, newest version first."""
    places = [p for place in _USUAL_PLACES for p in Path.home().glob(place)]
    places.sort(key=lambda p: [int(n) for n in re.findall(r"\d+", str(p.relative_to(Path.home())))], reverse=True)
    return os.pathsep.join([path, *map(str, places)])


class ProgramLink:
    """Talks to a program that this app starts. Every line is one message."""

    def __init__(self, command: list[str], environment: dict[str, str], notes: deque[str]) -> None:
        self.problem = ""
        self._command = command
        self._environment = environment | {"PATH": _search_path(environment.get("PATH", os.defpath))}
        self._notes = notes  # what the program writes for people
        self._process: asyncio.subprocess.Process | None = None
        self._readers: list[asyncio.Task[None]] = []
        self._waiting: dict[int, asyncio.Future[dict[str, Any]]] = {}

    @property
    def alive(self) -> bool:
        """Whether the program can be asked something."""
        return self._process is not None and not self.problem

    async def open(self) -> None:
        """Start the program, again if it ran before."""
        await self.close()
        self._notes.clear()
        name = self._command[0]
        program = shutil.which(name, path=self._environment["PATH"])
        if program is None:
            tip = f"It comes with {_COMES_WITH[name]}. " if name in _COMES_WITH else ""
            raise McpError(
                f'The program "{name}" was not found. {tip}'
                f"If it is installed, use its full path, {'with the drive' if sys.platform == 'win32' else 'which starts with a slash'}."
            )
        if sys.platform == "win32":
            import subprocess

            command = [program, *self._command[1:]]
            spawn_kwargs: dict[str, object] = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        else:
            guard = shutil.which("setpriv")
            command = [
                *([guard, "--pdeathsig", "TERM", "--"] if guard else []),
                "/bin/sh", "-c", _KEEPER, "mcp", program, *self._command[1:],
            ]  # fmt: skip
            spawn_kwargs = {"start_new_session": True}
        try:
            self._process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._environment,
                cwd=Path.home(),
                limit=_MAX_ANSWER_BYTES,
                **spawn_kwargs,  # type: ignore[arg-type]
            )
        except (OSError, ValueError) as exc:
            raise McpError("The program could not be started.") from exc
        self.problem = ""
        work = (self._read_answers(), self._read_notes(), self._end_leftovers())
        self._readers = [asyncio.create_task(w) for w in work]

    async def exchange(self, message: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        """Send a request and wait for its answer."""
        answer: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._waiting[message["id"]] = answer
        try:
            await self.send(message)
            return await answer
        finally:
            self._waiting.pop(message["id"], None)

    async def send(self, message: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        """Send a message that needs no answer."""
        if not self.alive:
            raise McpError(self.problem or "It is not running.")
        assert self._process is not None and self._process.stdin is not None
        with contextlib.suppress(ConnectionError):  # it just ended, and the reader finds out why
            self._write(message)
            await self._process.stdin.drain()

    def _write(self, message: dict[str, Any]) -> None:
        assert self._process is not None and self._process.stdin is not None
        self._process.stdin.write(json.dumps(message).encode() + b"\n")

    def _note(self, raw: bytes) -> None:
        if line := raw[:500].decode("utf-8", "replace").strip():
            self._notes.append(line)

    def _fail_all(self, error: McpError) -> None:
        for answer in self._waiting.values():
            if not answer.done():
                answer.set_exception(error)

    async def _read_answers(self) -> None:
        """Give each answer to the one who waits for it, until the program ends."""
        assert self._process is not None and self._process.stdout is not None
        others = 0
        while True:
            try:
                raw = await self._process.stdout.readline()
            except ValueError:
                self._fail_all(McpError(_TOO_LONG))
                continue
            if not raw:
                break
            if messages := _messages(raw):
                others = 0
                for message in messages:
                    self._receive(message)
                continue
            self._note(raw)
            if b'"jsonrpc"' in raw:
                self._fail_all(McpError(_UNREADABLE))
            others += 1
            if others > _MAX_OTHER_LINES:
                self.problem = "It writes a lot of text that is not MCP. Is this the right program?"
                self._signal(_KILL)
                break
        try:
            async with asyncio.timeout(1):
                await self._process.wait()
        except TimeoutError:
            self._signal(signal.SIGTERM)  # it goes on, but without its output it is of no use
        await asyncio.sleep(0.05)  # its last words may still be on the way
        self.problem = self.problem or self._why_it_ended()
        self._fail_all(McpError(self.problem))

    def _receive(self, message: dict[str, Any]) -> None:
        number = message.get("id")
        if isinstance(message.get("method"), str):
            assert self._process is not None and self._process.stdin is not None
            # A program that asks without reading the answers must not fill the memory
            if number is not None and self._process.stdin.transport.get_write_buffer_size() < 65_536:
                self._write(_answer_to_server(message))
        elif isinstance(number, int) and number in self._waiting:
            if not self._waiting[number].done():
                self._waiting[number].set_result(message)
        elif number is None and "error" in message:
            self._fail_all(McpRefusal(_said(message["error"])))

    async def _read_notes(self) -> None:
        assert self._process is not None and self._process.stderr is not None
        while True:
            with contextlib.suppress(ValueError):  # a line without end
                raw = await self._process.stderr.readline()
                if not raw:
                    return
                self._note(raw)

    async def _end_leftovers(self) -> None:
        """End what a program started and left behind. It would keep the output open, so nobody saw the end."""
        assert self._process is not None
        await self._process.wait()
        await asyncio.sleep(0.5)
        self._signal(_KILL)

    def _why_it_ended(self) -> str:
        assert self._process is not None
        code = self._process.returncode
        hint = next((line for line in reversed(self._notes) if _FAILURE_RE.search(line)), "")
        return f"The program ended by itself{f' (code {code})' if code else ''}{f': {hint[:300]}' if hint else '.'}"

    def _signal(self, number: signal.Signals) -> None:
        """Send a signal to the program and everything it started."""
        assert self._process is not None
        if sys.platform == "win32":
            import subprocess

            if self._process.returncode is not None:
                return
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(self._process.pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
            return
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self._process.pid, number)

    async def close(self) -> None:
        """Close its input, which asks a server to end. Then end it and all it started."""
        if self._process is None:
            return
        self.problem = "It was stopped."
        assert self._process.stdin is not None
        self._process.stdin.close()
        for number, grace_s in ((None, 1.5), (signal.SIGTERM, 2.5), (_KILL, 2.0)):
            if number:
                self._signal(number)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(grace_s):
                    await self._process.wait()
                    break
        self._signal(_KILL)  # what ignored everything else
        for reader in self._readers:
            reader.cancel()
        await asyncio.gather(*self._readers, return_exceptions=True)
        self._fail_all(McpError(self.problem))
        self._process = None


# --------------------------------------------------------------------------- addresses


async def _limited(response: httpx.Response) -> AsyncIterator[bytes]:
    """Read an answer, but not without end."""
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > _MAX_ANSWER_BYTES:
            raise McpError(_TOO_LONG)
        yield chunk


async def _events(response: httpx.Response) -> AsyncIterator[bytes]:
    """Read the data of each event in an event stream."""
    data: list[bytes] = []
    rest: list[bytes] = []
    async for chunk in _limited(response):
        *lines, last = chunk.split(b"\n")
        for line in lines:
            line = b"".join([*rest, line]).rstrip(b"\r")
            rest = []
            if line.startswith(b"data:"):
                data.append(line[5:].removeprefix(b" "))
            elif not line:
                yield b"\n".join(data)
                data = []
        rest.append(last)
    if data:
        yield b"\n".join(data)


class AddressLink:
    """Talks to a server on the network. Every message is a request of its own."""

    def __init__(self, url: str, headers: dict[str, str], notes: deque[str]) -> None:
        self.problem = ""
        self._url = url
        self._headers = headers  # the user's own, with their keys
        self._notes = notes
        self._client: httpx.AsyncClient | None = None
        self._session = ""  # older servers give each connection a number

    @property
    def alive(self) -> bool:
        """Whether the server answered last time."""
        return self._client is not None and not self.problem

    async def open(self) -> None:
        """Get ready. Nothing is sent yet."""
        await self.close()
        self.problem = ""
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(None, connect=_CONNECT_S))

    @contextlib.asynccontextmanager
    async def _request(
        self, method: str, headers: dict[str, str], message: dict[str, Any] | None = None
    ) -> AsyncIterator[httpx.Response]:
        """Send one HTTP request. Errors never repeat a header, because it can be a key."""
        if self._client is None:
            raise McpError("It is not connected.")
        sent = {**self._headers, **headers, "Accept": "application/json, text/event-stream"}
        if self._session:
            sent["Mcp-Session-Id"] = self._session
        try:
            async with self._client.stream(method, self._url, json=message, headers=sent) as response:
                yield response
        except (httpx.LocalProtocolError, httpx.InvalidURL, httpx.UnsupportedProtocol, UnicodeError):
            raise McpError("The address or a header has characters that are not allowed there.") from None
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            self._notes.append(str(exc) or "No connection within 10 seconds")
            self.problem = "The address cannot be reached. Is it right, and is the server running?"
            raise McpError(self.problem) from None
        except httpx.HTTPError:
            raise McpError("The connection broke off.") from None

    async def exchange(self, message: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        """Send a request and return its answer."""
        for _ in range(2):
            async with self._request("POST", headers, message) as response:
                if response.has_redirect_location:
                    self._follow(response)
                    continue
                self._session = self._session or response.headers.get("mcp-session-id", "")
                if response.is_success and response.headers.get("content-type", "").startswith("text/event-stream"):
                    async for event in _events(response):
                        for part in _messages(event):
                            if "method" not in part:
                                return part
                            if "id" in part:
                                await self.send(_answer_to_server(part), headers)
                    raise McpError("It closed the connection before it answered.")
                return self._read(response, b"".join([chunk async for chunk in _limited(response)]))
        raise McpError("The address leads in a circle.")

    def _read(self, response: httpx.Response, body: bytes) -> dict[str, Any]:
        """Take the answer out of a response, or say what is wrong with it."""
        status = response.status_code
        if status in (401, 403):
            raise McpError(
                "The server wants a key, or does not accept this one. Add the key as a header, usually "
                "`Authorization` with `Bearer` and the key. Signing in through a website is not possible here."
            )
        if self._session and (status == 404 or (status == 400 and b"session" in body.lower())):
            self.problem = "The server closed the connection."
            raise McpForgotten(self.problem)
        if messages := _messages(body):
            return messages[0]
        if response.is_success and "html" not in response.headers.get("content-type", ""):
            raise McpError(_UNREADABLE)
        tip = " It looks like an address for the old SSE connection. Try one that ends in /mcp." if urlsplit(
            self._url
        ).path.rstrip("/").endswith("/sse") else ""
        if response.is_success or status in (400, 404, 405, 406):
            raise McpRefusal(f"There is no MCP server at this address (HTTP {status}).{tip}")
        raise McpRefusal(f"The server has a problem (HTTP {status}).")

    def _follow(self, response: httpx.Response) -> None:
        """Use the new address of a server that moved, but send no keys to another place."""
        old, new = httpx.URL(self._url), response.url.join(response.headers["location"])
        if (new.scheme, new.host, new.port) != (old.scheme, old.host, old.port):
            place = new.copy_with(query=None, fragment=None)
            raise McpError(f"The address leads to another place: {place} Enter that one if you trust it.")
        self._url = str(new)

    async def send(self, message: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        """Send a message that needs no answer."""
        async with self._request("POST", headers or {}, message):
            pass

    async def close(self) -> None:
        """Say goodbye to an older server, and close the connection."""
        if self._session:
            with contextlib.suppress(McpError, TimeoutError):
                async with asyncio.timeout(2), self._request("DELETE", {}):
                    pass
        self._session = ""
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()


# --------------------------------------------------------------------------- the protocol

_HEADER_NAME_RE = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")


def mirrored_arguments(schema: Any) -> dict[str, list[str]]:
    """Find the arguments a server wants as HTTP headers too: the header's name, and the way to the value.

    Raises ValueError if the server breaks the rules for this. Such a tool must not be used.
    """
    found: dict[str, list[str]] = {}

    def _look(part: Any, way: list[str], direct: bool) -> None:
        if isinstance(part, list):
            for item in part:
                _look(item, way, False)
        if not isinstance(part, dict):
            return
        if "x-mcp-header" in part:
            name = part["x-mcp-header"]
            allowed = direct and way and part.get("type") in ("string", "integer", "boolean")
            if not (allowed and isinstance(name, str) and _HEADER_NAME_RE.fullmatch(name)):
                raise ValueError("x-mcp-header is not allowed here")
            if name.lower() in map(str.lower, found):
                raise ValueError("two arguments want the same header")
            found[name] = way
        for key, value in part.items():
            if key == "properties" and isinstance(value, dict):
                for name, item in value.items():
                    _look(item, [*way, name], direct)
            elif key not in ("enum", "const", "default", "examples"):
                _look(value, way, False)

    try:
        _look(schema, [], True)
    except RecursionError as exc:
        raise ValueError("the schema is too deep") from exc
    return found


def _header_value(value: Any) -> str:
    """Write a value so that it can travel in a header."""
    text = value if isinstance(value, str) else json.dumps(value)
    is_plain = text.isascii() and text.isprintable() and text == text.strip()
    if is_plain and not (text.startswith("=?base64?") and text.endswith("?=")):
        return text
    return f"=?base64?{base64.b64encode(text.encode('utf-8', 'replace')).decode()}?="


def _said(error: Any) -> str:
    """Return the message of an error, as the server wrote it."""
    message = error.get("message") if isinstance(error, dict) else None
    return " ".join(str(message or "no reason given").split())[:500]


class McpConnection:
    """A conversation with one server, whichever version of the protocol it speaks."""

    def __init__(self, link: ProgramLink | AddressLink, protocol: str = "") -> None:
        self.link = link
        self.protocol = protocol  # what it spoke last time, or nothing if that is not known
        self._numbers = itertools.count(1)
        self._goodbyes: set[asyncio.Task[None]] = set()

    async def open(self) -> None:
        """Connect, and find out which version the server speaks."""
        await self.link.open()
        if self.protocol not in WITH_GREETING and await self._speaks_newest():
            return
        if not self.link.alive:
            await self.link.open()  # some older programs end when anything comes before the greeting
        try:
            await self._greet()
        except McpRefusal:
            # It was updated since last time, or started too slowly to hear the first question
            if not (self.link.alive and await self._speaks_newest()):
                raise

    async def _speaks_newest(self) -> bool:
        self.protocol = NEWEST
        try:
            found = await self._ask("server/discover", {}, within_s=_PROBE_S)
        except McpError:
            return False
        versions = found.get("supportedVersions")
        return isinstance(versions, list) and NEWEST in versions

    async def _greet(self) -> None:
        self.protocol = ""
        greeting = {"protocolVersion": WITH_GREETING[0], "capabilities": {}, "clientInfo": _ME}
        answer = await self._ask("initialize", greeting, within_s=_START_S)
        version = answer.get("protocolVersion")
        if version not in WITH_GREETING:
            raise McpError(f"It speaks a version of MCP that this app does not know: {str(version)[:40]}")
        self.protocol = version
        await self.link.send(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}, {"MCP-Protocol-Version": version}
        )

    async def _ask(
        self, method: str, params: dict[str, Any], *, within_s: float, headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Send a request and return its result. Whoever stops waiting also stops the server's work."""
        sent = {"MCP-Protocol-Version": self.protocol} if self.protocol else {}
        if self.protocol == NEWEST:
            sent |= {"Mcp-Method": method, **(headers or {})}
            params = params | {
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": NEWEST,
                    "io.modelcontextprotocol/clientInfo": _ME,
                    "io.modelcontextprotocol/clientCapabilities": {},
                }
            }
        number = next(self._numbers)
        message = {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
        try:
            async with asyncio.timeout(within_s):
                answer = await self.link.exchange(message, sent)
        except TimeoutError:
            self._cancel(number, method)
            raise McpError(f"It did not answer within {within_s:.0f} seconds.") from None
        except asyncio.CancelledError:
            self._cancel(number, method)
            raise
        if "error" in answer:
            raise McpRefusal(_said(answer["error"]))
        result = answer.get("result")
        if not isinstance(result, dict):
            raise McpError(_UNREADABLE)
        if (kind := result.get("resultType", "complete")) != "complete":
            asks = kind == "input_required"
            raise McpError("It asks a question back, which this app cannot answer." if asks else _UNREADABLE)
        return result

    def _cancel(self, number: int, method: str) -> None:
        """Tell the server that nobody waits any more. Over HTTP, newer ones see that by themselves."""
        is_seen = self.protocol == NEWEST and isinstance(self.link, AddressLink)
        if is_seen or method in ("server/discover", "initialize"):
            return

        async def _tell() -> None:
            message = {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": number, "reason": "The user stopped waiting"},
            }
            with contextlib.suppress(McpError, TimeoutError):
                async with asyncio.timeout(2):
                    await self.link.send(message, {"MCP-Protocol-Version": self.protocol} if self.protocol else {})

        task = asyncio.create_task(_tell())
        self._goodbyes.add(task)
        task.add_done_callback(self._goodbyes.discard)

    async def list_tools(self) -> list[dict[str, Any]]:
        """Return all tools as the server describes them. Long lists come in pages."""
        tools: list[dict[str, Any]] = []
        cursors: list[str] = []
        while len(tools) < _MAX_TOOLS:
            page = await self._ask("tools/list", {"cursor": cursors[-1]} if cursors else {}, within_s=_LIST_S)
            found = page.get("tools")
            tools += [t for t in found if isinstance(t, dict)] if isinstance(found, list) else []
            cursor = page.get("nextCursor")
            if not isinstance(cursor, str) or cursor in cursors:
                break
            cursors.append(cursor)
        return tools[:_MAX_TOOLS]

    async def call_tool(
        self, name: str, arguments: dict[str, Any], mirrored: dict[str, list[str]]
    ) -> dict[str, Any]:
        """Run a tool and return its result."""
        headers = {"Mcp-Name": _header_value(name)}
        for header, way in mirrored.items():
            value: Any = arguments
            for step in way:
                value = value.get(step) if isinstance(value, dict) else None
            if value is not None:
                headers[f"Mcp-Param-{header}"] = _header_value(value)
        return await self._ask(
            "tools/call", {"name": name, "arguments": arguments}, within_s=_CALL_S, headers=headers
        )

    async def close(self) -> None:
        """End the connection, and the program if there is one."""
        await self.link.close()
