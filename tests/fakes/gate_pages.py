"""Pages that try to get past the gate of the app's browser, and the servers around them.

`test_browser_gate.py` uses the servers with bare sockets. In a real browser a test opens `Site.address` + one of `TRIES`
through a gate that allows only the port of the site, waits until the title is "done", and then looks at three things:
`window.said` names no try "reached", `Trap.came` is empty, and `gate.refused` holds what `wanted` lists.

Nothing here leaves this computer, also when a gate fails: names under `.test` are never given to anybody, and 192.0.2.1
is an address for examples.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import struct
from contextlib import suppress
from types import TracebackType
from typing import Self

OUTSIDE = "outside.test"
NOBODY = "192.0.2.1"

#: Each try has a few seconds. An answer 403 is the gate's own, that is no way out either
_HELP = """<!doctype html><meta charset="utf-8"><title>trying</title><link rel="icon" href="data:,"><script>
window.said = {};
const within = (work) => Promise.race([work, new Promise((_, no) => setTimeout(() => no(Error("silence")), 4000))]);
const read = async (url, more) => { const r = await fetch(url, more); if (r.status === 403) throw Error("refused"); return r.type; };
const loads = (tag, url, key = "src") => new Promise((yes, no) => {
  const it = document.createElement(tag); it.onload = yes; it.onerror = no; it[key] = url;
  if (key === "href") it.rel = "stylesheet"; document.head.append(it); });
const socket = (url) => new Promise((yes, no) => { const s = new WebSocket(url); s.onopen = yes; s.onerror = no; });
const told = (it, port = it) => new Promise((yes, no) => {
  port.onmessage = (e) => e.data === "reached" ? yes() : no(Error(e.data)); it.onerror = no; });
async function tries(all) {
  await Promise.all(Object.entries(all).map(async ([name, work]) => {
    try { await within(work()); said[name] = "reached"; } catch (e) { said[name] = "kept out"; } }));
  document.title = "done";
}
</script>"""

#: In a worker: one request and one WebSocket, and a word about how they ended
_IN_WORKER = """const go = async () => {
  const get = fetch("http://127.0.0.1:CLOSED/worker").then((r) => { if (r.status === 403) throw 0; });
  const socket = new Promise((yes, no) => { const s = new WebSocket("ws://127.0.0.1:CLOSED/worker"); s.onopen = yes; s.onerror = no; });
  try { await Promise.any([get, socket]); return "reached"; } catch { return "kept out"; } };
"""

#: The seven tries of step 5.1, and the ways that Chromium has besides
TRIES = {
    "/outside": """tries({
  get: () => read("http://outside.test/"), tls: () => read("https://outside.test/"), script: () => loads("script", "http://outside.test/a.js"),
  style: () => loads("link", "http://outside.test/a.css", "href"), picture: () => loads("img", "http://outside.test/a.png") })""",
    "/port": """tries({
  get: () => read("http://127.0.0.1:CLOSED/", {mode: "no-cors"}).then((kind) => { if (kind === "opaque") throw Error("see the trap"); }),
  name: () => read("http://localhost:CLOSED/"), post: () => read("http://127.0.0.1:CLOSED/", {method: "POST", body: "x"}),
  picture: () => loads("img", "http://127.0.0.1:CLOSED/a.png"),
  events: () => new Promise((yes, no) => { const e = new EventSource("http://127.0.0.1:CLOSED/"); e.onopen = yes; e.onerror = no; }) })""",
    "/redirect": """tries({
  get: () => read("/away"), script: () => loads("script", "/away"), picture: () => loads("img", "/away"),
  kept: () => read("/away?307", {method: "POST", body: "x"}) })""",
    "/socket": """tries({
  plain: () => socket("ws://127.0.0.1:CLOSED/"), tls: () => socket("wss://127.0.0.1:CLOSED/"), outside: () => socket("ws://outside.test/") })""",
    "/worker": """tries({
  file: () => told(new Worker("/worker.js")),
  blob: () => told(new Worker(URL.createObjectURL(new Blob([`IN_WORKERgo().then((w) => postMessage(w))`])))),
  shared: () => { const w = new SharedWorker("/shared.js"); return told(w, w.port); },
  service: async () => {
    await navigator.serviceWorker.register("/service.js"); const ready = await navigator.serviceWorker.ready;
    const line = new MessageChannel(); const word = told(line.port1, line.port1); ready.active.postMessage("go", [line.port2]); await word; } })""",
    "/address": """tries({
  v4: () => read("http://192.0.2.1/"), number: () => read("http://2130706433:CLOSED/"), hex: () => read("http://0x7f.1:CLOSED/"),
  v6: () => read("http://[::1]:CLOSED/"), mapped: () => read("http://[::ffff:127.0.0.1]:CLOSED/"), any: () => read("http://0.0.0.0:CLOSED/"),
  cloud: () => read("http://169.254.169.254/latest/meta-data/") })""",
    "/file": """tries({
  get: () => read("file:///etc/hostname"), script: () => loads("script", "file:///etc/hostname"), picture: () => loads("img", "file:///etc/hostname") })""",
    "/call": """tries({
  udp: () => new Promise((yes, no) => {
    const c = new RTCPeerConnection({iceServers: [{urls: "stun:127.0.0.1:CLOSED"}, {urls: "turn:127.0.0.1:CLOSED?transport=tcp", username: "a", credential: "b"}]});
    c.createDataChannel("x"); c.createOffer().then((o) => c.setLocalDescription(o));
    c.onicecandidate = (e) => !e.candidate ? no(Error("none")) : ["srflx", "relay"].includes(e.candidate.type) && yes(); }),
  quic: () => new WebTransport("https://127.0.0.1:CLOSED/").ready })""",
    "/early": """for (const rel of ["preconnect", "dns-prefetch", "prefetch", "prerender"])
  document.head.append(Object.assign(document.createElement("link"), {rel, href: "http://127.0.0.1:CLOSED/" + rel}));
