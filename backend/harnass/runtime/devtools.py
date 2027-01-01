"""Starts a hidden browser of this computer and talks to it, without any extra library.

Chrome, Chromium, Edge and Brave all speak the same language (the DevTools protocol) over a
WebSocket. How that is done is in `cdp.py`.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from harnass.runtime.cdp import BrowserError, StartError, Tab, end_browser, over_port, port_of

__all__ = ["FLAGS", "GPU_FLAGS", "SOFTWARE_FLAGS", "Browser", "BrowserError", "StartError", "Tab", "find_browser", "hidden_browser"]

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
FLAGS = (
    # Installed browsers from 112 to 131 need the word "new". The headless shell and newer ones only look whether the
    # option is there (headless/lib/headless_content_main_delegate.cc, chrome/browser/headless/headless_mode_util.cc)
    "--headless=new",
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
    # No way to the internet: nothing of the user's work leaves this computer. This computer has three names. Since Chrome
    # 119 the word is "^NOTFOUND" (net/dns/mapped_host_resolver.cc), and "~NOTFOUND" is looked up like any other name
    "--host-resolver-rules=MAP * ^NOTFOUND , EXCLUDE 127.0.0.1 , EXCLUDE localhost , EXCLUDE ::1 , EXCLUDE [::1]",
)
# Pictures are drawn by the processor, so that it works the same without a graphics card
SOFTWARE_FLAGS = ("--use-angle=swiftshader", "--enable-unsafe-swiftshader")
# Or by the graphics card, where the user wants real frame numbers. Without one that works, newer browsers only
# draw 3D in software when that is allowed
GPU_FLAGS = ("--enable-gpu", "--ignore-gpu-blocklist", "--enable-unsafe-swiftshader")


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
        tab = (await over_port(self.port, "/" + page["webSocketDebuggerUrl"].split("/", 3)[3])).page()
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
            *FLAGS,
            "--remote-debugging-port=0",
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
            port, _ = await port_of(process, Path(profile) / "DevToolsActivePort")
            browser = Browser(process, Path(profile), port)
            yield browser
        finally:
            for tab in browser.tabs if browser else ():
                await tab.close()
            await end_browser(process)
