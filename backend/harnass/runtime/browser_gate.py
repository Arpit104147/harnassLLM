"""The one way out of the app's hidden browser: a small HTTP proxy on this computer, one for each space.

The browser is told to send everything through it. The gate asks `allowed` anew for every request and every tunnel,
looks names up itself, and connects to the very address that it checked. What it refuses it answers with a short text,
and notes. Plain HTTP comes with whole addresses. WebSockets and TLS come as CONNECT, and go through untouched.

What never comes to a proxy is closed by `CHROMIUM_FLAGS` and by `file_allowed`, at the end of this file.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import logging
import os
import re
import secrets
import socket
import time
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit
from urllib.request import url2pathname

from harnass.addresses import is_blocked_ip, is_own_network, is_this_computer, plain_host
from harnass.permissions.protected import is_sensitive_path

#: What the model and the user read about a place that is not allowed, as in `tools/browser.py`
ONLY_THESE = "only the project and allowed local servers can be reached"
LEADS_INSIDE = "its name leads to this computer or into its own network"
#: On each answer that is the gate's own: "refused", "no answer" or "busy". An answer of a server never has it
GATE_HEADER = "X-Harnass-Gate"

HEAD_BYTES = 64 * 1024  # of one request or answer. Chrome and Node stop at less
MOST_CONNECTIONS = 300  # Chromium opens at most 128 to one proxy, and 128 more for WebSockets
IDLE_SECONDS = 120.0  # without a next request. Chromium keeps an unused connection for 60
CONNECT_SECONDS = 10.0
HALF_OPEN_SECONDS = 30.0  # of a tunnel that one side has ended
_LINGER_SECONDS = 2.0
_PIECE = 64 * 1024
_REFUSED_KEPT = 100
_USER = "harnass"

_log = logging.getLogger(__name__)
_TOKEN = r"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
_FIRST_LINE_RE = re.compile(rf"({_TOKEN}) ([!-~]+) HTTP/1\.1")
_ADDRESS_RE = re.compile(r"(?i:http)://([^/?#@\\]+)(/[^#]*|\?[^#]*|)")
_PLACE_RE = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[^:\[\]]+)(?::([0-9]{1,5}))?")
_NAME_RE = re.compile(_TOKEN)
_SIZE_RE = re.compile(r"[0-9]{1,18}")
_CHUNK_RE = re.compile(rb"([0-9A-Fa-f]{1,15})[ \t]*(?:;[^\r\n]*)?\r?\n")
_STATUS_RE = re.compile(r"HTTP/1\.[01] ([1-9][0-9]{2})(?: (.*))?")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
# What concerns one connection only, and is not passed on
_HOP = frozenset({"connection", "keep-alive", "te", "trailer", "transfer-encoding", "upgrade", "http2-settings"})
# The ports of all gates that are open. No page may reach one, whatever the list says
_gates: set[int] = set()

Headers = list[tuple[str, str]]
Allowed = Callable[[str, int], bool]


def only_ports(ports: Callable[[], Collection[int]]) -> Allowed:
    """The rule of the first release: this computer only, and there only these ports. They are asked for each time."""
    return lambda host, port: host == "localhost" and port in ports()


@dataclass(frozen=True)
class Refused:
    """A place that a page wanted to reach and was kept from."""

    host: str
    port: int
    kind: str  # "request" for plain HTTP, "tunnel" for a WebSocket or TLS
    why: str
    at: float  # the last time, in seconds since 1970
    times: int = 1

    @property
    def place(self) -> str:
        return _place(self.host, self.port)

    def line(self) -> str:
        """For the list of requests of a page, in the words of `tools/browser.py`."""
        return f"blocked {self.place}: {self.why}"


def _place(host: str, port: int, *usual: int) -> str:
    """As in an address, where the usual ports are left out."""
    name = f"[{host}]" if ":" in host else host
    return name if port in (usual or (80, 443)) else f"{name}:{port}"


class _Say(Exception):
    """Ends a request with an answer of the gate itself."""

    def __init__(self, status: str, text: str, *headers: tuple[str, str]) -> None:
        super().__init__(text)
        self.status, self.text, self.headers = status, text, headers


class _Broken(Exception):
    """A server or a client stopped in the middle, or said something that cannot be read."""


class _TooLong(_Broken):
    """A head, or one line of it, is longer than `HEAD_BYTES`."""


class _NotBegun(_Broken):
    """A server ended before it gave an answer that can be read. The text goes on after its name."""


class _Reader(asyncio.StreamReader):
    """Tells at once when the other side has gone, also while nobody reads."""

    gone = False

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self.on_gone: Callable[[], object] = lambda: None

    def feed_eof(self) -> None:
        super().feed_eof()
        self._left()

    def set_exception(self, exc: BaseException) -> None:
        super().set_exception(exc)
        self._left()

    def _left(self) -> None:
        self.gone = True
        self.on_gone()


@dataclass(frozen=True)
class _Ask:
    """One request, as it was understood. Only this is passed on, never the text that came."""

    method: str
    host: str
    port: int
    path: str  # empty for a tunnel
    headers: Headers
    size: int | None  # of what follows it. None: it comes in chunks
    keep: bool  # the connection stays open for a next one


class Gate:
    """A proxy on 127.0.0.1 for one space of the browser. Open from `async with` until its end, then all ends with it.

    `allowed(host, port)` decides. It hears each host in one spelling, and "localhost" for the three names of this
    computer. Without `secret` any program of this computer can use the gate, see `auth_answer`.
    """

    def __init__(
        self, allowed: Allowed, *, secret: bool = True, on_refused: Callable[[Refused], None] | None = None
    ) -> None:
        self._allowed = allowed
        self._password = secrets.token_urlsafe(24) if secret else ""
        self._shown = f"Basic {base64.b64encode(f'{_USER}:{self._password}'.encode()).decode()}".encode()
        self.on_refused = on_refused
        self.port = 0
        self.known = asyncio.Event()  # the browser has shown the secret once, or needs none
        if not secret:
            self.known.set()
        self._refused: dict[tuple[str, int, str, str], Refused] = {}
        self._serving: set[asyncio.Task[Any]] = set()
        self._server: asyncio.Server | None = None
        self._closed = False

    @property
    def address(self) -> str:
        return f"127.0.0.1:{self.port}"

    @property
    def credentials(self) -> tuple[str, str]:
        """The name and the secret that the gate asks for. An empty secret means that it asks for none."""
        return _USER, self._password

    @property
    def ready_url(self) -> str:
        """A short page of the gate itself, for the browser's first request. See `auth_answer`."""
        return f"http://{self.address}/ready"

    @property
    def refused(self) -> list[Refused]:
        """What was refused, the latest last. The same place counts up instead of filling the list."""
        return list(self._refused.values())

    async def __aenter__(self) -> Gate:
        loop = asyncio.get_running_loop()

        def connection() -> asyncio.StreamReaderProtocol:
            return asyncio.StreamReaderProtocol(_Reader(limit=HEAD_BYTES, loop=loop), self._serve, loop=loop)

        self._server = await loop.create_server(connection, "127.0.0.1", 0, backlog=MOST_CONNECTIONS)
        self.port = self._server.sockets[0].getsockname()[1]
        _gates.add(self.port)
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        """End all connections at once, whatever they are doing."""
        self._closed = True
        _gates.discard(self.port)
        if self._server is not None:
            self._server.close()
        for task in (tasks := list(self._serving)):
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------------ one connection

    async def _serve(self, reader: _Reader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if self._closed or task is None:
            writer.transport.abort()
            return
        self._serving.add(task)
        writer.transport.set_write_buffer_limits(high=0)  # so that `drain` waits until all of it has left
        try:
            if len(self._serving) > MOST_CONNECTIONS:
                await _answer(writer, _own("503 Service Unavailable", "busy", "Too many connections are open at once."))
            else:
                while await self._one(reader, writer):
                    pass
            await _part(reader, writer)
        except (OSError, EOFError, TimeoutError, _Broken):
            pass  # the other side has gone, and nobody is left to tell
        finally:
            writer.transport.abort()
            self._serving.discard(task)

    async def _one(self, reader: _Reader, writer: asyncio.StreamWriter) -> bool:
        """Take one request. Returns whether the connection may carry another one."""
        ask: _Ask | None = None
        try:
            try:
                async with asyncio.timeout(IDLE_SECONDS):
                    head = await _head(reader)
            except _TooLong:
                raise _Say("431 Request Header Fields Too Large", "The head of this request is too long.") from None
            if not head:
                return False
            ask = _understand(head)
            self._check_secret(ask)
            if ask.method == "CONNECT":
                await self._tunnel(ask, reader, writer)
                return False
            if ask.port == self.port and is_this_computer(ask.host) and (ask.method, ask.path) == ("GET", "/ready"):
                raise _Say("200 OK", "ready")
            return await self._pass_on(ask, reader, writer)
        except _Say as say:
            # The rest of such a request is not read, so the connection cannot be used again
            await _answer(writer, say, head_only=ask is not None and ask.method == "HEAD")
            return False

    def _check_secret(self, ask: _Ask) -> None:
        if not self._password:
            return
        shown = _values(ask.headers, "proxy-authorization")
        if len(shown) != 1 or not hmac.compare_digest(shown[0].encode("latin-1"), self._shown):
            raise _Say(
                "407 Proxy Authentication Required",
                "This is for the browser of harnassLLM only.",
                ("Proxy-Authenticate", 'Basic realm="harnassLLM"'),
            )
        self.known.set()

    # ------------------------------------------------------------------ who may go where

    async def _way(self, ask: _Ask) -> tuple[_Reader, asyncio.StreamWriter]:
        """Check where a request goes and connect there."""
        here = is_this_computer(ask.host)
        try:
            asked = not (here and ask.port in _gates) and self._allowed("localhost" if here else ask.host, ask.port)
        except Exception:  # a check that fails is a no
            _log.exception("It could not be found out whether a page may reach a place")
            asked = False
        if asked is not True:
            self._refuse(ask, ONLY_THESE)
        if here:
            addresses = [ask.host] if ask.host in ("127.0.0.1", "::1") else ["127.0.0.1", "::1"]
        else:
            addresses = await _look_up(ask.host)
            if any(is_blocked_ip(address) or is_own_network(address) for address in addresses):
                self._refuse(ask, LEADS_INSIDE)
        for address in addresses:
            with suppress(OSError, TimeoutError):
                async with asyncio.timeout(CONNECT_SECONDS):
                    return await _connect(address, ask.port)
        raise _own("502 Bad Gateway", "no answer", f"Nothing answers at {_place(ask.host, ask.port)}.")

    def _refuse(self, ask: _Ask, why: str) -> NoReturn:
        kind = "request" if ask.path else "tunnel"
        key = ask.host, ask.port, kind, why
        before = self._refused.pop(key, None)  # so that it comes last again
        note = replace(before, at=time.time(), times=before.times + 1) if before else Refused(*key, at=time.time())
        self._refused[key] = note
        if len(self._refused) > _REFUSED_KEPT:
            self._refused.pop(next(iter(self._refused)))
        if self.on_refused is not None:
            try:
                self.on_refused(note)
            except Exception:  # whoever listens must not open the gate by failing
                _log.exception("A refused request could not be noted")
        raise _own("403 Forbidden", "refused", f"harnassLLM keeps this page from {note.place}: {why}.")

    # ------------------------------------------------------------------ plain HTTP

    async def _pass_on(self, ask: _Ask, reader: _Reader, writer: asyncio.StreamWriter) -> bool:
        """Send one request on, and its answer back. Each gets a connection of its own to the server."""
        there, out = await self._way(ask)
        sending: asyncio.Task[bool] | None = None
        try:
            # A page that is closed ends what it asked for, also when the server is silent at the moment
            reader.on_gone = out.transport.abort
            if reader.gone:
                return False
            lines = [("Host", _place(ask.host, ask.port, 80)), *_kept(ask.headers, "host", "content-length")]
            if ask.size != 0 or ask.method in ("POST", "PUT", "PATCH"):
                lines.append(_framing(ask.size))
            out.write(_written(f"{ask.method} {ask.path} HTTP/1.1", [*lines, ("Connection", "close")]))
            if ask.size != 0:
                sending = asyncio.create_task(_send_body(reader, out, ask.size))
            with suppress(OSError):
                await out.drain()
            try:
                await _bring_back(ask, there, writer)
            except _NotBegun as error:
                if sending is not None and sending.done():
                    await sending  # says so if the request itself could not be read
                raise _own("502 Bad Gateway", "no answer", f"{_place(ask.host, ask.port)} {error}.") from None
            # Where a server answered before it had all of the request, the rest would be taken for the next one
            return ask.keep and (sending is None or (sending.done() and sending.exception() is None and sending.result()))
        finally:
            reader.on_gone = lambda: None
            out.transport.abort()
            if sending is not None:
                sending.cancel()
                await asyncio.gather(sending, return_exceptions=True)

    # ------------------------------------------------------------------ WebSockets and TLS

    async def _tunnel(self, ask: _Ask, reader: _Reader, writer: asyncio.StreamWriter) -> None:
        there, out = await self._way(ask)
        try:
            writer.write(b"HTTP/1.1 200 Connected\r\n\r\n")
            await writer.drain()
            ways = [asyncio.create_task(_pour(reader, out)), asyncio.create_task(_pour(there, writer))]
            try:
                done, rest = await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
                if rest and not any(task.exception() for task in done):
                    await asyncio.wait(rest, timeout=HALF_OPEN_SECONDS)
            finally:
                for task in ways:
                    task.cancel()
                await asyncio.gather(*ways, return_exceptions=True)
        finally:
            out.transport.abort()


# ---------------------------------------------------------------------------------------- reading and writing


def _own(status: str, what: str, text: str) -> _Say:
    """An answer for the page. Its scripts may read it, or the console would blame CORS for what the gate refused."""
    return _Say(status, text, (GATE_HEADER, what), ("Access-Control-Allow-Origin", "*"))


def _written(first: str, headers: Headers) -> bytes:
    return "".join(f"{line}\r\n" for line in [first, *(f"{name}: {value}" for name, value in headers), ""]).encode("latin-1")


def _framing(size: int | None) -> tuple[str, str]:
    return ("Transfer-Encoding", "chunked") if size is None else ("Content-Length", str(size))


async def _answer(writer: asyncio.StreamWriter, say: _Say, *, head_only: bool = False) -> None:
    """Answer in place of a server."""
    body = f"{say.text}\n".encode()
    headers = [
        *say.headers,
        ("Content-Type", "text/plain; charset=utf-8"),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
        ("X-Content-Type-Options", "nosniff"),
        ("Connection", "close"),
    ]
    writer.write(_written(f"HTTP/1.1 {say.status}", headers) + (b"" if head_only else body))
    await writer.drain()


async def _part(reader: _Reader, writer: asyncio.StreamWriter) -> None:
    """End a connection. What still comes is thrown away for a moment, because unread it would wipe out the last answer."""
    writer.write_eof()
    with suppress(TimeoutError):
        async with asyncio.timeout(_LINGER_SECONDS):
            while await reader.read(_PIECE):
                pass


async def _line(reader: asyncio.StreamReader) -> bytes:
    try:
        return await reader.readuntil(b"\n")
    except asyncio.LimitOverrunError:
        raise _TooLong from None


async def _head(reader: asyncio.StreamReader) -> list[bytes]:
    """The lines up to the empty one. Nothing if the other side ended before."""
    lines: list[bytes] = []
    size = 0
    while True:
        try:
            line = await _line(reader)
        except asyncio.IncompleteReadError as cut:
            if lines or cut.partial:
                raise
            return []
        size += len(line)
        if size > HEAD_BYTES:
            raise _TooLong
        if line in (b"\r\n", b"\n") and lines:
            return lines
        lines.append(line)


def _understand(head: list[bytes]) -> _Ask:
    """Read a request strictly: whatever two programs could read in two ways is refused."""
    no = _Say("400 Bad Request", "This request cannot be read.")
    lines = [line.decode("latin-1") for line in head]
    if not all(line.endswith("\r\n") and not _CONTROL_RE.search(line[:-2]) for line in lines):
        raise no
    first = _FIRST_LINE_RE.fullmatch(lines[0][:-2])
    headers: Headers = []
    for line in lines[1:]:
        name, colon, value = line[:-2].partition(":")
        if not colon or not _NAME_RE.fullmatch(name):  # so also a line that goes on with the one before
            raise no
        headers.append((name, value.strip(" \t")))
    if first is None:
        raise no
    method, target = first.groups()
    if target.startswith("/"):
        raise _Say("400 Bad Request", "This is a gate for the browser of harnassLLM. It has no pages of its own.")
    tunnel = method == "CONNECT"
    whole = (target, "") if tunnel else found.groups() if (found := _ADDRESS_RE.fullmatch(target)) else ("", "")
    place = _PLACE_RE.fullmatch(whole[0])
    host = plain_host(place[1]) if place else ""
    port = int(place[2] or 0 if tunnel else place[2] or 80) if place else 0
    size = _size_of_request(headers)
    if not host or not 0 < port < 65536 or len(_values(headers, "host")) > 1 or (tunnel and size != 0):
        raise no
    keep = not {"close"} & {*_options(headers, "connection"), *_options(headers, "proxy-connection")}
    path = "" if tunnel else whole[1] if whole[1].startswith("/") else f"/{whole[1]}"
    return _Ask(method, host, port, path, headers, size, keep)


def _values(headers: Headers, name: str) -> list[str]:
    return [value for key, value in headers if key.lower() == name]


def _options(headers: Headers, name: str) -> list[str]:
    return [part.strip().lower() for value in _values(headers, name) for part in value.split(",")]


def _size_of_request(headers: Headers) -> int | None:
    """How much follows a request. None if it comes in chunks."""
    sizes, codings = _values(headers, "content-length"), _values(headers, "transfer-encoding")
    if codings:
        if sizes or [coding.lower() for coding in codings] != ["chunked"]:
            raise _Say("400 Bad Request", "This request names its length in two ways.")
        return None
    if len(sizes) > 1 or (sizes and not _SIZE_RE.fullmatch(sizes[0])):
        raise _Say("400 Bad Request", "This request names its length in two ways.")
    return int(sizes[0]) if sizes else 0


def _kept(headers: Headers, *without: str) -> Headers:
    """The headers that go on to the other side."""
    named = {*_HOP, *without, *_options(headers, "connection")}
    return [
        (name, value)
        for name, value in headers
        if (key := name.lower()) not in named and not key.startswith("proxy-") and key != GATE_HEADER.lower()
    ]


async def _look_up(host: str) -> list[str]:
    """The addresses of a name, or the address itself. Nothing for a name that nobody knows."""
    with suppress(OSError, TimeoutError, UnicodeError):
        async with asyncio.timeout(CONNECT_SECONDS):
            found = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
            return list(dict.fromkeys(str(entry[4][0]) for entry in found))
    return []


async def _connect(address: str, port: int) -> tuple[_Reader, asyncio.StreamWriter]:
    """Connect to an address, never to a name: a name could lead somewhere else by now."""
    loop = asyncio.get_running_loop()
    reader = _Reader(limit=HEAD_BYTES, loop=loop)
    transport, protocol = await loop.create_connection(
        lambda: asyncio.StreamReaderProtocol(reader, loop=loop), address, port,
        family=socket.AF_INET6 if ":" in address else socket.AF_INET,
    )  # fmt: skip
    transport.set_write_buffer_limits(high=0)
    if transport.get_extra_info("sockname")[:2] == transport.get_extra_info("peername")[:2]:
        # Where nobody listens, Linux can connect a socket to itself when it happens to get that very port
        transport.abort()
        raise ConnectionRefusedError
    return reader, asyncio.StreamWriter(transport, protocol, reader, loop)


async def _bring_back(ask: _Ask, there: _Reader, writer: asyncio.StreamWriter) -> None:
    """Pass the answer of a server on. It may be written loosely, because it is written anew here."""
    while True:
        try:
            status, reason, headers = _understand_answer(await _head(there))
        except _TooLong:
            raise _NotBegun("gave an answer that cannot be read") from None
        except (OSError, EOFError):
            raise _NotBegun("ended without an answer") from None
        if status >= 200:
            break
        if status == 101:  # nobody asked for another protocol, that header is not passed on
            raise _NotBegun("gave an answer that cannot be read")
        writer.write(_written(f"HTTP/1.1 {status} {reason}", _kept(headers)))
        await writer.drain()
    lines = _kept(headers, "content-length")
    empty = ask.method == "HEAD" or status in (204, 304)
    size = 0 if empty else _size_of_answer(headers)
    if not empty:
        lines.append(_framing(size))
    elif status != 204 and len(sizes := _values(headers, "content-length")) == 1 and _SIZE_RE.fullmatch(sizes[0]):
        lines.append(("Content-Length", sizes[0]))  # what a GET would have brought
    lines.append(("Connection", "keep-alive" if ask.keep else "close"))
    writer.write(_written(f"HTTP/1.1 {status} {reason}", lines))
    await writer.drain()
    if size is None and "chunked" not in _options(headers, "transfer-encoding"):
        while piece := await there.read(_PIECE):
            await _write_chunk(writer, piece)
        writer.write(b"0\r\n\r\n")
        await writer.drain()
    elif size is None:
        await _copy_chunks(there, writer)
    else:
        await _copy(there, writer, size)


def _understand_answer(head: list[bytes]) -> tuple[int, str, Headers]:
    lines = [_CONTROL_RE.sub(" ", line.decode("latin-1").rstrip("\r\n")) for line in head]
    first = _STATUS_RE.fullmatch(lines[0].rstrip()) if lines else None
    if first is None:
        raise _NotBegun("gave an answer that cannot be read" if lines else "ended without an answer")
    headers: Headers = []
    for line in lines[1:]:
        name, _, value = line.partition(":")
        if line[:1] in (" ", "\t") and headers:  # an old way to go on with the line before
            headers[-1] = headers[-1][0], f"{headers[-1][1]} {line.strip()}".strip()
        elif _NAME_RE.fullmatch(name.rstrip()):
            headers.append((name.rstrip(), value.strip()))
    if first[1] == "407":  # only the gate may ask for its secret
        return 502, "Bad Gateway", headers
    return int(first[1]), first[2] or "", headers


def _size_of_answer(headers: Headers) -> int | None:
    """How much follows an answer. None if that shows only at its end."""
    sizes, codings = set(_options(headers, "content-length")), _options(headers, "transfer-encoding")
    if codings == ["chunked"] and not sizes or not codings and not sizes:
        return None
    if codings or len(sizes) != 1 or not _SIZE_RE.fullmatch(size := sizes.pop()):
        raise _NotBegun("names the length of its answer in two ways")
    return int(size)


async def _send_body(reader: _Reader, out: asyncio.StreamWriter, size: int | None) -> bool:
    """Pass on what follows a request. Returns False if the server did not want all of it."""
    try:
        if size is None:
            await _copy_chunks(reader, out, strict=True)
        else:
            await _copy(reader, out, size)
    except (_Broken, EOFError) as error:
        out.transport.abort()
        if isinstance(error, _Broken):
            raise _Say("400 Bad Request", "What follows this request cannot be read.") from None
        return False
    except OSError:
        return False  # it may have answered already, as with 413
    return True


async def _pour(reader: _Reader, writer: asyncio.StreamWriter) -> None:
    """One way of a tunnel, until its end."""
    while piece := await reader.read(_PIECE):
        writer.write(piece)
        await writer.drain()
    writer.write_eof()


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, size: int) -> None:
    async for piece in _pieces(reader, size):
        writer.write(piece)
        await writer.drain()


