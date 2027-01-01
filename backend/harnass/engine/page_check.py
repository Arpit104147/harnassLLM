"""Opens a page the model has built once, in a hidden browser, and writes down what goes wrong there.

A model cannot see its page. It takes a dark screen for a finished game, because nothing told it
otherwise. The model does not control this browser: the app opens the page, waits, clicks once,
presses a few keys and closes it again. The browser has no internet and an empty profile.
"""

from __future__ import annotations

import asyncio
import base64
import mimetypes
import os
import re
import struct
import zlib
from collections import Counter
from collections.abc import AsyncIterator, Coroutine, Iterable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import unquote, urlsplit

from harnass.engine.name_check import NameCheck, is_foreign
from harnass.permissions.protected import is_sensitive_path
from harnass.runtime.browser_gate import only_ports
from harnass.runtime.browser_runtime import BrowserRuntime, Space
from harnass.runtime.browser_runtime import browser_env as browser_env  # for `tools/browser.py`, as long as it asks here
from harnass.runtime.cdp import BrowserError, Tab

#: Set by tests and evals to leave this check out
OFF_ENV = "HARNASS_NO_PAGE_CHECK"
MAX_PAGES = 2
_ALL_SECONDS = 45.0
_SETTLE_SECONDS = 1.2
_ANSWER_SECONDS = 8.0
_EMPTY = ("The canvas is empty", "The page is empty")
_MAX_SAID = 6
_SAMPLES = 6  # how often a page that hangs is stopped to see where it is
_LEAVES_SECONDS = 3.0  # one slow function alone can take a second
_TEMPLATE_RE = re.compile(r"\{\{|\{%|<%|%PUBLIC_URL%|<\?php|\$\{")
# With the address, if it is a plain text
_REQUEST_RE = re.compile(
    r"""\b(?:fetch|axios(?:\.\w+)?|new\s+(?:WebSocket|EventSource|XMLHttpRequest))\s*\(\s*(?:["'`]([^"'`$]+)["'`]\s*[,)])?"""
)
# A page works without these, it only looks different
_ONLY_LOOKS = frozenset({"Image", "Font", "Stylesheet", "Media", "Other"})
_KEYS = (("Enter", "Enter", 13), (" ", "Space", 32), ("w", "KeyW", 87), ("ArrowRight", "ArrowRight", 39))
_START_BUTTON = """(() => {
  for (const b of document.querySelectorAll("button, [role=button], input[type=button], a")) {
    const r = b.getBoundingClientRect(), text = b.innerText || b.value || "";
    if (r.width && r.height && /\\b(start|play|begin|new game|go)\\b/i.test(text) && !b.getAttribute("href")?.startsWith("http"))
      return [r.left + r.width / 2, r.top + r.height / 2];
  }
  return null;
})()"""
_ONLY_THE_CANVAS = """(() => {
  const area = (r) => r.width * r.height;
  const all = [...document.querySelectorAll("canvas")].map((c) => [c, c.getBoundingClientRect()]);
  const big = all.filter(([, r]) => area(r) > innerWidth * innerHeight * 0.2).sort((a, b) => area(b[1]) - area(a[1]))[0];
  if (!big) return null;
  const keep = new Set();
  for (let n = big[0]; n; n = n.parentElement) keep.add(n);
  for (const n of document.querySelectorAll("body *")) if (!keep.has(n)) n.style.setProperty("visibility", "hidden", "important");
  const r = big[1], x = Math.max(0, r.left), y = Math.max(0, r.top);
  return [x, y, Math.min(innerWidth, r.right) - x, Math.min(innerHeight, r.bottom) - y];
})()"""


