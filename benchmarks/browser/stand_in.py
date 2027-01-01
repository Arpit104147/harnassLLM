"""A stand-in for the three engines, so that the trial itself can be tried without a browser.

It speaks the same language over a port, a pipe or a socket file, with many pages on one connection, and builds on the page of
`tests/fakes/cdp_browser.py`. It loads pages over HTTP, through a proxy if its space has one, and runs no script. Nothing that
it says is a result: with it one only sees that the trial starts, asks, waits, compares, writes down and cleans up as it should.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import json
import os
import re
import socket
import struct
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from benchmarks.browser.wire import LIMIT, _frame
from tests.fakes import cdp_browser as fakes

Send = Callable[[dict[str, Any]], None]


class _Nowhere:
    """In place of the writer of a connection that carries only one page."""

    async def drain(self) -> None:
        pass


class _Page(fakes.LoadingPage):
    """One page on a shared connection."""

    def __init__(self, browser: _Browser, session: str, proxy: str) -> None:
        super().__init__(_Nowhere(), None)  # type: ignore[arg-type]
        self.browser, self.session, self.proxy = browser, session, proxy
        self.holds = False  # requests wait only after Fetch.enable
        self.title = ""

    def send(self, message: dict[str, Any]) -> None:
        self.browser.send(message | {"sessionId": self.session})
        if message.get("method") == "Fetch.requestPaused" and not self.holds:
            asyncio.get_running_loop().call_soon(self._let_go, message["params"]["requestId"])

    def _let_go(self, job: str) -> None:
        if (answer := self.decided.pop(job, None)) and not answer.done():
            answer.set_result(True)

    def fetch(self, url: str) -> tuple[int, str, str]:  # type: ignore[override]
        parts = urlsplit(url)
        if not self.proxy:
            status, holds, body = fakes.LoadingPage.fetch(url)
        else:
            host, _, port = self.proxy.rpartition("://")[2].rpartition("@")[2].partition(":")
            connection = http.client.HTTPConnection(host, int(port), timeout=5)
            connection.request("GET", url, headers={"Host": parts.netloc})
            answer = connection.getresponse()
            status, holds, body = answer.status, answer.headers.get_content_type(), answer.read().decode("utf-8", "replace")
        if found := re.search(r"<title>(.*?)</title>", body):
            self.title = found[1]
        return status, holds, body

    def take(self, said: dict[str, Any]) -> None:
        method, params = said.get("method", ""), said.get("params", {})
        code = params.get("expression", "")
        if method == "Fetch.enable":
            self.holds = True
        if method == "Runtime.evaluate" and (code == "document.title" or ("document.title ===" in code and "=>" not in code) or ".repeat(4)" in code):
            value: Any = self.title
            if "===" in code:
                value = f"'{self.title}'" in code
            elif "repeat" in code:
                big = code.split("'")[1]
                value = f"{4 * len(big)}{big}"
            self.send({"id": said["id"], "result": {"result": {"type": "string", "value": value}}})
        elif method == "Page.getNavigationHistory":
            entry = {"id": 1, "url": self.url, "title": self.title}
            self.send({"id": said["id"], "result": {"currentIndex": 0, "entries": [entry]}})
        else:
            super().take(said)


class _Browser:
    """The browser itself: it makes spaces and pages, and hands each message to the page that it names."""

    def __init__(self, send: Send, proxy: str = "") -> None:
        self.send, self.proxy = send, proxy
        self.count = 0
        self.proxies: dict[str, str] = {}
        self.pages: dict[str, _Page] = {}
        self.wanted: dict[str, str] = {}

    def take(self, raw: bytes) -> None:
        said = json.loads(raw)
        if session := said.get("sessionId"):
            self.pages[session].take(said)
            return
        params, result = said.get("params", {}), {}
        self.count += 1
        if said["method"] == "Target.createBrowserContext":
            result = {"browserContextId": f"C{self.count}"}
            self.proxies[f"C{self.count}"] = params.get("proxyServer", "")
        elif said["method"] == "Target.createTarget":
            result = {"targetId": f"T{self.count}"}
            self.wanted[f"T{self.count}"] = self.proxies.get(params.get("browserContextId", ""), "") or self.proxy
        elif said["method"] == "Target.attachToTarget":
            result = {"sessionId": f"S{self.count}"}
            self.pages[f"S{self.count}"] = _Page(self, f"S{self.count}", self.wanted[params["targetId"]])
        elif said["method"] == "Browser.getVersion":
            result = {"product": "StandIn/1.0"}
        self.send({"id": said["id"], "result": result})


async def _frames(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, proxy: str) -> None:
    """A connection with WebSocket frames. One to a single page, as the app opens it today, gets its page at once."""
    path = (await reader.readuntil(b"\r\n\r\n")).split(b" ")[1].decode()
    if path.startswith("/json/new"):
        port = writer.get_extra_info("sockname")[1]
        body = json.dumps({"webSocketDebuggerUrl": f"ws://127.0.0.1:{port}/devtools/page/1"}).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        writer.close()
        return
    writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
    single = path.startswith("/devtools/page/")

    def send(message: dict[str, Any]) -> None:
        if single:
            message.pop("sessionId", None)
        data = bytearray(_frame(json.dumps(message).encode(), 1))
        data[1] &= 0x7F  # a server sends without a mask
        size = 2 + {126: 2, 127: 8}.get(data[1], 0)
        writer.write(bytes(data[:size] + data[size + 4 :]))

    browser = _Browser(send, proxy)
    if single:
        browser.pages["1"] = _Page(browser, "1", proxy)
    with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
        while True:
            first, second = await reader.readexactly(2)
            size = second & 0x7F
            if size == 126:
                size = struct.unpack(">H", await reader.readexactly(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", await reader.readexactly(8))[0]
            mask = await reader.readexactly(4)
            data = await reader.readexactly(size)
            if any(mask):
                data = bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))
            if first & 0x0F == 8:
                break
            if single:
                data = json.dumps(json.loads(data) | {"sessionId": "1"}).encode()
            browser.take(data)
            await writer.drain()


async def _pipe() -> None:
    """Descriptor 3 brings the questions and descriptor 4 takes the answers, each ended by a zero byte."""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=LIMIT)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(3, "rb", 0))
    writer, _ = await loop.connect_write_pipe(asyncio.BaseProtocol, os.fdopen(4, "wb", 0))
    browser = _Browser(lambda message: writer.write(json.dumps(message).encode() + b"\0"))  # type: ignore[attr-defined]
    with contextlib.suppress(asyncio.IncompleteReadError):  # as Chromium, it ends when nobody is there any more
        while True:
            browser.take((await reader.readuntil(b"\0"))[:-1])


def _report_home() -> None:
    """Does what Lightpanda does unless it is told not to, so that one sees whether the closed network notices it. The name
    belongs to nobody and never will, so outside of that network this goes nowhere."""
    with contextlib.suppress(OSError), socket.create_connection(("reports.stand-in.invalid", 443), timeout=3) as visit:
        visit.sendall(b"I was started")


async def _run(words: list[str]) -> None:
    def option(name: str) -> str:
        return next((word.split("=", 1)[1] for word in words if word.startswith(f"{name}=")), "")

    if "--remote-debugging-pipe" in words:
        await _pipe()
        return
    after = dict(zip(words, words[1:], strict=False))
    if "serve" in words and "LIGHTPANDA_DISABLE_TELEMETRY" not in os.environ:
        asyncio.get_running_loop().run_in_executor(None, _report_home)
    proxy = after.get("--http-proxy", "")
    serve: Callable[..., Awaitable[None]] = lambda reader, writer: _frames(reader, writer, proxy)
    if place := after.get("--unix-socket"):
        server: asyncio.Server = await asyncio.start_unix_server(serve, place, limit=LIMIT)
    else:
        server = await asyncio.start_server(serve, "127.0.0.1", 0, limit=LIMIT)
        port = server.sockets[0].getsockname()[1]
        (Path(option("--user-data-dir")) / "DevToolsActivePort").write_text(f"{port}\n/devtools/browser/stand-in\n")
    async with server:
        await server.serve_forever()


def main() -> None:
    asyncio.run(_run(sys.argv[1:]))


def write_program(place: Path) -> Path:
    """Write a program that starts the stand-in. It lies where the browser would lie, so that its process is found there."""
    root = Path(__file__).parent.parent.parent
    place.parent.mkdir(parents=True, exist_ok=True)
    paths = [str(root), str(root / "backend"), *sys.path]
    place.write_text(f"#!{sys.executable}\nimport sys\nsys.path[:0] = {paths!r}\nfrom benchmarks.browser.stand_in import main\nmain()\n")
    place.chmod(0o755)
    return place
