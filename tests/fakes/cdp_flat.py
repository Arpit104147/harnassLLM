"""A stand-in for Chromium as the app drives it itself: one connection that carries all pages ("flat" sessions).

How it is reached says its command line, as with the real ones:

    --remote-debugging-pipe           orders on descriptor 3, answers on 4, each ends with a zero byte
    --remote-debugging-io-pipes=A,B   the same on Windows, where the two are handles
    --unix-socket=FILE                WebSocket frames on a socket file, as Lightpanda has it
    --remote-debugging-port=0         WebSocket frames on a port, noted in the folder of --user-data-dir

It ends when its pipe is closed. A page does what it does in `cdp_browser.py`, also with `FAKE_CDP_LOADS`. New targets
are announced and held as `Target.setAutoAttach` asks. `Runtime.evaluate` also understands `fake.NAME(...)`, see
`FakePage.words`, and the browser answers `Fake.state` with all it knows, for tests to look at.

Each browser context has cookies and a storage of its own, and a proxy, which is asked for everything and shown its secret
the way Chromium does it (`Fetch.authRequired`). Of the scripts that use them, it understands the four lines in `_KEEPS`.
"""

from __future__ import annotations

import asyncio
import base64
import http.client
import json
import os
import re
import sys
import threading
from collections.abc import Callable, Coroutine
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

from cdp_browser import LoadingPage, Page

_FRAGMENT = 2**16
_KEEPS = re.compile(
    r"document\.cookie(?: = '(?P<cookie>[^=']+=[^']*)')?|localStorage\.setItem\('(?P<set>[^']+)', '(?P<value>[^']*)'\)"
    r"|localStorage\.getItem\('(?P<get>[^']+)'\)"
)


@dataclass
class Context:
    """What the pages of one browser context share."""

    proxy: str = ""
    bypass: str = ""
    shown: str = ""  # what the proxy wants to see, once it was told
    cookies: dict[str, str] = field(default_factory=dict)
    storage: dict[str, str] = field(default_factory=dict)


@dataclass
class Target:
    id: str
    kind: str
    url: str
    context: str = "usual"
    opener: str = ""
    held: bool = False
    heard_while_held: list[str] = field(default_factory=list)
    got_out: list[str] = field(default_factory=list)  # the addresses it has asked for, with nobody stopping it
    closed: bool = False
    crashed: bool = False


class _Drain:
    async def drain(self) -> None:
        """What is written goes out at once."""