class PageReport(NamedTuple):
    page: str
    mistakes: list[str]

    @property
    def good(self) -> bool:
        return not self.mistakes

    @property
    def sure(self) -> bool:
        """An empty page can also wait for something that the app did not do."""
        return not all(line.startswith(_EMPTY) for line in self.mistakes)

    @property
    def for_user(self) -> str:
        if self.good:
            return f"Opened {self.page}: it runs without a mistake"
        count = len(self.mistakes)
        return f"Opened {self.page}: {count} {'mistake' if count == 1 else 'mistakes'}"

    @property
    def for_model(self) -> str:
        said = "\n".join(f"- {line}" for line in self.mistakes)
        return (
            f"The app opened {self.page} in a browser, without internet. This went wrong:\n{said}\n\n"
            "Read the lines named here and repair the cause. The app opens the page again when you are finished."
        )


def _asks_a_server(check: NameCheck, page: str) -> bool:
    """Return whether a page gets something from a program that runs behind it, which is not there now."""
    code = [s.text for s in check.pages[page].scripts] + [check.text(n) for n in check.used_by(page)]
    for text in code:
        for found in _REQUEST_RE.finditer(text):
            if not found[1] or check.find(page, found[1]) is None:
                return True
    return False


def _is_extension(root: Path, page: str) -> bool:
    places = {root, (root / page).parent}
    return any((p / "manifest.json").is_file() and "manifest_version" in (p / "manifest.json").read_text("utf-8", "replace") for p in places)


def pages_to_open(check: NameCheck, changed: Iterable[str]) -> list[str]:
    """Return the pages that these changes belong to and that a browser can open without a server program."""
    if check.builds:
        return []
    names = set(changed)
    found = []
    for name, page in check.pages.items():
        text = re.sub(r"(?s)<script.*?</script>", "", check.text(name))
        if _TEMPLATE_RE.search(text) or not text.strip():
            continue
        if any(is_foreign(s.src) or s.src.startswith("/") for s in page.scripts if s.src):
            continue  # needs the internet or a server, so mistakes here would say nothing
        if re.search(r"""\bfrom\s*["'](?:https?:)?//""", "".join(s.text for s in page.scripts)):
            continue
        if "//" in page.import_map or not names & ({name} | check.used_by(name)):
            continue
        if not _asks_a_server(check, name) and not _is_extension(check.root, name):
            found.append(name)
    return sorted(found, key=lambda n: (n.count("/"), Path(n).name != "index.html", n))[:MAX_PAGES]


async def look(root: Path, page: str, browsers: BrowserRuntime | None) -> PageReport | None:
    """Open the page and return what went wrong, or nothing if there is no browser, if it does not work, or if nobody can say."""
    if browsers is None or os.environ.get(OFF_ENV) or not browsers.available():
        return None
    try:
        said = await asyncio.wait_for(_look(root.resolve(), page, browsers), _ALL_SECONDS)
    except (BrowserError, TimeoutError, OSError, ValueError, KeyError):
        return None
    return None if said is None else PageReport(page, said)


async def _look(root: Path, page: str, browsers: BrowserRuntime) -> list[str] | None:
    ports: set[int] = set()
    async with browsers.space(f"the check of {page}", only_ports(lambda: ports), root=root) as space:
        first = _Visit(root, space, await space())
        await first.open((root / page).as_uri())
        if not first.needs_server:
            return first.result()
        await space.close_tab(first.tab)
        # A double click does not work. What else is wrong only shows up over a server
        async with served(root) as address:
            ports.add(int(address.rpartition(":")[2]))
            second = _Visit(root, space, await space(), address)
            await second.open(f"{address}/{page}")
            found = second.result()
        return None if found is None else [
            "With a double click nothing starts: a browser blocks `import` and `<script type=\"module\">` in a "
            "file that was not sent by a server. If the task wants a double click, use plain `<script src>` tags "
            "in the right order, without `import` and `export`.",
            *found,
        ]


