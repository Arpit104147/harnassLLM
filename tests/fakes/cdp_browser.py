"""A stand-in for Chrome that speaks a little of the DevTools protocol, so that tests need no real browser.

Started like a browser: it takes `--user-data-dir=...`, writes the port it took into that folder and
answers on it. It holds every page load until the app says whether the request may go, as Chrome does
with `Fetch.enable`. What it was asked is written, one method a line, to the file in `FAKE_CDP_LOG`.

With `FAKE_CDP_LOADS` it really loads pages over HTTP, see `LoadingPage`.
"""

from __future__ import annotations

import asyncio
import base64
import http.client
import json
import os
import re
import struct
import sys
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit


def one_colour_png(size: int = 8) -> bytes:
    row = b"\x00" + b"\x10\x20\x30" * size
    raw = zlib.compress(row * size)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")


OUTLINE = {"lines": ['[1] button "Start"', 'h1 "Fake page"'], "cut": False, "refs": 1, "title": "Fake", "scroll": [0, 0, 1280, 720], "view": [1280, 720]}
LAYOUT = {"title": "Fake", "view": [1280, 720], "scroll": [0, 0], "boxes": ["div#app at 0,0 1280x720"]}
# What the page itself measures: software drawing, and no `performance.memory`, so the heap comes from the browser
MEASURED = {
    "nav": {"dom": 50, "load": 80, "response": 10, "bytes": 1024}, "paint": {}, "frames": [16.7] * 30, "start": 0,
    "long": [[10.0, 90.0]], "glContexts": 1, "glErrors": {"1282": 3}, "lost": 0, "heap": None, "resources": 2,
    "renderer": "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero)), SwiftShader driver)",
}  # fmt: skip


class Page:
    def __init__(self, writer: asyncio.StreamWriter, log: Path | None) -> None:
        self.writer, self.log = writer, log
        self.url = "about:blank"
        self.waiting: dict[str, tuple[int, str]] = {}  # request id: the number of the navigate call, its address
        self.count = 0

    def send(self, message: dict[str, Any]) -> None:
        data = json.dumps(message).encode()
        size = len(data)
        head = bytes([0x81]) + (bytes([size]) if size < 126 else bytes([126]) + struct.pack(">H", size) if size < 65536 else bytes([127]) + struct.pack(">Q", size))
        self.writer.write(head + data)

    def take(self, said: dict[str, Any]) -> None:
        method, number, params = said.get("method", ""), said.get("id"), said.get("params", {})
        if self.log:
            with self.log.open("a") as file:
                file.write(method + (f" {params['url']}" if "url" in params else "") + "\n")
        if method == "Page.navigate":
            self.count += 1
            request = f"r{self.count}"
            self.waiting[request] = (number, params["url"])
            self.send({"method": "Fetch.requestPaused", "params": {"requestId": request, "request": {"url": params["url"]}}})
            return
        if method in ("Fetch.continueRequest", "Fetch.failRequest"):
            call, url = self.waiting.pop(params["requestId"])
            self.send({"id": number, "result": {}})
            if method == "Fetch.failRequest":
                self.send({"id": call, "result": {"frameId": "1", "errorText": "net::ERR_BLOCKED_BY_CLIENT"}})
                return
            self.url = url
            self.send({"id": call, "result": {"frameId": "1"}})
            if "broken" in url:
                details = {"exceptionDetails": {"text": "Uncaught", "exception": {"description": "ReferenceError: missing is not defined"}, "url": url, "lineNumber": 2}}
                self.send({"method": "Runtime.exceptionThrown", "params": details})
            if "lost" in url:  # a page that asks for a file that is not there
                gone = url.rsplit("/", 1)[0] + "/gone.js"
                self.send({"method": "Network.requestWillBeSent", "params": {"requestId": "n1", "request": {"url": gone}}})
                answer = {"requestId": "n1", "type": "Script", "response": {"url": gone, "status": 404, "mimeType": "text/plain"}}
                self.send({"method": "Network.responseReceived", "params": answer})
            self.send({"method": "Page.loadEventFired", "params": {}})
            return
        result: dict[str, Any] = {}
        if method == "Page.getNavigationHistory":
            result = {"currentIndex": 0, "entries": [{"id": 1, "url": self.url, "title": "Fake"}]}
        elif method == "Page.captureScreenshot":
            result = {"data": base64.b64encode(one_colour_png()).decode()}
        elif method == "Runtime.evaluate":
            code = params.get("expression", "")
            value: Any = OUTLINE if "__hRefs = []" in code else LAYOUT if "boxes" in code else None
            if "===" in code and "=>" not in code:  # an assert: only the title is as it says
                value = code == "1 + 1 === 2" or "document.title === 'Fake'" in code
            if "requestAnimationFrame(step)" in code:  # only a game has WebGL mistakes here
                value = {**MEASURED, "glErrors": MEASURED["glErrors"] if "game" in self.url else {}}
            result = {"result": {"type": "object", "value": value}}
        elif method == "Performance.getMetrics":
            result = {"metrics": [{"name": "JSHeapUsedSize", "value": 3 * 2**20}, {"name": "JSHeapTotalSize", "value": 4 * 2**20}]}
        elif method == "SystemInfo.getInfo":
            result = {"gpu": {"devices": [{"deviceString": "Intel(R) Iris(R) Xe Graphics"}]}}
        self.send({"id": number, "result": result})


