"""Starts a hidden browser of this computer and talks to it, without any extra library.

Chrome, Chromium, Edge and Brave all speak the same language (the DevTools protocol) over a
WebSocket. This is the small part of it that the app needs.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import struct
import sys
import tempfile
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

_START_SECONDS = 12.0
_NAMES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
    "microsoft-edge-stable",
    "brave-browser",
)
_MAC = (
    "Google Chrome.app/Contents/MacOS/Google Chrome",
    "Chromium.app/Contents/MacOS/Chromium",
    "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "Brave Browser.app/Contents/MacOS/Brave Browser",
)
_WINDOWS = (
    r"Google\Chrome\Application\chrome.exe",
    r"Microsoft\Edge\Application\msedge.exe",
    r"BraveSoftware\Brave-Browser\Application\brave.exe",
    r"Chromium\Application\chrome.exe",
)
_FLAGS = (
    "--headless=new",
    "--remote-debugging-port=0",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--disable-sync",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-default-apps",
    "--metrics-recording-only",
    "--mute-audio",
    "--password-store=basic",
    "--use-mock-keychain",
    "--window-size=1280,720",
    # No way to the internet: nothing of the user's work leaves this computer. This computer has three names
    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1 , EXCLUDE localhost , EXCLUDE ::1 , EXCLUDE [::1]",
)
# Pictures are drawn by the processor, so that it works the same without a graphics card
SOFTWARE_FLAGS = ("--use-angle=swiftshader", "--enable-unsafe-swiftshader")
# Or by the graphics card, where the user wants real frame numbers. Without one that works, newer browsers only
# draw 3D in software when that is allowed
GPU_FLAGS = ("--enable-gpu", "--ignore-gpu-blocklist", "--enable-unsafe-swiftshader")


class BrowserError(RuntimeError):
    """The browser did not start, or stopped answering."""


class StartError(BrowserError):
    """The browser cannot be started hidden on this computer."""


def find_browser() -> str | None:
    """Return a browser of this computer that the app can start hidden."""
    if chosen := os.environ.get("HARNASS_BROWSER"):
        return chosen if chosen != "off" and Path(chosen).exists() else None
    if sys.platform == "darwin":
        places = [Path(folder) / name for name in _MAC for folder in ("/Applications", Path.home() / "Applications")]
    elif sys.platform == "win32":
        folders = [os.environ.get(key, "") for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        places = [Path(folder) / name for name in _WINDOWS for folder in folders if folder]
    else:
        return next((found for name in _NAMES if (found := shutil.which(name))), None)
    return next((str(place) for place in places if place.is_file()), None)


class Tab:
    """One page of the hidden browser."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader, self._writer = reader, writer
        self._number = 0
        self._waiting: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self.on_event: Callable[[str, dict[str, Any]], None] = lambda name, data: None
        self._listener = asyncio.create_task(self._listen())

    async def send(self, method: str, *, wait: float = 10.0, **params: Any) -> dict[str, Any]:
        """Ask the page for something and return the answer."""
        self._number += 1
        number = self._number
        answer = asyncio.get_running_loop().create_future()
        self._waiting[number] = answer
        self._write(json.dumps({"id": number, "method": method, "params": params}).encode())
        try:
            said = await asyncio.wait_for(answer, wait)
        except TimeoutError as exc:
            raise BrowserError(f"no answer to {method}") from exc
        finally:
            self._waiting.pop(number, None)
        if "error" in said:
            raise BrowserError(str(said["error"].get("message", said["error"])))
        return said.get("result", {})

    async def evaluate(self, code: str, *, wait: float = 10.0) -> Any:
        """Run one line of JavaScript in the page and return its value."""
        said = await self.send("Runtime.evaluate", wait=wait, expression=code, returnByValue=True, awaitPromise=True)
        return said.get("result", {}).get("value")

    def _write(self, data: bytes, kind: int = 1) -> None:
        mask = os.urandom(4)
        size = len(data)
        head = bytes([0x80 | kind])
        if size < 126:
            head += bytes([0x80 | size])
        elif size < 65_536:
            head += bytes([0x80 | 126]) + struct.pack(">H", size)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", size)
        with suppress(ConnectionError, RuntimeError):
            self._writer.write(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    async def _listen(self) -> None:
        parts: list[bytes] = []
        try:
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
                    break
                if kind == 9:
                    self._write(data, kind=10)
                if kind in (0, 1):
                    parts.append(data)
                    if first & 0x80:
                        self._take(b"".join(parts))
                        parts = []
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        for answer in self._waiting.values():
            if not answer.done():
                answer.set_exception(BrowserError("the browser closed the page"))

    def _take(self, raw: bytes) -> None:
        said = json.loads(raw)
        if (number := said.get("id")) is not None:
            if (answer := self._waiting.get(number)) and not answer.done():
                answer.set_result(said)
        elif "method" in said:
            self.on_event(said["method"], said.get("params", {}))

    async def close(self) -> None:
        self._listener.cancel()
        self._writer.close()
        await asyncio.gather(self._listener, return_exceptions=True)


async def _connect(port: int, path: str) -> Tab:
    reader, writer = await asyncio.open_connection("127.0.0.1", port, limit=2**26)
    key = base64.b64encode(os.urandom(16)).decode()
    writer.write(
        f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
    )
    answer = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
    if b" 101 " not in answer.split(b"\r\n", 1)[0]:
        writer.close()
        raise BrowserError("the browser refused the connection")
    return Tab(reader, writer)


async def _ask_http(port: int, path: str, method: str = "PUT") -> Any:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode())
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
    size = next((int(h.split(b":")[1]) for h in head.split(b"\r\n") if h.lower().startswith(b"content-length")), None)
    body = await asyncio.wait_for(reader.readexactly(size) if size is not None else reader.read(), 5.0)
    writer.close()
    return json.loads(body)