class _Visit:
    """One look at one page, opened as a file or from the address of a server that gives out the project."""

    def __init__(self, root: Path, space: Space, tab: Tab, address: str = "") -> None:
        self.root, self.space, self.tab, self.address = root, space, tab, address
        self.said: list[str] = []
        self.needs_server = False
        self.kept_from = False  # a part of it lies where the app lets no page read, so what goes wrong says nothing
        self.touched = False
        self._stopped: asyncio.Future[list[dict[str, Any]]] | None = None
        self._begun: set[asyncio.Future[Any]] = set()
        self._scripts: dict[str, str] = {}  # the address of each script by its number
        tab.on_event = self._hear
        space.decide = self._may_ask

    def _may_ask(self, page: Tab | None, event: dict[str, Any]) -> bool:
        """Whether a request goes out. A page gets its own files and nothing else, not even an answer that says no."""
        url = event["request"]["url"]
        if url.startswith(("data:", "blob:", "about:")):
            return True
        if not self.address and url.startswith("file:"):
            self.kept_from |= not self.space.may(url) and event.get("resourceType") not in _ONLY_LOOKS
            return True  # the space looks where the file is
        return self._is_ours(url)

    async def open(self, url: str) -> None:
        for part in ("Runtime", "Log", "Page", "Debugger"):
            await self.tab.send(f"{part}.enable")
        await self.tab.send("Page.navigate", url=url)
        await asyncio.sleep(_SETTLE_SECONDS)
        if self.needs_server:
            return
        try:
            await self.tab.evaluate("1", wait=_ANSWER_SECONDS)
            await self._touch()
            if empty := await self._is_empty():
                self.said.append(empty)
        except BrowserError:
            self.said.append(await self._where_it_hangs())

    async def _where_it_hangs(self) -> str:
        """Stop the page in the middle a few times, and name the function that it never leaves."""
        text = "The page does not answer any more after it was opened."
        stacks: list[list[str]] = []
        never_left = ""
        with suppress(BrowserError):
            for _ in range(_SAMPLES):
                stacks.append(await self._stop_with("pause") or [])
                await self.tab.send("Debugger.resume", wait=3.0)
                await asyncio.sleep(0.2)
            stack = await self._stop_with("pause")
            while stack:  # leave one function after the other, until one does not come to its end
                inside, stack = stack[0], await self._stop_with("stepOut")
                if stack is None:
                    never_left = inside
        inner = [stack[0] for stack in stacks if stack]
        if not never_left and not inner:
            return f"{text} Does a loop never end?"
        where = f" It never comes out of {never_left}." if never_left else ""
        often = Counter(_function(place) for place in inner if _function(place) != _function(never_left))
        busy = [next(place for place in inner if _function(place) == name) for name, _ in often.most_common(2)]
        if busy:
            where += f" Most of the time goes into {' and '.join(busy)}."
        return (
            f"{text}{where} Either a loop there has no end, or the work for one picture takes longer than the time it "
            "stands for, and then the steps pile up. In that case do much less in each step, draw once for each picture "
            "and not in every step, and never do more than 5 steps for one picture."
        )

    async def _stop_with(self, command: str) -> list[str] | None:
        """The functions the page is in, from the inside to the outside. None if it does not stop."""
        self._stopped = asyncio.get_running_loop().create_future()
        await self.tab.send(f"Debugger.{command}", wait=3.0)
        try:
            frames = await asyncio.wait_for(self._stopped, _LEAVES_SECONDS)
        except TimeoutError:
            return None
        return [self._place(frame) for frame in frames if self._is_ours(self._address_of(frame))]

    def _address_of(self, frame: dict[str, Any]) -> str:
        return frame.get("url") or self._scripts.get(frame["location"]["scriptId"], "")

    def _place(self, frame: dict[str, Any]) -> str:
        name = frame.get("functionName")
        file, line = self._name(self._address_of(frame)), frame["location"]["lineNumber"] + 1
        return f"{f'`{name}`' if name else 'a function without a name'} in {file} line {line}"

    async def _touch(self) -> None:
        """Press the button that starts it, or click in the middle, and press the usual keys. Many mistakes wait there."""
        self.touched = True
        x, y = await self.tab.evaluate(_START_BUTTON) or (640, 360)
        for kind in ("mousePressed", "mouseReleased"):
            await self.tab.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)
        for key, code, number in _KEYS:
            facts = {"key": key, "code": code, "windowsVirtualKeyCode": number}
            await self.tab.send("Input.dispatchKeyEvent", type="keyDown", **facts)
            await asyncio.sleep(0.2)
            await self.tab.send("Input.dispatchKeyEvent", type="keyUp", **facts)
        await asyncio.sleep(0.3)

    async def _is_empty(self) -> str:
        """Say so if the page shows nothing but one colour."""
        place = await self.tab.evaluate(_ONLY_THE_CANVAS)
        if not place and str(await self.tab.evaluate("document.body?.innerText ?? ''")).strip():
            return ""
        await asyncio.sleep(0.2)
        x, y, width, height = place or (0, 0, 1280, 720)
        # Without the edges, where the colours of the page around it mix in
        clip = {"x": x + 8, "y": y + 8, "width": max(width - 16, 8), "height": max(height - 16, 8), "scale": 0.25}
        shot = await self.tab.send("Page.captureScreenshot", format="png", clip=clip)
        if not _one_colour(base64.b64decode(shot["data"])):
            return ""
        what = f"{_EMPTY[0]}: it shows" if place else f"{_EMPTY[1]}: it has no text and shows"
        return (
            f"{what} one single colour, also after a click, Enter and Space. "
            "If it waits for something else, that is fine. If not, nothing is drawn."
        )

    # ------------------------------------------------------------------ what the page says

    def _soon(self, work: Coroutine[Any, Any, Any]) -> None:
        """Begin something without waiting for it. Somebody has to hold it, or Python may drop it half done."""
        task = asyncio.ensure_future(work)
        self._begun.add(task)
        task.add_done_callback(self._begun.discard)

    def _hear(self, name: str, data: dict[str, Any]) -> None:
        if name == "Page.javascriptDialogOpening":
            self._soon(self._answer_dialog())
        elif name == "Debugger.scriptParsed":
            self._scripts[data["scriptId"]] = data.get("url", "")
        elif name == "Debugger.paused":
            if self._stopped is not None and not self._stopped.done():
                self._stopped.set_result(data.get("callFrames", []))
            else:  # a `debugger` line in the code
                self._soon(self._go_on())
        elif name == "Runtime.exceptionThrown":
            facts = data["exceptionDetails"]
            thrown = facts.get("exception", {})
            text = thrown.get("description") or str(thrown.get("value") or facts.get("text", ""))
            frames = facts.get("stackTrace", {}).get("callFrames", [])
            self._note(text, facts.get("url") or (frames[0]["url"] if frames else ""), facts.get("lineNumber"))
        elif name == "Runtime.consoleAPICalled" and data.get("type") in ("error", "assert", "warning"):
            text = " ".join(str(a.get("value", a.get("description", ""))) for a in data.get("args", []))
            frames = data.get("stackTrace", {}).get("callFrames", [])
            if data["type"] != "warning" or re.search(r"\bWebGL\b|\bGL_|shader", text):
                self._note(text, frames[0]["url"] if frames else "", frames[0]["lineNumber"] if frames else None)
        elif name == "Log.entryAdded":
            self._log(data["entry"])

    def _log(self, entry: dict[str, Any]) -> None:
        text, url = entry.get("text", ""), entry.get("url", "")
        if "blocked by CORS policy" in text and not self.address:
            self.needs_server |= "script" in text.lower() or "module" in text.lower()
            return
        if entry.get("source") == "network":
            if self._is_ours(url) and self.space.may(url) and not url.endswith("/favicon.ico") and not self.needs_server:
                self._note(f"could not load {self._name(url)}, it is not there", "", None)
        elif entry.get("level") == "error" or re.search(r"WebGL: INVALID_|GL_INVALID_|GL ERROR", text):
            self._note(text, url, entry.get("lineNumber"))

    def _is_ours(self, url: str) -> bool:
        return url.startswith(self.address) if self.address else url.startswith("file:")

    def _name(self, url: str) -> str:
        path = unquote(urlsplit(url).path)
        if self.address and url.startswith(self.address):
            return path.lstrip("/")
        with suppress(ValueError):
            return Path(path).relative_to(self.root).as_posix()
        return Path(path).name

    def _note(self, text: str, url: str, line: int | None) -> None:
        # A shader log can name a line break as the thing that is wrong, and prints it
        plain = text.replace("\0", "").replace("'\n'", "'(line break)'")
        lines = [part.strip() for part in plain.splitlines() if part.strip()]
        if not lines:
            return
        # The log of a shader names its mistakes further down
        errors = [part for part in lines if re.match(r"ERROR: \d+:\d+", part)]
        said = " ".join(errors[:2]) if errors else lines[0]
        where = f"{self._name(url)} line {line + 1}: " if url and line is not None and self._is_ours(url) else ""
        after = " (after a click or a key)" if self.touched and not errors else ""
        entry = f"{where}{said.removeprefix('Uncaught ')[:260]}{after}"
        if not any(known.split(" (after a click")[0] == entry.split(" (after a click")[0] for known in self.said):
            self.said.append(entry)

    async def _go_on(self) -> None:
        with suppress(BrowserError):
            await self.tab.send("Debugger.resume")

    async def _answer_dialog(self) -> None:
        with suppress(BrowserError):
            await self.tab.send("Page.handleJavaScriptDialog", accept=True)

    def result(self) -> list[str] | None:
        """What went wrong. None if nobody can say."""
        return None if self.kept_from else self.said[:_MAX_SAID]