class LoadingPage(Page):
    """Loads the page and the files it names over HTTP, and asks for /favicon.ico when it names no icon, as Chrome does.

    It runs no script. Of the text of a page it understands: `// LOG words` is a console error, `// GET address` a
    `fetch`, and `needs(NAME)` throws when a request to the internet was blocked. `// NEVER` keeps it from finishing.
    In the page's own script files it understands `// LOG words`, and `// THROW words` for an error that nobody catches.
    """

    def __init__(self, writer: asyncio.StreamWriter, log: Path | None) -> None:
        super().__init__(writer, log)
        self.decided: dict[str, asyncio.Future[bool]] = {}
        self.job: asyncio.Future[None] | None = None

    def event(self, method: str, **params: Any) -> None:
        self.send({"method": method, "params": params})

    async def ask(self, url: str, kind: str) -> tuple[int, str]:
        """One request: first held, then sent. Status 0 means that it was blocked, and 1 that nobody answered."""
        self.count += 1
        number, job = f"9.{self.count}", f"interception-job-{self.count}.0"
        self.event("Network.requestWillBeSent", requestId=number, request={"url": url}, type=kind)
        self.decided[job] = asyncio.get_running_loop().create_future()
        self.event("Fetch.requestPaused", requestId=job, networkId=number, request={"url": url}, resourceType=kind)
        if not await self.decided[job]:
            self.event("Network.loadingFailed", requestId=number, type=kind, errorText="net::ERR_BLOCKED_BY_CLIENT", canceled=False)
            return 0, ""
        try:
            status, holds, body = await asyncio.to_thread(self.fetch, url)
        except OSError:
            self.event("Network.loadingFailed", requestId=number, type=kind, errorText="net::ERR_CONNECTION_REFUSED", canceled=False)
            return 1, ""
        self.event("Network.responseReceived", requestId=number, type=kind, response={"url": url, "status": status, "mimeType": holds})
        return status, body

    @staticmethod
    def fetch(url: str) -> tuple[int, str, str]:
        parts = urlsplit(url)
        connection = http.client.HTTPConnection(parts.hostname or "", parts.port or 80, timeout=5)
        connection.request("GET", parts.path or "/")
        answer = connection.getresponse()
        return answer.status, answer.headers.get_content_type(), answer.read().decode("utf-8", "replace")

    def say(self, thrown: bool, words: str, url: str, line: int) -> None:
        """An error that nobody caught, or one that a script wrote into the console. Lines count from 0 here."""
        if thrown:
            details = {"text": "Uncaught", "exception": {"description": f"{words}\n    at {url}:{line + 1}:1"}, "url": url, "lineNumber": line}
            self.event("Runtime.exceptionThrown", exceptionDetails=details)
        else:
            frames = [{"url": url, "lineNumber": line}]
            self.event("Runtime.consoleAPICalled", type="error", args=[{"type": "string", "value": words}], stackTrace={"callFrames": frames})

    async def load(self, call: int, url: str) -> None:
        status, html = await self.ask(url, "Document")
        if status in (0, 1):
            self.send({"id": call, "result": {"frameId": "1", "errorText": "net::ERR_CONNECTION_REFUSED" if status else "net::ERR_BLOCKED_BY_CLIENT"}})
            return
        self.url = url
        self.send({"id": call, "result": {"frameId": "1"}})
        cut_off, scripts = False, []
        for tag, address in re.findall(r"<(script|link|img)[^>]*?(?:src|href)=[\"']([^\"']+)", html):
            kind = {"script": "Script", "link": "Stylesheet", "img": "Image"}[tag]
            if address.startswith("data:"):
                continue
            answered, text = await self.ask(urljoin(url, address), kind)
            cut_off |= answered == 0
            if kind == "Script" and answered == 200:
                scripts += [(urljoin(url, address), number, line) for number, line in enumerate(text.splitlines())]
        if cut_off and (name := re.search(r"needs\((\w+)\)", html)):
            self.say(True, f"ReferenceError: {name[1]} is not defined", url, 3)
        for address in re.findall(r"// GET (\S+)", html):
            await self.ask(urljoin(url, address), "Fetch")
        for said in re.findall(r"// LOG (.+)", html):
            self.say(False, said, url, 1)
        for place, number, line in scripts:
            if said := re.search(r"// (LOG|THROW) (.+)", line):
                self.say(said[1] == "THROW", said[2], place, number)
        if "// NEVER" not in html:
            self.event("Page.loadEventFired")
        if "rel=\"icon\"" not in html:
            await self.ask(urljoin(url, "/favicon.ico"), "Other")
        await self.writer.drain()

    def take(self, said: dict[str, Any]) -> None:
        method, params = said.get("method", ""), said.get("params", {})
        if method == "Page.navigate":
            if self.log:
                with self.log.open("a") as file:
                    file.write(f"{method} {params['url']}\n")
            self.job = asyncio.ensure_future(self.load(said["id"], params["url"]))
        elif method in ("Fetch.continueRequest", "Fetch.failRequest"):
            self.send({"id": said["id"], "result": {}})
            self.decided.pop(params["requestId"]).set_result(method == "Fetch.continueRequest")
        else:
            super().take(said)