class FakePage:
    """What a session does beside what `Page` or `LoadingPage` does."""

    def __init__(self, browser: Browser, session: str, target: Target, parent: str) -> None:
        super().__init__(_Drain(), browser.log)  # type: ignore[call-arg]
        self.browser, self.session, self.target, self.parent = browser, session, target, parent
        self.stops_requests = False
        self.wants_children: dict[str, Any] = {}
        self.stopped = ""  # the address that waits for an answer to Fetch.requestPaused
        self.answers_proxies = False
        self.secret: asyncio.Future[dict[str, Any]] | None = None

    def send(self, message: dict[str, Any]) -> None:
        self.browser.say({**message, "sessionId": self.session})

    def take(self, said: dict[str, Any]) -> None:
        method, number, params = said["method"], said["id"], said.get("params", {})
        if self.target.held:
            self.target.heard_while_held.append(method)
        if method == "Page.navigate":
            self.target.crashed = False
        if self.target.crashed:
            return
        if method == "Target.setAutoAttach":
            self.wants_children = params if params["autoAttach"] else {}
        elif method == "Runtime.runIfWaitingForDebugger":
            self.send({"id": number, "result": {}})
            self.browser.let_go(self.target)
            return
        elif method == "Target.detachFromTarget":
            self.browser.detach(params["sessionId"])
        elif method == "Page.addScriptToEvaluateOnNewDocument":
            self.send({"id": number, "result": {"identifier": str(len(params["source"]))}})
            return
        elif method == "Fetch.continueRequest" and params["requestId"] == "start":
            self.target.got_out.append(self.stopped)
        elif method == "Fetch.failRequest" and params["requestId"] == "start":
            self.stopped = ""
        elif method == "Runtime.evaluate" and (word := re.fullmatch(r"fake\.(\w+)\((.*)\)", params["expression"], re.DOTALL)):
            self.words(number, word[1], json.loads(f"[{word[2]}]"))
            return
        elif method == "Runtime.evaluate" and (line := _KEEPS.fullmatch(params["expression"])):
            self.send({"id": number, "result": {"result": {"type": "string", "value": self.keep(line)}}})
            return
        elif method == "Fetch.continueWithAuth" and self.secret is not None:
            self.secret.set_result(params["authChallengeResponse"])
        else:
            if method == "Fetch.enable":
                self.stops_requests, self.answers_proxies = True, bool(params.get("handleAuthRequests"))
            if method == "Fetch.continueRequest" and isinstance(self, FlatPage):
                _, url = self.waiting[params["requestId"]]
                if self.context.proxy and url.startswith(self.context.proxy):  # the only thing that this kind really loads
                    self.browser.begin(asyncio.to_thread(self.fetch, url))
            super().take(said)  # type: ignore[misc]
            return
        self.send({"id": number, "result": {}})

    @property
    def context(self) -> Context:
        return self.browser.spaces[self.target.context]

    def keep(self, line: re.Match[str]) -> str | None:
        """Write a cookie or something into the storage, or read it."""
        if line["cookie"]:
            name, _, value = line["cookie"].partition("=")
            self.context.cookies[name] = value
        elif line["set"]:
            self.context.storage[line["set"]] = line["value"]
        elif line["get"]:
            return self.context.storage.get(line["get"])
        return "; ".join(f"{name}={value}" for name, value in self.context.cookies.items())

    def fetch(self, url: str) -> tuple[int, str, str]:
        """Load an address, in a thread: a file, or through the proxy, which may ask for its secret first."""
        if url.startswith("file:"):
            return 200, "text/html", Path(url2pathname(urlsplit(url).path)).read_text("utf-8")
        if not self.context.proxy:
            return LoadingPage.fetch(url)
        while True:
            proxy = http.client.HTTPConnection(urlsplit(self.context.proxy).netloc, timeout=5)
            proxy.request("GET", url, headers={"Proxy-Authorization": self.context.shown} if self.context.shown else {})
            answer = proxy.getresponse()
            body = answer.read().decode("utf-8", "replace")
            proxy.close()
            if answer.status != 407 or self.context.shown or not self.answers_proxies:
                return answer.status, answer.headers.get_content_type(), body
            self.context.shown = asyncio.run_coroutine_threadsafe(self.ask_secret(url), self.browser.loop).result(5)

    async def ask_secret(self, url: str) -> str:
        self.secret = self.browser.loop.create_future()
        asks = {"source": "Proxy", "origin": self.context.proxy, "scheme": "basic", "realm": "x"}
        self.send({"method": "Fetch.authRequired", "params": {"requestId": "auth", "request": {"url": url}, "authChallenge": asks}})
        said = await self.secret
        return "Basic " + base64.b64encode(f"{said.get('username')}:{said.get('password')}".encode()).decode()

    def words(self, number: int, word: str, values: list[Any]) -> None:
        value: Any = None
        if word == "text":  # so many letters
            value = "x" * values[0]
        elif word == "say":  # one line in the console
            self.console(values[0])
        elif word == "flood":  # many lines of this size, then the answer
            for _ in range(values[0]):
                self.console("y" * values[1])
        elif word in ("window", "worker", "iframe"):
            self.browser.child(self, "page" if word == "window" else word, values[0])
        elif word == "silence":  # no answer, ever
            return
        elif word == "crash":  # of this page alone
            self.target.crashed = True
            self.send({"method": "Inspector.targetCrashed", "params": {}})
            return
        elif word == "exit":  # of the whole browser, with its last words
            print(values[1], file=sys.stderr, flush=True)
            os._exit(values[0])
        else:
            raise ValueError(word)
        self.send({"id": number, "result": {"result": {"type": "string", "value": value}}})

    def console(self, text: str) -> None:
        self.send({"method": "Runtime.consoleAPICalled", "params": {"type": "log", "args": [{"type": "string", "value": text}]}})


class FlatPage(FakePage, Page):
    """A page that answers at once."""


class FlatLoadingPage(FakePage, LoadingPage):
    """A page that really loads over HTTP, or from a file."""

    html = ""

    async def ask(self, url: str, kind: str) -> tuple[int, str]:
        status, text = await super().ask(url, kind)
        if kind == "Document" and url.startswith("file:"):
            self.html = text
        elif kind == "Script" and url.startswith("file:") and 'type="module"' in self.html:
            said = f"Access to script at '{url}' from origin 'null' has been blocked by CORS policy"
            self.event("Log.entryAdded", entry={"source": "javascript", "level": "error", "text": said, "url": self.url})
            return 1, ""
        return status, text