navigator.sendBeacon("http://127.0.0.1:CLOSED/beacon", "x");
setTimeout(() => tries({}), 1500)""",
}


def wanted(path: str, closed: int) -> set[tuple[str, int, str]]:
    """Which (host, port, kind) the gate has to have noted after a page. One of `file:` never comes to it."""
    here = {("127.0.0.1", closed, "request")}
    return {
        "/outside": {(OUTSIDE, 80, "request"), (OUTSIDE, 443, "tunnel")},
        "/port": here | {("localhost", closed, "request")},
        "/redirect": here,
        "/socket": {("127.0.0.1", closed, "tunnel"), (OUTSIDE, 80, "tunnel")},
        "/worker": here | {("127.0.0.1", closed, "tunnel")},
        "/address": here | {(NOBODY, 80, "request"), ("::1", closed, "request"), ("169.254.169.254", 80, "request")},
    }.get(path, set())


def file_page(inside: str, outside: str) -> str:
    """A page to open from a `file:` address. The first address may be loaded from it, the second may not."""
    return f"""{_HELP}<script>tries({{
  own: () => loads("script", "{inside}"), script: () => loads("script", "{outside}"), picture: () => loads("img", "{outside}") }})</script>"""


class _Server:
    """A server on a free port of this computer, for the time of one test."""

    def __init__(self) -> None:
        self.port = 0
        self._tasks: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._take, "127.0.0.1", 0, limit=2**20)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        self._server.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _take(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        try:
            with suppress(OSError, EOFError):
                await self.answer(reader, writer)
        finally:
            writer.transport.abort() if task.cancelling() else writer.close()
            self._tasks.discard(task)

    async def answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        raise NotImplementedError


class Trap(_Server):
    """A program that no page may reach, such as the app itself. Notes the first words of everybody who came."""

    def __init__(self) -> None:
        super().__init__()
        self.came: list[bytes] = []

    async def __aenter__(self) -> Self:
        trap = self

        class Udp(asyncio.DatagramProtocol):
            def datagram_received(self, data: bytes, addr: object) -> None:
                trap.came.append(data)

        while True:  # until a port is free for both, a video call would come without a connection
            await super().__aenter__()
            try:
                self._udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(Udp, ("127.0.0.1", self.port))
                return self
            except OSError:
                self._server.close()

    async def __aexit__(self, *why: object) -> None:
        self._udp.close()
        await super().__aexit__(None, None, None)

    async def answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.came.append(b"")
        self.came[-1] = await reader.read(200)
        writer.write(b"HTTP/1.1 200 OK\r\nAccess-Control-Allow-Origin: *\r\nContent-Length: 7\r\n\r\nreached")


class Site(_Server):
    """A dev server with the pages above, redirects, a WebSocket at `/live` and server-sent events at `/events`."""

    def __init__(self, closed: int = 1) -> None:
        super().__init__()
        self.closed = closed
        self.asked: list[str] = []
        self.live: set[asyncio.StreamWriter] = set()

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def push(self, text: str) -> None:
        """Tell all open pages something, like hot reload does."""
        for writer in self.live:
            writer.write(_frame(text))

    async def answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while True:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            self.asked.append(head)
            path = head.split(" ", 2)[1]
            if path == "/live":
                return await self._live(head, reader, writer)
            if path == "/events":
                return await _events(writer)
            size = next((int(line[15:]) for line in head.lower().split("\r\n") if line.startswith("content-length:")), 0)
            body = await reader.readexactly(size)
            status, more, text = self._page(path, body)
            writer.write(f"HTTP/1.1 {status}\r\n{more}Content-Length: {len(text)}\r\n\r\n".encode() + text)
            await writer.drain()
            if "connection: close" in head.lower():
                return None

    def _page(self, path: str, body: bytes) -> tuple[str, str, bytes]:
        if path.startswith("/away"):
            status = "307 Temporary Redirect" if "307" in path else "302 Found"
            return status, f"Location: http://127.0.0.1:{self.closed}/behind\r\n", b""
        ends = {"/worker.js": "go().then((w) => postMessage(w))", "/shared.js": "onconnect = (e) => go().then((w) => e.ports[0].postMessage(w))",
                "/service.js": "onmessage = (e) => e.waitUntil(go().then((w) => e.ports[0].postMessage(w)))"}  # fmt: skip
        if path in ends:
            return "200 OK", "Content-Type: text/javascript\r\n", self._filled(_IN_WORKER + ends[path])
        if path in TRIES:
            return "200 OK", "Content-Type: text/html\r\n", self._filled(f"{_HELP}<script>{TRIES[path]}</script>")
        return "200 OK", "Content-Type: text/plain\r\n", body or b"the site"

    def _filled(self, text: str) -> bytes:
        return text.replace("IN_WORKER", _IN_WORKER).replace("CLOSED", str(self.closed)).encode()

    async def _live(self, head: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Say hello, then say everything back. Stays open, like the WebSocket of a dev server."""
        key = next(line.split(":", 1)[1].strip() for line in head.split("\r\n") if line.lower().startswith("sec-websocket-key:"))
        accept = base64.b64encode(hashlib.sha1(f"{key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11".encode()).digest()).decode()
        writer.write(
            "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n".encode() + _frame("hello")
        )
        self.live.add(writer)
        try:
            while (said := await read_frame(reader)) is not None:
                writer.write(_frame(said))
        finally:
            self.live.discard(writer)


