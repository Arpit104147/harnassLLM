"""One connection to a browser that carries many pages, over a pipe, a socket file or a port.

The app talks to each page over a connection of its own today. Here all pages share one, and each message names the page
it is for (`sessionId`). `Session` looks like `harnass.runtime.devtools.Tab`, so that the app's own tool can use it.
"""

from __future__ import annotations

import asyncio
import json
import struct
from collections.abc import Callable
from contextlib import suppress
from typing import Any, Protocol

from harnass.runtime.devtools import BrowserError

LIMIT = 2**27  # a picture of a long page is a message of some megabytes
_GONE = "the browser closed the connection"


class Writer(Protocol):
    """What a connection writes into: a transport, a stream, or a thread."""

    def write(self, data: bytes) -> None: ...
    def close(self) -> None: ...


class Connection:
    """Sends questions to the browser and hands out its answers and events. The three ways carry the same JSON."""

    def __init__(self, reader: asyncio.StreamReader, writer: Writer, *, frames: bool) -> None:
        self._reader, self._writer, self._frames = reader, writer, frames
        self._number = 0
        self._waiting: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._heard: dict[str, Callable[[str, dict[str, Any]], None]] = {}
        self.events: list[str] = []  # the names of what nobody listened to, for the report
        self.ended = asyncio.Event()
        self._listener = asyncio.create_task(self._listen())

    async def send(self, method: str, *, session: str = "", wait: float = 10.0, **params: Any) -> dict[str, Any]:
        """Ask the browser, or one of its pages, for something and return the answer."""
        if self.ended.is_set():
            raise BrowserError(_GONE)
        self._number += 1
        number = self._number
        answer = asyncio.get_running_loop().create_future()
        self._waiting[number] = answer
        message = {"id": number, "method": method, "params": params} | ({"sessionId": session} if session else {})
        self._write(json.dumps(message).encode())
        try:
            said = await asyncio.wait_for(answer, wait)
        except TimeoutError as exc:
            raise BrowserError(f"no answer to {method}") from exc
        finally:
            self._waiting.pop(number, None)
        if "error" in said:
            raise BrowserError(str(said["error"].get("message", said["error"])))
        return said.get("result", {})

    def listen(self, session: str, heard: Callable[[str, dict[str, Any]], None]) -> None:
        """Say who hears the events of one page. An empty name stands for those of the browser itself."""
        self._heard[session] = heard

    def forget(self, session: str) -> None:
        self._heard.pop(session, None)

    async def close(self) -> None:
        self._listener.cancel()
        self._writer.close()
        await asyncio.gather(self._listener, return_exceptions=True)
        self._end()

    # ------------------------------------------------------------------ the two ways to pack a message

    def _write(self, data: bytes, kind: int = 1) -> None:
        with suppress(ConnectionError, RuntimeError, OSError):
            self._writer.write(_frame(data, kind) if self._frames else data + b"\0")

    async def _listen(self) -> None:
        try:
            while True:
                self._take(await (self._framed() if self._frames else self._plain()))
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, OSError, EOFError):
            pass
        self._end()

    async def _plain(self) -> bytes:
        return (await self._reader.readuntil(b"\0"))[:-1]

    async def _framed(self) -> bytes:
        parts: list[bytes] = []
        while True:
            first, second = await self._reader.readexactly(2)
            size = second & 0x7F
            if size == 126:
                size = struct.unpack(">H", await self._reader.readexactly(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", await self._reader.readexactly(8))[0]
            data = await self._reader.readexactly(size)
            kind = first & 0x0F
            if kind == 8:
                raise EOFError
            if kind == 9:
                self._write(data, kind=10)
            elif kind in (0, 1, 2):
                parts.append(data)
                if first & 0x80:
                    return b"".join(parts)

    def _take(self, raw: bytes) -> None:
        said = json.loads(raw)
        if (number := said.get("id")) is not None:
            if (answer := self._waiting.get(number)) and not answer.done():
                answer.set_result(said)
        elif "method" in said:
            if heard := self._heard.get(said.get("sessionId", "")):
                heard(said["method"], said.get("params", {}))
            elif len(self.events) < 200:
                self.events.append(said["method"])

    def _end(self) -> None:
        self.ended.set()
        for answer in self._waiting.values():
            if not answer.done():
                answer.set_exception(BrowserError(_GONE))


def _frame(data: bytes, kind: int) -> bytes:
    """A WebSocket frame. Its mask is zero: that is allowed, and spares the work of masking each byte."""
    size = len(data)
    head = bytes([0x80 | kind])
    if size < 126:
        head += bytes([0x80 | size])
    elif size < 65_536:
        head += bytes([0x80 | 126]) + struct.pack(">H", size)
    else:
        head += bytes([0x80 | 127]) + struct.pack(">Q", size)
    return head + b"\0\0\0\0" + data


async def over_socket(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, path: str, host: str = "127.0.0.1") -> Connection:
    """Turn a connection to a port or a socket file into one that carries frames."""
    writer.write(
        f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
    )
    answer = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
    if b" 101 " not in answer.split(b"\r\n", 1)[0]:
        writer.close()
        raise BrowserError(f"the browser refused the connection: {answer[:200].decode('utf-8', 'replace')}")
    return Connection(reader, writer, frames=True)  # the writer itself: when nobody holds it, Python closes the connection


class Session:
    """One page on a shared connection. For its users it is what `devtools.Tab` is."""

    def __init__(self, link: Connection, session: str, target: str) -> None:
        self.link, self.session, self.target = link, session, target
        self.on_event: Callable[[str, dict[str, Any]], None] = lambda name, data: None
        link.listen(session, lambda name, data: self.on_event(name, data))

    async def send(self, method: str, *, wait: float = 10.0, **params: Any) -> dict[str, Any]:
        return await self.link.send(method, session=self.session, wait=wait, **params)

    async def evaluate(self, code: str, *, wait: float = 10.0) -> Any:
        """Run one line of JavaScript in the page and return its value."""
        said = await self.send("Runtime.evaluate", wait=wait, expression=code, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in said:
            facts = said["exceptionDetails"]
            raise BrowserError(str(facts.get("exception", {}).get("description") or facts.get("text", "")).split("\n")[0])
        return said.get("result", {}).get("value")

    async def close(self) -> None:
        self.link.forget(self.session)


async def open_tab(link: Connection, context: str = "") -> Session:
    """Open a page, in a closed-off space of its own if one is named, and attach to it on the same connection."""
    where = {"browserContextId": context} if context else {}
    target = (await link.send("Target.createTarget", url="about:blank", **where))["targetId"]
    said = await link.send("Target.attachToTarget", targetId=target, flatten=True)
    return Session(link, said["sessionId"], target)