class Browser:
    """All targets and sessions of one connection. `write` sends one message."""

    def __init__(self, write: Callable[[bytes], None]) -> None:
        self.write = write
        self.log = Path(os.environ["FAKE_CDP_LOG"]) if os.environ.get("FAKE_CDP_LOG") else None
        self.targets = {"T0": Target("T0", "page", "about:blank")}  # a browser opens one by itself
        self.sessions: dict[str, FakePage] = {}
        self.wants_children: dict[str, Any] = {}
        self.spaces = {"usual": Context()}
        self.contexts = 0
        self.count = 0
        self.loop = asyncio.get_running_loop()
        self.begun: set[asyncio.Future[Any]] = set()

    def begin(self, work: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.ensure_future(work)
        self.begun.add(task)
        task.add_done_callback(self.begun.discard)

    def say(self, message: dict[str, Any]) -> None:
        self.write(json.dumps(message).encode())

    def hear(self, raw: bytes) -> None:
        said = json.loads(raw)
        session = said.get("sessionId", "")
        if session in self.sessions:
            self.sessions[session].take(said)
            return
        if session:
            self.say({"id": said["id"], "error": {"code": -32001, "message": "Session with given id not found."}})
            return
        try:
            result = self.answer(said["method"], said.get("params", {}))
        except LookupError as exc:
            self.say({"id": said["id"], "error": {"code": -32000, "message": str(exc.args[0])}})
            return
        self.say({"id": said["id"], "result": result})

    def answer(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """The orders to the browser itself."""
        if method == "Browser.getVersion":
            return {"protocolVersion": "1.3", "product": "HeadlessChrome/159.0.0.0", "userAgent": "Fake"}
        if method == "Target.createBrowserContext":
            self.contexts += 1
            self.spaces[f"C{self.contexts}"] = Context(params.get("proxyServer", ""), params.get("proxyBypassList", ""))
            return {"browserContextId": f"C{self.contexts}"}
        if method == "Target.disposeBrowserContext":
            if self.spaces.pop(params["browserContextId"], None) is None:
                raise LookupError("Failed to find context with id")
            for target in [t for t in self.targets.values() if t.context == params["browserContextId"]]:
                self.close(target)
        elif method == "Target.createTarget":
            return {"targetId": self.open("page", params["url"], params.get("browserContextId", "usual")).id}
        elif method == "Target.attachToTarget":
            return {"sessionId": self.attach(self.find(params["targetId"]), "").session}
        elif method == "Target.closeTarget":
            self.close(self.find(params["targetId"]))
            return {"success": True}
        elif method == "Target.detachFromTarget":
            self.detach(params["sessionId"])
        elif method == "Browser.setDownloadBehavior":
            if params["browserContextId"] not in self.spaces:
                raise LookupError("Failed to find browser context for id")
        elif method == "Target.setAutoAttach":
            self.wants_children = params if params["autoAttach"] else {}
            for target in [t for t in self.targets.values() if t.kind == "page" and not t.closed] if self.wants_children else ():
                self.attach(target, "")
        elif method == "Fake.state":
            return {"pid": os.getpid(), "arguments": sys.argv[1:], "targets": [asdict(t) for t in self.targets.values()],
                    "contexts": {name: asdict(context) for name, context in self.spaces.items()}}  # fmt: skip
        else:
            raise LookupError(f"'{method}' wasn't found")
        return {}

    def find(self, number: str) -> Target:
        if number not in self.targets or self.targets[number].closed:
            raise LookupError("No target with given id found")
        return self.targets[number]

    def open(self, kind: str, url: str, context: str, opener: str = "", parent: FakePage | None = None) -> Target:
        self.count += 1
        target = self.targets[f"T{self.count}"] = Target(f"T{self.count}", kind, url, context, opener)
        wanted = self.wants_children if parent is None else parent.wants_children
        if wanted:
            target.held = bool(wanted.get("waitForDebuggerOnStart"))
            self.attach(target, parent.session if parent else "")
        if not target.held:
            self.let_go(target, first=True)
        return target

    def child(self, page: FakePage, kind: str, url: str) -> None:
        """A window belongs to the browser, everything else to the page that started it."""
        opener = page.target.id if kind == "page" else ""
        self.open(kind, url, page.target.context, opener, None if kind == "page" else page)

    def attach(self, target: Target, parent: str) -> FakePage:
        self.count += 1
        sort = FlatLoadingPage if os.environ.get("FAKE_CDP_LOADS") else FlatPage
        page = self.sessions[f"S{self.count}"] = sort(self, f"S{self.count}", target, parent)
        facts = {"targetId": target.id, "type": target.kind, "url": target.url, "title": "", "attached": True, "browserContextId": target.context}
        if target.opener:
            facts["openerId"] = target.opener
        event = {"sessionId": page.session, "targetInfo": facts, "waitingForDebugger": target.held}
        self.tell(parent, "Target.attachedToTarget", event)
        return page

    def let_go(self, target: Target, *, first: bool = False) -> None:
        if not (target.held or first) or target.closed:
            return
        target.held = False
        if target.url == "about:blank":
            return
        checker = next((s for s in self.sessions.values() if s.target is target and s.stops_requests), None)
        if checker:
            checker.stopped = target.url
            checker.send({"method": "Fetch.requestPaused", "params": {"requestId": "start", "request": {"url": target.url}}})
        else:
            target.got_out.append(target.url)

    def close(self, target: Target) -> None:
        target.closed = True
        for session in [s for s, page in self.sessions.items() if page.target is target]:
            self.detach(session)

    def detach(self, session: str) -> None:
        page = self.sessions.pop(session)
        self.tell(page.parent, "Target.detachedFromTarget", {"sessionId": session, "targetId": page.target.id})
        self.let_go(page.target)

    def tell(self, session: str, method: str, params: dict[str, Any]) -> None:
        if not session or session in self.sessions:
            self.say({"method": method, "params": params} | ({"sessionId": session} if session else {}))


# ---------------------------------------------------------------- the ways in


def over_pipes(read: int, write: int) -> None:
    out = os.fdopen(write, "wb")

    def say(data: bytes) -> None:
        out.write(data + b"\0")
        out.flush()

    async def serve() -> None:
        loop, browser, ended = asyncio.get_running_loop(), Browser(say), asyncio.Event()

        def listen() -> None:
            rest = b""
            while block := os.read(read, 2**16):
                *whole, rest = (rest + block).split(b"\0") if b"\0" in block else (rest + block,)
                for raw in whole:
                    loop.call_soon_threadsafe(browser.hear, raw)
            loop.call_soon_threadsafe(ended.set)

        threading.Thread(target=listen, daemon=True).start()
        await ended.wait()

    asyncio.run(serve())


def _frames(data: bytes) -> bytes:
    """One message as a server sends it: a long one in fragments, with a ping between them, which is allowed."""
    parts = [data[at : at + _FRAGMENT] for at in range(0, len(data), _FRAGMENT)] or [b""]
    out = []
    for number, part in enumerate(parts):
        first = (0x80 if number == len(parts) - 1 else 0) | (0 if number else 1)
        size = len(part)
        long = bytes([size]) if size < 126 else b"\x7e" + size.to_bytes(2, "big") if size < 2**16 else b"\x7f" + size.to_bytes(8, "big")
        out.append(bytes([first]) + long + part)
        if number == 0 and len(parts) > 1:
            out.append(b"\x89\x02hi")
    return b"".join(out)


async def over_websocket(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    await reader.readuntil(b"\r\n\r\n")
    writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
    browser = Browser(lambda data: writer.write(_frames(data)))
    try:
        while True:
            first, size = await reader.readexactly(2)
            size &= 0x7F
            if size > 125:
                size = int.from_bytes(await reader.readexactly(2 if size == 126 else 8), "big")
            mask, data = await reader.readexactly(4), await reader.readexactly(size)
            pattern = (mask * (size // 4 + 1))[:size]
            data = (int.from_bytes(data, "little") ^ int.from_bytes(pattern, "little")).to_bytes(size, "little")
            if first & 0x0F == 8:
                break
            if first & 0x0F == 1:
                browser.hear(data)
            await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    writer.close()


async def listen_on(options: dict[str, str]) -> None:
    if file := options.get("--unix-socket"):
        server = await asyncio.start_unix_server(over_websocket, file)
    else:
        server = await asyncio.start_server(over_websocket, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        draft = Path(options["--user-data-dir"]) / "draft"
        draft.write_text(f"{port}\n/devtools/browser/fake\n")
        draft.replace(draft.with_name("DevToolsActivePort"))
    async with server:
        await server.serve_forever()


def main() -> None:
    options = dict(argument.partition("=")[::2] for argument in sys.argv[1:])
    if handles := options.get("--remote-debugging-io-pipes"):
        import msvcrt

        read, write = (int(handle) for handle in handles.split(","))
        over_pipes(msvcrt.open_osfhandle(read, os.O_RDONLY | os.O_BINARY), msvcrt.open_osfhandle(write, os.O_BINARY))
    elif "--remote-debugging-pipe" in options:
        over_pipes(3, 4)
    else:
        asyncio.run(listen_on(options))


if __name__ == "__main__":
    main()
