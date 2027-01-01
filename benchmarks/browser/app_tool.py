"""Runs the app's own `browser` tool against each engine, and keeps what it answered.

This is the one place that knows how the app starts its browser today: `BrowserTools` asks `find_browser` which program to
take and `hidden_browser` to start it. Both are replaced here for the time of a page. When step 1.4 gives the app one manager
for its browsers, only `in_place_of_the_apps` has to change.
"""

from __future__ import annotations

import asyncio
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from benchmarks.browser import start
from benchmarks.browser.steps import PAGES, Step
from harnass.engine.tool_schemas import BROWSER_ACTIONS
from harnass.models import ProviderType, SessionInfo, ToolCall
from harnass.runtime.devtools import BrowserError, hidden_browser
from harnass.tools import browser as app_browser
from harnass.tools.browser import BrowserTools

HERE = Path(__file__).parent
#: The runs of question a. The first is the yardstick, and the second shows what changes from run to run by itself
RUNS = {
    "full": "full Chrome, as the app starts it today", "full again": "the same once more", "shell": "headless shell, as the app starts it today",
    "shell over a pipe": "headless shell over a pipe, each chat in a space of its own", "lightpanda": "Lightpanda over its socket",
}  # fmt: skip


@dataclass
class _Hidden:
    """A browser on one shared connection that looks to the app like `devtools.Browser`."""

    engine: start.Engine
    context: str = ""
    port: int = 0
    tabs: list[Any] = field(default_factory=list)

    @property
    def process(self) -> Any:
        return self.engine.process

    @property
    def profile(self) -> Path:
        return self.engine.profile

    async def __call__(self) -> Any:
        tab = await self.engine.tab(self.context)
        self.tabs.append(tab)
        return tab

    async def close_tab(self, tab: Any) -> None:
        with suppress(BrowserError, OSError):
            await tab.send("Page.close", wait=3.0)
        await tab.close()
        if tab in self.tabs:
            self.tabs.remove(tab)


def starter(run: str, program: Path, way: str = "", more: Sequence[str] = ()) -> Callable[..., Any]:
    """What stands in place of the app's `hidden_browser` in this run. `way` is the kind of pipe that works here, and `more`
    are options for Chromium from whoever started the trial."""
    if run in ("full", "full again", "shell"):
        return partial(hidden_browser, flags=tuple(more)) if more else hidden_browser

    @asynccontextmanager
    async def started(_: str, env: dict[str, str] | None = None, flags: Sequence[str] = (), *, gpu: bool = False) -> AsyncIterator[_Hidden]:
        if run == "lightpanda":
            async with start.lightpanda(program, flags=flags) as engine:
                yield _Hidden(engine)
        else:
            async with start.chromium(program, way=way, flags=(*more, *flags), gpu=gpu) as engine:
                yield _Hidden(engine, await engine.space(disposeOnDetach=True))

    return started


@contextmanager
def in_place_of_the_apps(program: Path, started: Callable[..., Any]) -> Iterator[None]:
    """Let the app's tool start this browser, in this way."""
    missing = [name for name in ("find_browser", "hidden_browser") if not hasattr(app_browser, name)]
    if missing:
        raise RuntimeError(f"the app starts its browser in another way now ({', '.join(missing)} is gone): benchmarks/browser/app_tool.py has to follow")
    kept = app_browser.find_browser, app_browser.hidden_browser
    app_browser.find_browser, app_browser.hidden_browser = lambda: str(program), started  # type: ignore[assignment]
    try:
        yield
    finally:
        app_browser.find_browser, app_browser.hidden_browser = kept


async def one_page(
    name: str, run: str, program: Path, places: dict[str, Any], pictures: Path, note: Callable[[dict[str, Any]], None],
    way: str = "", more: Sequence[str] = (),
) -> None:  # fmt: skip
    """Make every step of a page. `note` gets each result at once, so that a page that breaks off keeps what it had."""
    ports = {int(place.rsplit(":", 1)[1].split("/")[0]) for place in places.values() if str(place).startswith("http")} | {places["sockets"]}
    tools = BrowserTools(lambda session_id: ports)
    session = SessionInfo(id=name, workspace_root=str(HERE / "pages"), title=name, provider=ProviderType.LLAMA_CPP, active_model_id="trial")
    with in_place_of_the_apps(program, starter(run, program, way, more)):
        try:
            for number, step in enumerate(PAGES[name].steps):
                done = await _one_step(tools, session, step, places, pictures / f"{name}-{number}-{run.replace(' ', '-')}")
                note({"page": name, "number": number, "action": step.action, **done})
                if step.action not in ("close", "open") and not tools.is_open(name):  # it broke. The next step gets a fresh page
                    await _call(tools, session, "open", _filled(PAGES[name].steps[0].args, places), 30.0)
        finally:
            await asyncio.wait_for(tools.close_all(), 20.0)


def _filled(args: dict[str, Any], places: dict[str, Any]) -> dict[str, Any]:
    """Put the addresses of this run in place of their names."""
    filled = dict(args)
    for key, value in args.items():
        for name, place in places.items():
            if isinstance(value, str):
                value = value.replace(f"{{{name}}}", str(place))
        filled[key] = value
    return filled


async def _one_step(tools: BrowserTools, session: SessionInfo, step: Step, places: dict[str, Any], picture: Path) -> dict[str, Any]:
    began = time.monotonic()
    args = _filled(step.args, places)
    ok, text, attached = await _call(tools, session, step.action, args, step.limit, vision=step.vision)
    took = time.monotonic() - began
    done: dict[str, Any] = {"ok": ok, "text": text, "seconds": round(took, 2)}
    if attached:
        done["picture"] = f"{picture.name}.png"
        picture.parent.mkdir(parents=True, exist_ok=True)
        picture.with_name(done["picture"]).write_bytes(attached)
    if step.proof:
        if tools.is_open(session.id):
            _, said, _ = await _call(tools, session, "assert", {"code": step.proof}, 15.0)
            done["proof"] = True if said.startswith("PASSED") else said[:300]
        else:
            done["proof"] = "there was no page any more"
    return done


async def _call(
    tools: BrowserTools, session: SessionInfo, action: str, args: dict[str, Any], limit: float, *, vision: bool = False
) -> tuple[bool, str, bytes]:
    """One call of the tool, exactly as the app makes it. Returns whether it worked, what it said, and its picture."""
    assert action in BROWSER_ACTIONS
    call = ToolCall(id=f"c-{action}", name="browser", arguments={"action": action, **args})
    with tempfile.TemporaryDirectory(prefix="et-", ignore_cleanup_errors=True) as folder:
        try:
            done = await asyncio.wait_for(tools.run(session, call, vision=vision, save_dir=Path(folder) if vision else None), limit)
        except TimeoutError:
            return False, f"no answer after {limit:.0f} s", b""
        except Exception as exc:  # whatever the app's tool does not catch is an answer too
            return False, f"{type(exc).__name__}: {exc}", b""
        picture = Path(done.attachments[0].path).read_bytes() if done.attachments else b""
    return done.ok, str(done.output or done.error or ""), picture
