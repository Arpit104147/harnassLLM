"""The browser engines that the shared tests ask, and what those tests need: a page to work with, and the verdict.

The name of a shared test without `test_` is the name of an ability. An engine answers each one in one of three ways:

- "yes": it does it.
- "no": it says so itself, with an error to the call. That is honest, and the app can take another engine.
- "wrong": it says that all went well, and the page shows something else. Nobody would notice that in the app.

Chromium has to do everything. For an engine that is not `complete` a "no" is fine, and a "wrong" only where its line in
`ENGINES` names it. With `HARNASS_ENGINE_LIST` all answers are written into that file, which the choice between two engines
(step 1.6 of the plan) goes by, so that nobody has to keep such a list by hand.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import re
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from benchmarks.browser.server import Site
from harnass.engine.page_check import browser_env
from harnass.runtime import cdp
from harnass.runtime.browser_builds import this_system
from harnass.runtime.cdp import BrowserError, Connection, StartError, Tab
from harnass.runtime.devtools import FLAGS, SOFTWARE_FLAGS
from tests.real_browser import missing

ROOT = Path(__file__).parents[1]
STAND_IN = ROOT / "tests" / "fakes" / "engine_parts.py"
PATIENCE = 15.0  # seconds. The machines of GitHub have bad moments
_LONGEST_TEST = 90.0
_SAYS_NO = re.compile(r"wasn't found|not (?:found|supported|implemented|available|allowed)|un(?:known|supported|implemented)", re.I)


# ---------------------------------------------------------------------------------------- the engines


async def start_stand_in(request: pytest.FixtureRequest, folder: Path, *flags: str) -> Connection:
    """It runs no script. What it can say about the pages is in `fakes/engine_parts.py`."""
    return await cdp.start(sys.executable, [str(STAND_IN), *flags], profile=folder)


async def start_chromium(request: pytest.FixtureRequest, folder: Path, *flags: str) -> Connection:
    """The browser that the app would use, or the one that HARNASS_BROWSER names."""
    program = request.getfixturevalue("real_browser")
    try:
        return await cdp.start(program, [*FLAGS, *SOFTWARE_FLAGS, *flags, "about:blank"], profile=folder, env=browser_env())
    except StartError as exc:
        missing(f"{program} cannot be started hidden here: {exc}. {exc.said[-500:]}")


@dataclass(frozen=True)
class Engine:
    """One engine. `start` gets an empty folder, and more options for this start."""

    name: str
    start: Callable[..., Awaitable[Connection]]
    complete: bool = True
    wrong: Mapping[str, str] = field(default_factory=dict)  # abilities that it gets wrong without saying so, and how


#: Lightpanda joins here with one line
ENGINES = [
    Engine("stand-in", start_stand_in),
    Engine("chromium", start_chromium),
]


# ---------------------------------------------------------------------------------------- one page


async def until(there: Callable[[], Any], what: str = "it", seconds: float = PATIENCE) -> Any:
    """Wait until something has come, and return it."""
    end = time.monotonic() + seconds
    while not (found := there()):
        assert time.monotonic() < end, f"{what} did not come within {seconds:.0f} s"
        await asyncio.sleep(0.02)
    return found


class Page:
    """A page that remembers what it has said."""

    def __init__(self, tab: Tab, site: str) -> None:
        self.tab, self.site = tab, site
        self.heard: list[tuple[str, dict[str, Any]]] = []
        self.on_event: Callable[[str, dict[str, Any]], None] = lambda name, data: None
        self._begun: set[asyncio.Task[Any]] = set()
        tab.on_event = self._hear

    def _hear(self, name: str, data: dict[str, Any]) -> None:
        self.heard.append((name, data))
        self.on_event(name, data)

    async def send(self, method: str, **params: Any) -> dict[str, Any]:
        return await self.tab.send(method, **{"wait": PATIENCE, **params})

    def soon(self, method: str, **params: Any) -> None:
        """Send something out of `on_event`, which must not wait."""

        async def send() -> None:
            with suppress(BrowserError):
                await self.send(method, **params)

        self._begun.add(task := asyncio.create_task(send()))
        task.add_done_callback(self._begun.discard)

    def events(self, name: str) -> list[dict[str, Any]]:
        return [data for event, data in self.heard if event == name]

    async def hears(self, name: str, when: Callable[[dict[str, Any]], Any] = lambda data: True) -> dict[str, Any]:
        """The first such event, which may have come already."""
        return (await until(lambda: [data for data in self.events(name) if when(data)], name))[0]

    async def go(self, place: str) -> None:
        """Open a page of the site, or any other address, and wait until it has loaded."""
        self.heard.clear()
        said = await self.send("Page.navigate", url=place if ":" in place.split("/")[0] else f"{self.site}/{place}")
        assert not said.get("errorText"), said
        await self.hears("Page.loadEventFired")

    async def value(self, code: str) -> Any:
        said = await self.send("Runtime.evaluate", expression=code, returnByValue=True, awaitPromise=True)
        assert "exceptionDetails" not in said, said["exceptionDetails"]
        return said.get("result", {}).get("value")

    async def becomes(self, code: str, wanted: Any) -> None:
        """Wait until the page says this."""
        end = time.monotonic() + PATIENCE
        while True:
            try:
                if (now := await self.value(code)) == wanted:
                    return
            except BrowserError as exc:
                if not re.search(r"navigated|context", str(exc)):
                    raise
                now = None  # another page is taking its place at this very moment
            assert time.monotonic() < end, f"{code} stayed {now!r} and did not become {wanted!r}"
            await asyncio.sleep(0.03)

    async def text(self, element: str) -> str:
        return await self.value(f'document.querySelector("{element}").textContent')

    async def shows(self, element: str, wanted: str) -> None:
        await self.becomes(f'document.querySelector("{element}").textContent', wanted)

    async def box(self, element: str) -> dict[str, float]:
        """Where an element lies in the view. That is its place on the page too while nothing is scrolled."""
        place = await self.value(
            f'(() => {{ const r = document.querySelector("{element}").getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; }})()'
        )
        return dict(zip(("x", "y", "width", "height"), place, strict=True))

    # ------------------------------------------------------------ by hand, as the app does it

    async def mouse(self, kind: str, x: float, y: float, **more: Any) -> None:
        await self.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, **more)

    async def point_at(self, element: str) -> tuple[float, float]:
        """Move the pointer onto an element."""
        box = await self.box(element)
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        await self.mouse("mouseMoved", x, y)
        return x, y

    async def click(self, element: str) -> None:
        x, y = await self.point_at(element)
        await self.mouse("mousePressed", x, y, button="left", buttons=1, clickCount=1)
        await self.mouse("mouseReleased", x, y, button="left", clickCount=1)

    async def press(self, key: str, code: str, number: int, text: str = "") -> None:
        facts = {"key": key, "code": code, "windowsVirtualKeyCode": number}
        await self.send("Input.dispatchKeyEvent", type="keyDown" if text else "rawKeyDown", text=text, **facts)
        await self.send("Input.dispatchKeyEvent", type="keyUp", **facts)


class _Site(Site):
    """A page opens several connections at once. Windows refuses those that do not fit into the queue."""

    request_queue_size = 100


@dataclass
class Opened:
    """A started engine with the site that its pages come from."""

    engine: Engine
    line: Connection
    site: Site
    folder: Path  # its profile

    async def page(self, space: str = "", *, tab: Tab | None = None) -> Page:
        page = Page(tab or await self.line.new_tab(space), self.site.address)
        for part in ("Page", "Runtime"):
            await page.send(f"{part}.enable")
        with suppress(BrowserError):  # so that a page behind another one is used like the one in front
            await page.send("Emulation.setFocusEmulationEnabled", enabled=True)
        return page

    async def space(self, **options: Any) -> str:
        """A closed-off space with cookies and storage of its own."""
        return (await self.line.send("Target.createBrowserContext", **options))["browserContextId"]


@pytest.fixture(params=ENGINES, ids=lambda engine: engine.name)
async def opened(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Opened]:
    """Each engine in turn, started anew for each test."""
    engine, folder = request.param, tmp_path / "profile"
    folder.mkdir()
    line = await engine.start(request, folder)
    try:
        with _Site(ROOT / "benchmarks" / "browser") as site:
            yield Opened(engine, line, site, folder)
    finally:
        await line.close()


# ---------------------------------------------------------------------------------------- the verdict


#: What each engine has answered: its version, this system, and a word for each ability
answers: dict[str, dict[str, Any]] = {}


def _note(opened: Opened, name: str, word: str, why: str = "") -> None:
    facts = {"version": opened.line.version.get("product", ""), "system": this_system(), "can": {}, "why": {}}
    found = answers.setdefault(opened.engine.name, facts)
    found["can"][name] = word
    found["why"].pop(name, None)
    if why:
        found["why"][name] = why
    if place := os.environ.get("HARNASS_ENGINE_LIST"):  # after each test, so that something is there if one never ends
        real = {engine: facts for engine, facts in answers.items() if engine != "stand-in"}
        Path(place).write_text(json.dumps(real, indent=2, sort_keys=True) + "\n", "utf-8")


def ability(test: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    """Make a test one of the shared ones: its end is the answer of the engine."""
    name = test.__name__.removeprefix("test_")

    @functools.wraps(test)
    async def asked(opened: Opened, **more: Any) -> None:
        engine = opened.engine
        try:
            async with asyncio.timeout(_LONGEST_TEST):
                await test(opened, **more)
        except Exception as exc:
            honest = isinstance(exc, BrowserError) and _SAYS_NO.search(str(exc))
            why = next(iter(str(exc).splitlines()), "") or type(exc).__name__
            _note(opened, name, "no" if honest else "wrong", why[:300])
            if engine.complete or not (honest or name in engine.wrong):
                if words := opened.line.last_words:
                    exc.add_note(f"The last words of the browser: {words[-1500:]}")
                raise
            (pytest.skip if honest else pytest.xfail)(f"{engine.name}: {why}")
        _note(opened, name, "yes")
        assert name not in engine.wrong, f"{engine.name} does this right now. Take it off its line in {__name__}"

    return asked