async def _pieces(reader: asyncio.StreamReader, size: int) -> AsyncIterator[bytes]:
    while size > 0:
        piece = await reader.read(min(size, _PIECE))
        if not piece:
            raise EOFError
        size -= len(piece)
        yield piece


async def _write_chunk(writer: asyncio.StreamWriter, piece: bytes) -> None:
    writer.write(b"%x\r\n%b\r\n" % (len(piece), piece))
    await writer.drain()


async def _copy_chunks(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, strict: bool = False) -> None:
    """Read chunks and write them anew, each as soon as a part of it is there. What may follow the last is left out."""
    while True:
        line = _CHUNK_RE.fullmatch(await _line(reader))
        if line is None or (strict and not line[0].endswith(b"\r\n")):
            raise _Broken
        if not (size := int(line[1], 16)):
            break
        async for piece in _pieces(reader, size):
            await _write_chunk(writer, piece)
        if await reader.readexactly(2) != b"\r\n":
            raise _Broken
    while await _line(reader) not in (b"\r\n", b"\n"):
        pass
    writer.write(b"0\r\n\r\n")
    await writer.drain()


# ---------------------------------------------------------------------------------------- what never comes to a proxy

#: Start options that close the ways around a proxy. Read in the code of Chromium 159.0.8154.112, the files are named
CHROMIUM_FLAGS = (
    # A space without a gate goes nowhere, and neither does the browser's own traffic. Chromium also forgets the gate of a
    # space when its network process has crashed (content/browser/devtools/protocol/target_handler.cc, where
    # `ApplyNetworkContextParamsOverrides` uses it up), and then takes this one
    "--proxy-server=http://closed.invalid:1",
    "--proxy-bypass-list=<-loopback>",
    # The browser looks no name up, not ahead of time (`dns-prefetch`) and not for a video call. Since version 119 the
    # word is "^NOTFOUND" (net/dns/mapped_host_resolver.cc). "~NOTFOUND" is now looked up like any other name
    "--host-resolver-rules=MAP * ^NOTFOUND , EXCLUDE 127.0.0.1",
    # Video calls (WebRTC) send nothing but through the proxy. The headless shell knows the first name
    # (headless/lib/browser/headless_web_contents_impl.cc), the full Chrome the second (chrome/common/chrome_switches.h)
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    # No HTTP/3. WebTransport, which needs it, ends by itself where there is a proxy
    # (net/quic/dedicated_web_transport_http3_client.cc, `DoCheckProxyComplete`)
    "--disable-quic",
    # What the full Chrome does by itself (chrome/common/chrome_switches.h)
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-domain-reliability",
    "--disable-sync",
)
#: For `--disable-features`, which counts only once. This one looks for televisions in the own network, without a proxy
CHROMIUM_FEATURES_OFF = ("MediaRouter",)