def _place_for(program: str) -> str | None:
    """A browser from the Snap store cannot see the usual folder for temporary files, only one of its own."""
    path = Path(program)
    if "/snap/" not in str(path) and path.resolve().name != "snap":
        return None
    own = Path.home() / "snap" / path.name / "common"
    own.mkdir(parents=True, exist_ok=True)
    return str(own)


@dataclass
class Browser:
    """A started browser. Calling it opens a new tab."""

    process: asyncio.subprocess.Process
    profile: Path  # the empty profile of its own, gone when the browser ends
    port: int
    tabs: list[Tab] = field(default_factory=list)

    async def __call__(self) -> Tab:
        page = await _ask_http(self.port, "/json/new?about:blank")
        tab = await _connect(self.port, "/" + page["webSocketDebuggerUrl"].split("/", 3)[3])
        self.tabs.append(tab)
        return tab

    async def close_tab(self, tab: Tab) -> None:
        """Close one tab, in the browser too."""
        with suppress(BrowserError, OSError):
            await tab.send("Page.close", wait=3.0)
        await tab.close()
        if tab in self.tabs:
            self.tabs.remove(tab)


@asynccontextmanager
async def hidden_browser(
    program: str, env: dict[str, str] | None = None, flags: Sequence[str] = (), *, gpu: bool = False
) -> AsyncIterator[Browser]:
    """Start a browser with an empty profile of its own. Yields it; calling it opens a tab.

    With `gpu` it draws with the graphics card. Which one really drew shows the WebGL renderer, see `tools/browser.py`.
    """
    with tempfile.TemporaryDirectory(prefix="harnass-browser-", dir=_place_for(program), ignore_cleanup_errors=True) as profile:
        process = await asyncio.create_subprocess_exec(
            program,
            *_FLAGS,
            *(GPU_FLAGS if gpu else SOFTWARE_FLAGS),
            *flags,
            f"--user-data-dir={profile}",
            "about:blank",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            start_new_session=sys.platform != "win32",
        )
        browser: Browser | None = None
        try:
            browser = Browser(process, Path(profile), await _port_of(process, Path(profile) / "DevToolsActivePort"))
            yield browser
        finally:
            for tab in browser.tabs if browser else ():
                await tab.close()
            await _end(process)


async def _port_of(process: asyncio.subprocess.Process, note: Path) -> int:
    """Wait until the browser has written down which port it took."""
    for _ in range(int(_START_SECONDS / 0.05)):
        with suppress(OSError, ValueError, IndexError):
            return int(note.read_text().splitlines()[0])
        if process.returncode is not None:
            raise StartError(f"the browser ended with code {process.returncode}")
        await asyncio.sleep(0.05)
    raise StartError("the browser did not start in time")


async def _end(process: asyncio.subprocess.Process) -> None:
    """End the browser and everything it started."""
    if process.returncode is None:
        with suppress(ProcessLookupError):
            if sys.platform == "win32":
                process.kill()
            else:
                os.killpg(process.pid, 9)
    with suppress(TimeoutError):
        await asyncio.wait_for(process.wait(), 5.0)