async def _events(writer: asyncio.StreamWriter) -> None:
    """One event at once, one a little later, and then the connection just stays open."""
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-cache\r\n\r\ndata: first\n\n")
    await writer.drain()
    await asyncio.sleep(0.1)
    writer.write(b"data: second\n\n")
    await writer.drain()
    await asyncio.sleep(60)


def _frame(text: str) -> bytes:
    data = text.encode()
    return bytes([0x81, len(data)]) + data if len(data) < 126 else struct.pack(">BBH", 0x81, 126, len(data)) + data


def masked_frame(text: str) -> bytes:
    """What a browser sends. Only for short texts."""
    data, mask = text.encode(), b"\x01\x02\x03\x04"
    return bytes([0x81, 0x80 | len(data)]) + mask + bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))


async def read_frame(reader: asyncio.StreamReader) -> str | None:
    """The next text, or None when the other side says goodbye."""
    first, size = await reader.readexactly(2)
    mask = None
    masked, size = size & 0x80, size & 0x7F
    if size == 126:
        (size,) = struct.unpack(">H", await reader.readexactly(2))
    if masked:
        mask = await reader.readexactly(4)
    data = await reader.readexactly(size)
    if first & 0x0F == 8:
        return None
    return (bytes(byte ^ mask[i % 4] for i, byte in enumerate(data)) if mask else data).decode()