async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, port: list[int], log: Path | None) -> None:
    head = (await reader.readuntil(b"\r\n\r\n")).decode()
    if head.startswith("PUT /json/new"):
        body = json.dumps({"webSocketDebuggerUrl": f"ws://127.0.0.1:{port[0]}/devtools/page/1"}).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        await writer.drain()
        writer.close()
        return
    writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
    page = (LoadingPage if os.environ.get("FAKE_CDP_LOADS") else Page)(writer, log)
    try:
        while True:
            first, second = await reader.readexactly(2)
            size = second & 0x7F
            if size == 126:
                size = struct.unpack(">H", await reader.readexactly(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", await reader.readexactly(8))[0]
            mask = await reader.readexactly(4)
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(await reader.readexactly(size)))
            if first & 0x0F == 8:
                break
            page.take(json.loads(data))
            await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError):
        pass


async def main() -> None:
    profile = next(Path(arg.split("=", 1)[1]) for arg in sys.argv if arg.startswith("--user-data-dir="))
    log = Path(os.environ["FAKE_CDP_LOG"]) if os.environ.get("FAKE_CDP_LOG") else None
    port: list[int] = []
    server = await asyncio.start_server(lambda r, w: _serve(r, w, port, log), "127.0.0.1", 0)
    port.append(server.sockets[0].getsockname()[1])
    (profile / "DevToolsActivePort").write_text(f"{port[0]}\n/devtools/browser/fake\n")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