def _function(place: str) -> str:
    return place.rpartition(" line ")[0]


def _one_colour(png: bytes) -> bool:
    """Return whether nearly every point of this picture has the same colour."""
    points = _points(png)
    return bool(points) and Counter(points).most_common(1)[0][1] >= len(points) * 0.9995


def _points(png: bytes) -> list[bytes]:
    """The points of a picture as the browser makes it: 8 bits, with or without transparency."""
    width, height, bits, colours = struct.unpack(">IIBB", png[16:26])
    size = {2: 3, 6: 4}.get(colours)
    if bits != 8 or size is None:
        return []
    data, at = b"", 8
    while at < len(png):
        length, kind = struct.unpack(">I4s", png[at : at + 8])
        if kind == b"IDAT":
            data += png[at + 8 : at + 8 + length]
        at += length + 12
    raw = zlib.decompress(data)
    above, points = bytearray(width * size), []
    for row in range(height):
        start = row * (width * size + 1)
        way, line = raw[start], bytearray(raw[start + 1 : start + 1 + width * size])
        for i in range(len(line)):
            left = line[i - size] if i >= size else 0
            up = above[i]
            if way == 1:
                line[i] = (line[i] + left) & 255
            elif way == 2:
                line[i] = (line[i] + up) & 255
            elif way == 3:
                line[i] = (line[i] + (left + up) // 2) & 255
            elif way == 4:
                corner = above[i - size] if i >= size else 0
                guess = left + up - corner
                near = min((abs(guess - left), 0, left), (abs(guess - up), 1, up), (abs(guess - corner), 2, corner))
                line[i] = (line[i] + near[2]) & 255
        points += [bytes(line[i : i + 3]) for i in range(0, len(line), size)]
        above = line
    return points


@asynccontextmanager
async def served(root: Path) -> AsyncIterator[str]:
    """Give out the files of the project on this computer only, while the page is open."""

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with suppress(OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            method, target = (head.split(" ") + [""])[:2]
            name = unquote(urlsplit(target).path).lstrip("/") or "index.html"
            path = (root / name).resolve()
            hidden = any(part.startswith(".") for part in Path(name).parts) or is_sensitive_path(path)
            found = method == "GET" and not hidden and path.is_relative_to(root) and path.is_file()
            body = path.read_bytes() if found else b""
            kind = {".js": "text/javascript", ".mjs": "text/javascript"}.get(path.suffix) or mimetypes.guess_type(name)[0]
            status = "200 OK" if found else "404 Not Found"
            writer.write(
                f"HTTP/1.1 {status}\r\nContent-Type: {kind or 'application/octet-stream'}\r\n"
                f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n".encode() + body
            )
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    finally:
        server.close()
