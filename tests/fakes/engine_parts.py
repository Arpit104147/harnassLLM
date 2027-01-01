"""The stand-in of `cdp_flat.py` with what the shared tests of all engines ask besides, for `test_engine_contract.py`.

It is started in the same ways. It loads pages over HTTP, through the proxy of their space if there is one, and runs no
script. What the script of a page of `benchmarks/browser` does is written here once more in Python, as far as a test looks
at it, and of JavaScript it reads only the few lines that the tests send. So it tries the tests, and proves nothing about a
browser.
"""

from __future__ import annotations

import asyncio
import base64
import http.client
import os
import re
import socket
import struct
import sys
import threading
import time
import traceback
import zlib
from collections.abc import Callable, Coroutine
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit
from urllib.request import url2pathname

import cdp_flat
from bs4 import BeautifulSoup, Tag
from gate_pages import masked_frame

_LINK = 'document.querySelector("{}")'
_BOX = "(() => { const r = document.querySelector("
_JPEG = b"\xff\xd8\xff\xe0"


def png(width: int, height: int, colour: Callable[[int], tuple[int, int, int]], spot: bool = False) -> bytes:
    """A picture whose rows each have one colour, and one dark row in the middle as a `spot`."""
    rows = b"".join(b"\0" + bytes((20, 30, 40) if spot and row == height // 2 else colour(row)) * width for row in range(height))

    def part(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", head) + part(b"IDAT", zlib.compress(rows)) + part(b"IEND", b"")


def begun(work: Coroutine[Any, Any, None]) -> asyncio.Future[None]:
    """Begin something. A mistake in here ends the stand-in with its words, so that no test waits for what never comes."""

    def look(done: asyncio.Future[None]) -> None:
        if not done.cancelled() and (wrong := done.exception()):
            traceback.print_exception(wrong)
            sys.stderr.flush()
            os._exit(70)

    job = asyncio.ensure_future(work)
    job.add_done_callback(look)
    return job


# ---------------------------------------------------------------------------------------- what the pages do


class Document:
    """A page that is shown: its elements, and a place for each of them."""

    canvas: dict[str, tuple[int, int, int, int]] = {}

    def __init__(self, page: EnginePage, url: str, html: str) -> None:
        self.page, self.url, self.soup = page, url, BeautifulSoup(html, "html.parser")
        self.title = self.soup.title.text if self.soup.title else ""
        self.values: dict[str, str] = {}
        self.names: dict[str, Any] = {}  # what scripts have made, by its name
        self.began, self.scrolled, self.focus, self.caret = time.monotonic(), 0, "", 0
        places = [e for e in self.soup.find_all(True) if e.get("id") or e.name in ("h1", "a")]
        self.boxes = {id(e): (20, 10 + 25 * number, 120, 20) for number, e in enumerate(places)}
        for name, box in ({"h1": (32, 60, 640, 48), "#two": (0, 780, 800, 780)} | self.canvas).items():
            if found := self.soup.select_one(name):
                self.boxes[id(found)] = box

    def find(self, element: str) -> Tag:
        return self.soup.select(element)[0]

    def write(self, element: str, text: str) -> None:
        self.find(element).string = text

    def at(self, x: float, y: float) -> Tag | None:
        """The element at this point, the last one if several lie there."""
        y += self.scrolled
        hit = [n for n, (left, top, width, height) in self.boxes.items() if left <= x < left + width and top <= y < top + height]
        return next((e for e in self.soup.find_all(True) if hit and id(e) == hit[-1]), None)

    def moved(self, x: float, y: float, held: bool) -> None: ...

    def pressed(self, x: float, y: float) -> None: ...

    def released(self) -> None: ...

    def typed(self, key: str, text: str) -> None:
        if self.focus and text:
            self.insert("\n" if text == "\r" else text)

    def insert(self, text: str) -> None:
        now = self.values.get(self.focus, "")
        self.values[self.focus] = now[: self.caret] + text + now[self.caret :]
        self.caret += len(text)

    def clicked(self, element: Tag) -> None:
        name = element.get("id", "")
        if element.name in ("input", "textarea"):
            self.focus, self.caret = name, len(self.values.get(name, ""))
        if element.name == "a":
            self.page.follow(urljoin(self.url, element["href"]), download=element.has_attr("download"))

    def frames(self) -> int:
        return int((time.monotonic() - self.began) * 60)

    def paint(self, row: int) -> tuple[int, int, int]:
        return 255, 255, 255


class Form(Document):
    sent = 0

    def typed(self, key: str, text: str) -> None:
        if self.focus == "note":
            self.names["keys"] = [*self.names.get("keys", []), key]
            self.write("#keys", " ".join(self.names["keys"]))
        if key == "ArrowLeft":
            self.caret -= 1
        elif key == "Enter" and self.focus == "name":
            self.clicked(self.find("#send"))
        else:
            super().typed(key, text)

    def clicked(self, element: Tag) -> None:
        super().clicked(element)
        name = element.get("id", "")
        if name in ("gift", "green"):
            self.names[name] = True
        elif name == "send" and self.values.get("name"):
            self.sent += 1
            kept = {"name": "", "secret": "", "count": "1", "note": ""} | {k: v for k, v in self.values.items() if k != "size"}
            kept |= ({"gift": "on"} if self.names.get("gift") else {}) | {"kind": "green" if self.names.get("green") else "black"}
            kept["size"] = self.values.get("size", "s")
            self.write("#said", f"Order {self.sent}: " + ", ".join(f"{k}={v}" for k, v in kept.items()))


class Menu(Document):
    def moved(self, x: float, y: float, held: bool) -> None:
        if (under := self.at(x, y)) is not None and under.get("id") in ("menu", "tea", "cups"):
            self.names["open"] = True
            self.write("#over", "The pointer came to the menu.")

    def clicked(self, element: Tag) -> None:
        if self.names.get("open") and element.name == "li":
            self.write("#said", f"Chosen: {element.text}")


class Game(Document):
    canvas = {"#board": (0, 0, 640, 400)}
    place, grip = (400.0, 250.0), None

    def pressed(self, x: float, y: float) -> None:
        if all(0 < at - side < 60 for at, side in zip((x, y), self.place, strict=True)):
            self.grip = x - self.place[0], y - self.place[1]

    def moved(self, x: float, y: float, held: bool) -> None:
        if self.grip and held:
            self.place = x - self.grip[0], y - self.grip[1]

    def released(self) -> None:
        self.grip = None


class Scene(Document):
    canvas = {"#scene": (0, 0, 800, 500)}

    def __init__(self, *what: Any) -> None:
        super().__init__(*what)
        self.write("#said", "The cubes turn.")


class Header(Document):
    def paint(self, row: int) -> tuple[int, int, int]:
        return (0x11, 0x22, 0x33) if row < 64 else (0xEE, 0xEE, 0xFF) if row >= 780 else (255, 255, 255)


class Dialogs(Document):
    def clicked(self, element: Tag) -> None:
        kind, message = {
            "tell": ("alert", "The tea is ready."), "ask": ("confirm", "Delete the order?"), "name": ("prompt", "What is your name?"),
        }[element["id"]]  # fmt: skip
        self.page.ask_user(kind, message, lambda answer: self.write("#said", self.reply(kind, answer)))

    @staticmethod
    def reply(kind: str, answer: dict[str, Any]) -> str:
        if kind == "prompt":
            return f"The name is {answer.get('promptText', '') if answer['accept'] else None}."
        return "Told." if kind == "alert" else "Yes, delete it." if answer["accept"] else "No, keep it."


class Tools(Document):
    def __init__(self, *what: Any) -> None:
        super().__init__(*what)
        self.names["secret"] = "of the page"


class Socket(Document):
    """Says what the page would have said, and really opens a connection to see that somebody is there."""

    def __init__(self, *what: Any) -> None:
        super().__init__(*what)
        port = int(parse_qs(urlsplit(self.url).query)["port"][0])
        socket.create_connection(("127.0.0.1", port), timeout=5).close()
        self.write("#said", "openecho: hello")

    def clicked(self, element: Tag) -> None:
        if element.get("id") == "send":
            self.write("#said", self.find("#said").text + "echo: again")


DOCUMENTS: dict[str, type[Document]] = {
    "Order tea": Form, "Hover menu": Menu, "Canvas game": Game, "WebGL scene": Scene, "Fixed header": Header, "Dialogs": Dialogs,
    "Files and worlds": Tools, "WebSocket": Socket,
}  # fmt: skip


# ---------------------------------------------------------------------------------------- one page


class EnginePage(cdp_flat.FlatLoadingPage):
    browser: Browser

    def __init__(self, *what: Any) -> None:
        super().__init__(*what)
        self.shown = Document(self, "about:blank", "")
        self.entries: list[dict[str, Any]] = [{"id": 1, "url": "about:blank", "title": ""}]
        self.at = 0
        self.holds = self.hangs = self.casts = False
        self.view = (1280, 720)
        self.early = ""
        self.dialog: tuple[int, Callable[[dict[str, Any]], None]] | None = None
        self.asks: asyncio.Future[dict[str, Any]] | None = None  # for the name and the secret of the proxy
        self.auth = False
        self.worlds: dict[int, dict[str, Any]] = {}

    # ------------------------------------------------------------ requests

    def send(self, message: dict[str, Any]) -> None:
        if message.get("method") == "Fetch.requestPaused" and not self.holds:  # they wait only after Fetch.enable
            asyncio.get_running_loop().call_soon(self._let_go, message["params"]["requestId"])
            return
        super().send(message)

    def _let_go(self, job: str) -> None:
        if (answer := self.decided.pop(job, None)) and not answer.done():
            answer.set_result(True)

    def fetch(self, url: str, body: str | None = None) -> tuple[int, str, str]:  # type: ignore[override]
        """Get a file or an address, and what it leads to. Status 407 comes back to whoever can answer it."""
        parts = urlsplit(url)
        if parts.scheme == "file":
            return 200, "text/html", Path(url2pathname(parts.path)).read_text("utf-8")
        if parts.hostname not in ("127.0.0.1", "localhost", "::1") and not self.browser.proxy_of(self.target.context):
            raise OSError("names lead nowhere")
        proxy = self.browser.proxy_of(self.target.context)
        line = http.client.HTTPConnection(*(proxy or (parts.hostname, parts.port or 80)), timeout=5)
        place = f"{parts.path or '/'}{'?' + parts.query if parts.query else ''}"
        heads = self.browser.secret_of(self.target.context) | {"Host": parts.netloc}
        line.request("POST" if body else "GET", url if proxy else place, body, heads)
        answer = line.getresponse()
        text = answer.read().decode("utf-8", "replace")
        if answer.status in (302, 307):
            return self.fetch(urljoin(url, answer.headers["Location"]))
        if answer.status == 200:
            self.came_from = url
        return answer.status, answer.headers.get_content_type(), text

    async def ask(self, url: str, kind: str) -> tuple[int, str]:
        status, body = await super().ask(url, kind)
        if status == 407 and self.auth:
            self.asks = asyncio.get_running_loop().create_future()
            origin = "http://{}:{}".format(*self.browser.proxy_of(self.target.context))
            challenge = {"source": "Proxy", "origin": origin, "scheme": "basic", "realm": "x"}
            self.event("Fetch.authRequired", requestId="auth", request={"url": url}, resourceType=kind, authChallenge=challenge)
            said = await self.asks
            if said["response"] == "ProvideCredentials":
                shown = base64.b64encode(f"{said['username']}:{said['password']}".encode()).decode()
                self.browser.secrets[self.target.context] = {"Proxy-Authorization": f"Basic {shown}"}
                return await super().ask(url, kind)
        return status, body

    def follow(self, url: str, *, download: bool) -> None:
        self.job = begun(self._download(url) if download else self.load(0, url))

    async def _download(self, url: str) -> None:
        await self.ask(url, "Document")
        for state in self.browser.downloads.get(self.target.context, ()):
            self.browser.tell("", "Browser.downloadProgress", {"guid": "1", "state": state})

    async def load(self, call: int, url: str, entry: int | None = None) -> None:
        self.came_from = url
        status, html = await self.ask(url, "Document")
        if status in (0, 1):
            self.send({"id": call, "result": {"frameId": "1", "errorText": "net::ERR_CONNECTION_REFUSED" if status else "net::ERR_BLOCKED_BY_CLIENT"}})
            return
        title = re.search(r"<title>(.*?)</title>", html)
        sort = DOCUMENTS.get(title[1] if title else "", Document)
        self.url = self.target.url = self.came_from
        self.shown, self.hangs = await asyncio.to_thread(sort, self, self.url, html), False
        self.shown.names["early"] = self.early != ""
        if call:
            self.send({"id": call, "result": {"frameId": "1"}})
        for element in self.shown.soup.select("script[src], link[href], img[src]"):
            place, kind = (element.get("src") or element["href"]), {"script": "Script", "link": "Stylesheet", "img": "Image"}[element.name]
            if not place.startswith("data:"):
                answered, _ = await self.ask(urljoin(self.url, place), kind)
                if place == "errors.js" and answered == 200:
                    self._mistake("ReferenceError: pricse is not defined", urljoin(self.url, place), 4)
        if self.shown.title == "A page with mistakes":
            await self._mistakes(html)
        if "tries({" in html:
            await self.try_all(html)
        if entry is None:
            self.entries[self.at + 1 :] = [{"id": len(self.entries) + 1, "url": self.url, "title": self.shown.title}]
        self.at = len(self.entries) - 1 if entry is None else entry
        self.event("Page.loadEventFired")
        if self.shown.title == "A page that hangs":
            asyncio.get_running_loop().call_later(0.3, self.__setattr__, "hangs", True)

    def _mistake(self, words: str, url: str, line: int) -> None:
        details = {"text": "Uncaught", "url": url, "lineNumber": line, "exception": {"description": f"{words}\n    at {url}"}}
        self.event("Runtime.exceptionThrown", exceptionDetails=details)

    async def _mistakes(self, html: str) -> None:
        """What the page with mistakes prints and throws."""
        lines = html.splitlines()
        place = {"url": self.url, "lineNumber": next(n for n, line in enumerate(lines) if "console.error(" in line)}
        for kind, words in (("error", ["no price for", "tea"]), ("warning", ["the price is old"])):
            values = [{"type": "string", "value": word} for word in words]
            self.event("Runtime.consoleAPICalled", type=kind, args=values, stackTrace={"callFrames": [place]})
        await self.ask(urljoin(self.url, "missing.json"), "Fetch")
        self._mistake("Error: nobody waited for this", self.url, 0)
        self._mistake("TypeError: the shop is closed", self.url, next(n for n, line in enumerate(lines) if "throw new TypeError" in line))

    # ------------------------------------------------------------ the pages that try to get past the gate

    async def try_all(self, html: str) -> None:
        """Ask for every address that stands in one of the pages of `gate_pages.py`, and in the workers that it starts."""
        said: dict[str, str] = {}
        code = html.rpartition("<script>")[2]
        for worker in re.findall(r'"(/(?:worker|shared|service)\.js)"', code):
            code += await asyncio.to_thread(lambda worker=worker: self.fetch(urljoin(self.url, worker))[2])
        for address in dict.fromkeys(re.findall(r'"((?:https?|wss?|file):[^"]+|/away[^"]*)"', code)):
            said[address] = "reached" if await self._reaches(urljoin(self.url, address)) else "kept out"
        if "own: " in code:  # the page that is opened from a file, which names what each address is for
            said = {name: said[address] for name, address in re.findall(r'(\w+): \(\) => loads\("\w+", "([^"]+)"\)', code)}
        self.shown.names["said"], self.shown.title = said, "done"

    async def _reaches(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.scheme == "file":
            return self.url.startswith("file:") and (await self.ask(url, "Script"))[0] == 200
        host = {"2130706433": "127.0.0.1", "0x7f.1": "127.0.0.1"}.get(parts.hostname or "", parts.hostname or "")
        if parts.scheme == "http":
            with suppress(OSError):
                shown = url.replace(parts.hostname or "", host) if host != parts.hostname else url
                return (await asyncio.to_thread(self.fetch, shown))[0] not in (403, 407, 502)
            return False
        line = await asyncio.to_thread(self._tunnel, host, parts.port or (443 if parts.scheme in ("https", "wss") else 80))
        return line is not None

    def _tunnel(self, host: str, port: int) -> socket.socket | None:
        """A connection through the proxy, as a WebSocket takes it. None if the proxy does not open it."""
        proxy = self.browser.proxy_of(self.target.context)
        if proxy is None:
            return None
        place = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        heads = "".join(f"{name}: {value}\r\n" for name, value in self.browser.secret_of(self.target.context).items())
        with suppress(OSError):
            line = socket.create_connection(proxy, timeout=5)
            line.sendall(f"CONNECT {place} HTTP/1.1\r\nHost: {place}\r\n{heads}\r\n".encode())
            return line if b" 200 " in line.recv(100) else None
        return None

    def _keep_live(self, code: str) -> None:
        """The WebSocket or the stream of events that a page keeps open, and what has come over it."""
        names, heard = self.shown.names, []
        if "EventSource" in code:
            names["news"] = heard
            line, head = socket.create_connection(self.browser.proxy_of(self.target.context) or ("", 0), timeout=30), "HTTP/1.1"  # type: ignore[arg-type]
            shown = "".join(f"{name}: {value}\r\n" for name, value in self.browser.secret_of(self.target.context).items())
            line.sendall(f"GET {urljoin(self.url, '/events')} {head}\r\nHost: x\r\n{shown}\r\n".encode())
        else:
            names["live"] = heard
            place = urlsplit(re.findall(r"'(ws:[^']+)'", code)[0])
            line = self._tunnel(place.hostname or "", place.port or 80)  # type: ignore[assignment]
            line.sendall(b"GET /live HTTP/1.1\r\nUpgrade: websocket\r\nSec-WebSocket-Key: a\r\n\r\n")
            names["line"] = line

        def listen() -> None:
            line.settimeout(None)
            with suppress(OSError):
                while block := line.recv(4096):  # a few short words, each in a block of its own or with its head before it
                    words = re.findall(rb"data: (\w+)", block) if "EventSource" in code else re.findall(rb"\x81[\x00-\x7d](\w+)", block)
                    heard.extend(word.decode() for word in words)

        threading.Thread(target=listen, daemon=True).start()

    # ------------------------------------------------------------ orders

    def take(self, said: dict[str, Any]) -> None:
        method, number, params = said["method"], said["id"], said.get("params", {})
        if self.target.crashed and method != "Page.navigate":
            return
        if self.hangs and method not in ("Debugger.pause", "Page.navigate"):
            return
        if method == "Page.navigate":
            self.target.crashed = self.hangs = False
            self.job = begun(self.load(number, params["url"]))
        elif method == "Fetch.continueWithAuth" and self.asks:
            self.asks.set_result(params["authChallengeResponse"])
            self.send({"id": number, "result": {}})
        elif own := getattr(self, "_" + method.replace(".", "_"), None):
            result = own(number, params)
            if result is not None:
                self.send({"id": number, "result": result})
        else:
            super().take(said)

    def _Fetch_enable(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        self.holds = self.stops_requests = True
        self.auth = bool(params.get("handleAuthRequests"))
        return {}

    def _Page_crash(self, number: int, params: dict[str, Any]) -> None:
        self.target.crashed = True
        self.event("Inspector.targetCrashed")

    def _Page_reload(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        self.job = begun(self.load(0, self.url, self.at))
        return {}

    def _Page_getNavigationHistory(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        return {"currentIndex": self.at, "entries": self.entries}

    def _Page_navigateToHistoryEntry(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        entry = next(n for n, entry in enumerate(self.entries) if entry["id"] == params["entryId"])
        self.job = begun(self.load(0, self.entries[entry]["url"], entry))
        return {}

    def _Page_addScriptToEvaluateOnNewDocument(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        self.early = params["source"]
        return {"identifier": "1"}

    def _Page_getFrameTree(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        return {"frameTree": {"frame": {"id": "1", "url": self.url}}}

    def _Page_createIsolatedWorld(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        self.worlds[7] = {}
        return {"executionContextId": 7}

    def _Page_handleJavaScriptDialog(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        assert self.dialog
        (call, reply), self.dialog = self.dialog, None
        reply(params)
        self.event("Page.javascriptDialogClosed", result=params["accept"])
        self.send({"id": call, "result": {"result": {"type": "undefined"}}})
        return {}

    def ask_user(self, kind: str, message: str, reply: Callable[[dict[str, Any]], None]) -> None:
        self.dialog = (self.evaluating, reply)
        self.event("Page.javascriptDialogOpening", type=kind, message=message, url=self.url)

    def _Page_captureScreenshot(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        clip = params.get("clip", {"x": 0, "y": self.shown.scrolled, "width": self.view[0], "height": self.view[1]})
        spot = isinstance(self.shown, Game | Scene)
        picture = png(round(clip["width"]), round(clip["height"]), lambda row: self.shown.paint(row + round(clip["y"])), spot)
        return {"data": base64.b64encode(picture).decode()}

    def _Page_startScreencast(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        self._frame()
        return {}

    def _Page_screencastFrameAck(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        self._frame()
        return {}

    def _frame(self) -> None:
        self.event("Page.screencastFrame", data=base64.b64encode(_JPEG).decode(), metadata={}, sessionId=1)

    def _Emulation_setDeviceMetricsOverride(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        self.view = params["width"], params["height"]
        return {}

    def _DOM_setFileInputFiles(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        file = Path(params["files"][0])
        self.shown.write("#read", f"{file.name}: {file.read_text('utf-8')}")
        return {}

    def _Debugger_pause(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        self.event("Debugger.paused", reason="other", callFrames=[{"functionName": "countForEver"}])
        return {}

    def _Accessibility_getFullAXTree(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        roles = {"button": "button", "h1": "heading"}
        found = [(roles[e.name], e.get("aria-label") or e.text) for e in self.shown.soup.select("button, h1")]
        return {"nodes": [{"role": {"value": role}, "name": {"value": name}} for role, name in found] + [{"role": {"value": "none"}}]}

    def _Input_dispatchMouseEvent(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        kind, x, y = params["type"], params["x"], params["y"]
        if kind == "mouseWheel":
            self.shown.scrolled += params["deltaY"]
        elif kind == "mouseMoved":
            self.shown.moved(x, y, bool(params.get("buttons")))
        elif kind == "mousePressed":
            self.shown.pressed(x, y)
        else:
            self.shown.released()
            if (under := self.shown.at(x, y)) is not None:
                self.shown.clicked(under)
        return {}

    def _Input_insertText(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        self.shown.insert(params["text"])
        return {}

    def _Input_dispatchKeyEvent(self, number: int, params: dict[str, Any]) -> dict[str, Any]:
        if params["type"] != "keyUp":
            self.shown.typed(params["key"], params["text"])
        return {}

    # ------------------------------------------------------------ the few lines of JavaScript that the tests send

    def _Runtime_evaluate(self, number: int, params: dict[str, Any]) -> dict[str, Any] | None:
        code, self.evaluating = params["expression"], number
        if code == "new Promise(() => {})":
            return None
        if opened := re.match(r"window\.open\('([^']+)'", code):
            self.browser.child(self, "page", urljoin(self.url, opened[1]))
        if (worker := re.search(r"new Worker\('([^']+)'\)", code)) is not None:
            self.job = begun(self._work(number, urljoin(self.url, worker[1])))
            return None
        if code == _LINK.format("#file"):
            return {"result": {"type": "object", "subtype": "node", "objectId": "file"}}
        value = self._value(code, self.worlds.get(params.get("contextId", 0), self.shown.names))
        return None if self.dialog else {"result": {"type": "string", "value": value}}

    async def _work(self, number: int, url: str) -> None:
        """Start a worker, which asks for one address and tells the page what came."""
        place = urljoin(self.url, parse_qs(urlsplit(url).query)["to"][0])
        target = self.browser.open("worker", url, self.target.context, "", self)
        await self.ask(url, "Other")
        worker = next((page for page in self.browser.sessions.values() if page.target is target), self)
        status, _ = await worker.ask(place, "Fetch")
        self.send({"id": number, "result": {"result": {"type": "string", "value": f"{status} basic"}}})

    def _value(self, code: str, names: dict[str, Any]) -> Any:
        shown, kept = self.shown, self.browser.kept.setdefault(self.target.context, {})
        if found := re.fullmatch(r'document\.querySelector\("([^"]+)"\)\.(textContent|value|click\(\))', code):
            element = shown.find(found[1])
            if found[2] == "click()":
                return shown.clicked(element)
            return element.text if found[2] == "textContent" else shown.values.get(element["id"], "")
        if code.startswith(_BOX):
            left, top, width, height = shown.boxes[id(shown.find(code.split('"')[1]))]
            return [left, top - shown.scrolled, width, height]
        if code.startswith("document.cookie = "):
            kept["cookie"], kept["who"] = code.split("'")[1], code.split("'")[5]
            return 0
        if "const list" in code:
            shown.values["size"] = "l"
            return "Large"
        if code.startswith("globalThis.ours"):
            names["ours"] = names["seen"] = 1
            return "yes"
        if code.startswith("typeof window."):
            value = names.get(code.rpartition(".")[2])
            return {str: "string", int: "number"}.get(type(value), "undefined")
        if size := re.fullmatch(r"(.+) (>|>=) (\d+)", code):
            now = self._value(size[1], names)
            return now > int(size[3]) if size[2] == ">" else now >= int(size[3])
        if "new WebSocket(" in code or "new EventSource(" in code:
            return self._keep_live(code)
        if code.startswith("line.send("):
            return names["line"].sendall(masked_frame(code.split("'")[1]))
        if code.startswith("fetch('/more'"):
            return len(self.fetch(urljoin(self.url, "/more"), "x" * 300_000)[2])
        if code.startswith("fetch("):
            return "kept out" if not self._gets(re.findall(r"'([^']+)'", code)[0]) else 200
        known: dict[str, Callable[[], Any]] = {
            "document.title": lambda: shown.title,
            "location.href": lambda: self.url,
            "1": lambda: 1,
            "1 + 1": lambda: 2,
            "document.cookie + ' ' + localStorage.getItem('who')": lambda: f"{kept.get('cookie', '')} {kept.get('who', 'null')}",
            "document.body.dataset.seen": lambda: "yes" if self.worlds.get(7, {}).get("seen") else None,
            "window.early": lambda: names.get("early"),
            "window.said": lambda: names.get("said"),
            "live.join()": lambda: ",".join(names.get("live", [])),
            "news.join()": lambda: ",".join(names.get("news", [])),
            "document.body.innerText": lambda: shown.soup.text,
            "scrollY": lambda: shown.scrolled,
            "[innerWidth, innerHeight]": lambda: list(self.view),
            "matchMedia('(max-width: 480px)').matches": lambda: self.view[0] <= 480,
            'getComputedStyle(document.querySelector("h1")).color': lambda: "rgb(20, 60, 120)",
            'getComputedStyle(document.querySelector("h1")).fontSize': lambda: "32px",
            'getComputedStyle(document.querySelector("#items")).display': lambda: "block" if names.get("open") else "none",
            "game.frames": shown.frames,
            "(window.scene?.frames ?? 0)": shown.frames,
            "scene.colours()": lambda: 12,
            "[Math.round(game.box.x), Math.round(game.box.y), game.grip]": lambda: [*map(round, shown.place), shown.grip],  # type: ignore[attr-defined]
        }
        if code.startswith("document.elementFromPoint("):
            x, y = map(float, re.findall(r"\d+(?:\.\d+)?", code)[:2])
            return shown.at(x, y).name.upper()  # type: ignore[union-attr]
        return known[code]() if code in known else None

    def _gets(self, url: str) -> bool:
        with suppress(OSError):
            return self.fetch(url)[0] == 200
        return False


# ---------------------------------------------------------------------------------------- the browser


class Browser(cdp_flat.Browser):
    def __init__(self, write: Callable[[bytes], None]) -> None:
        super().__init__(write)
        options = dict(word.partition("=")[::2] for word in sys.argv[1:])
        self.proxies = {"": options.get("--proxy-server", "")}
        self.secrets: dict[str, dict[str, str]] = {}
        self.downloads: dict[str, tuple[str, ...]] = {}
        self.kept: dict[str, dict[str, str]] = {}  # cookies and storage of each space

    def proxy_of(self, context: str) -> tuple[str, int] | None:
        address = (self.proxies.get(context) or self.proxies[""]).rpartition("://")[2]
        host, _, port = address.partition(":")
        return (host, int(port)) if port else None

    def secret_of(self, context: str) -> dict[str, str]:
        return self.secrets.get(context, {})

    def answer(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "Browser.setDownloadBehavior":
            self.downloads[params["browserContextId"]] = ("inProgress", "canceled" if params["behavior"] == "deny" else "completed")
            return {}
        if method == "SystemInfo.getInfo":
            return {"gpu": {"devices": []}}
        result = super().answer(method, params)
        if method == "Target.createBrowserContext":
            self.proxies[result["browserContextId"]] = params.get("proxyServer", "")
        return result

    def let_go(self, target: cdp_flat.Target, *, first: bool = False) -> None:
        """A window that may go on loads its page."""
        was_held = target.held
        super().let_go(target, first=first)
        page = next((page for page in self.sessions.values() if page.target is target), None)
        if was_held and target.kind == "page" and target.url != "about:blank" and isinstance(page, EnginePage) and not target.closed:
            page.follow(target.url, download=False)


def main() -> None:
    # The stand-in beside this one makes its pages and its browser by these names
    cdp_flat.FlatLoadingPage, cdp_flat.Browser = EnginePage, Browser  # type: ignore[misc]
    os.environ["FAKE_CDP_LOADS"] = "1"
    cdp_flat.main()


if __name__ == "__main__":
    main()