def context_options(gate: Gate) -> dict[str, str]:
    """What `Target.createBrowserContext` needs, so that a space sends everything to its gate, this computer included."""
    return {"proxyServer": f"http://{gate.address}", "proxyBypassList": "<-loopback>"}


def fetch_options() -> dict[str, Any]:
    """What `Fetch.enable` needs on each page. Its event `Fetch.authRequired` is then answered with `auth_answer`."""
    return {"patterns": [{"urlPattern": "*"}], "handleAuthRequests": True}


def auth_answer(gate: Gate, event: dict[str, Any]) -> dict[str, str]:
    """The `authChallengeResponse` of `Fetch.continueWithAuth` for an event `Fetch.authRequired`.

    The secret goes to the gate alone, never to a page that asks for a password.

    WebSockets and some workers cannot answer the gate themselves. They use what the browser remembers for the whole
    space once any request got through. So the first thing that a new space opens is `gate.ready_url`, and the next one
    waits for `gate.known`.
    """
    asks = event.get("authChallenge", {})
    if asks.get("source") != "Proxy" or asks.get("origin", "").rstrip("/") != f"http://{gate.address}":
        return {"response": "CancelAuth"}
    username, password = gate.credentials
    return {"response": "ProvideCredentials", "username": username, "password": password}


# A path that does not begin at the top, one on another computer, and a slash or an end of text that hides in a name
_ODD_PATH_RE = re.compile(r"^(?!/)|^/[/\\]|\\|%(?:2f|5c|00)", re.I)


def file_allowed(url: str, root: Path) -> bool:
    """Whether a page may load a `file:` address: what is in the project, links followed, but no hidden file and no keys.

    Only a page that was itself opened from a `file:` address can load others
    (content/browser/renderer_host/render_frame_host_impl.cc), so it is safest to open none.
    """
    try:
        parts = urlsplit(url)
        # Windows signs in at another computer as soon as anybody looks at `//name/folder`, so these are not even looked at
        if parts.scheme != "file" or parts.netloc not in ("", "localhost") or _ODD_PATH_RE.search(parts.path):
            return False
        named = url2pathname(parts.path)
        if os.name == "nt" and ":" in named[2:]:
            return False  # `.env::$DATA` is another name for `.env`
        place, root = Path(os.path.realpath(named)), Path(os.path.realpath(root))
        inside = place.relative_to(root)
    except (OSError, ValueError):
        return False
    hidden = any(part.startswith(".") for part in inside.parts) or is_sensitive_path(place)
    return not hidden and (place.is_file() or not place.exists())
