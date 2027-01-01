"""The one place that starts a browser: for the model, for the look at a finished page, and for whatever comes next.

The app has one browser process. It starts with the first space that is opened and ends a little after the last one is
gone, see `IDLE_SECONDS`, or at once with the app. A space is a closed-off part of it: cookies, storage and pages of its
own, and a gate of its own (`browser_gate.py`), which is the only way from its pages to any server.

    async with runtime.space("chat 1", only_ports(lambda: {5173}), root=project) as space:
        space.decide = lambda page, event: True  # asked for every request, see `Space`
        tab = await space()

Which browser it is: the one that HARNASS_BROWSER names, else the app's own, else one that is installed here. One that
does not start is left out for a while, so that nobody waits for it again and again, and the next one is taken.

Two things follow from there being only one process. What draws the pages is decided at its start, so the first space
decides for all that come while it is open. A second process for that rare case would cost more memory than the whole
step saves, so the others get a line for the model instead (`Space.drawing_note`). And when the browser dies, it dies for
all: each space hears it once, whoever waits hears it at once, and the next space starts a new browser.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import tempfile
import time
from collections.abc import AsyncIterator, Callable, Coroutine, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from harnass.runtime import cdp
from harnass.runtime.browser_builds import BrowserBuilds, BuildError, BuildState
from harnass.runtime.browser_gate import (
    CHROMIUM_FEATURES_OFF,
    CHROMIUM_FLAGS,
    Allowed,
    Gate,
    auth_answer,
    context_options,
    fetch_options,
    file_allowed,
)
from harnass.runtime.cdp import BrowserError, Call, Connection, StartError, Tab
from harnass.runtime.devtools import FLAGS, GPU_FLAGS, SOFTWARE_FLAGS, _place_for, find_browser

#: What the user reads, and the model, when there is none
NO_BROWSER = "There is no browser for this yet. The app can get its own with one click in Settings"
#: How long the browser stays when nobody has a space. Opening the two pages of a check, then the browser of the model, and
#: looking again after a quick repair all happen within this time, so they share one start. A slow model on a laptop writes
#: longer than this, and there the memory, about 150 to 400 MB, is worth more than the second that a new start takes
IDLE_SECONDS = 20.0
#: How long a browser that did not start is left out. Each try can take `cdp.START_SECONDS`
LEFT_OUT_SECONDS = 300.0
#: The name of each temporary profile begins like this
PROFILE_PREFIX = "harnass-browser-"
#: Whether the gates ask for a secret, so that no other program of this computer can use them. If the trial in step 0.2
#: shows that WebSockets or workers do not get through with it, this is the switch
GATE_SECRET = True

_KNOWN_SECONDS = 5.0
_VIEW = {"width": 1280, "height": 720, "deviceScaleFactor": 0, "mobile": False}
# What a page may ask for. Where the first four may go decides the gate
_SCHEMES = ("http:", "https:", "ws:", "wss:", "data:", "blob:", "about:")
_NOT_FOR_THE_BROWSER = re.compile(
    r"^(?:LD_|GIO_|GTK_|GI_TYPELIB|GDK_|PYTHON|APPDIR|APPIMAGE|ARGV0)|TOKEN|SECRET|PASSWORD|_KEY$", re.I
)

_log = logging.getLogger(__name__)

# Gets the page that a request belongs to and the event `Fetch.requestPaused`. True lets it go out
Decide = Callable[[Tab | None, dict[str, Any]], bool]


def browser_env() -> dict[str, str]:
    """What the browser may know of the app's surroundings: no keys, and nothing that a packaged app sets for itself."""
    return {k: v for k, v in os.environ.items() if not _NOT_FOR_THE_BROWSER.search(k)}


def start_options(*, gpu: bool = False) -> list[str]:
    """What every browser of the app is started with. Each option is there once: where two name it, that of the gate counts."""
    found = {flag.partition("=")[0]: flag for flag in (*FLAGS, *(GPU_FLAGS if gpu else SOFTWARE_FLAGS), *CHROMIUM_FLAGS)}
    return [*found.values(), f"--disable-features={','.join(CHROMIUM_FEATURES_OFF)}"]


# ---------------------------------------------------------------- which browser


@dataclass(frozen=True)
class Found:
    """A browser that the app can start."""

    program: str
    source: Literal["chosen", "own", "installed"]
    version: str = ""  # empty until it has started once
    why: str = ""  # why it is this one, for the settings


def _candidates(builds: BrowserBuilds, *, without_own: bool = False) -> list[Found]:
    """The browsers that can be tried, the best one first."""
    if chosen := os.environ.get("HARNASS_BROWSER"):
        there = chosen != "off" and Path(chosen).exists()
        return [Found(chosen, "chosen", why="HARNASS_BROWSER names it.")] if there else []
    found = []
    if not without_own and (used := builds.used()):
        found.append(Found(str(used[1]), "own", used[0], "It is the app's own."))
    if installed := find_browser():
        found.append(Found(installed, "installed", why="It is installed on this computer, and the app has none of its own that works."))
    return found


def find(config_dir: Path) -> Found | None:
    """The browser that comes first here. Starts nothing, and knows nothing of one that does not start."""
    return next(iter(_candidates(BrowserBuilds(config_dir, start=_try, pins={}))), None)


async def _try(program: Path) -> str:
    """Start a browser once with one page, to see whether it works here. Returns what it calls itself."""
    profile = _new_profile(str(program))
    try:
        connection = await cdp.start(str(program), [*start_options(), "about:blank"], profile=profile, env=browser_env())
        try:
            tab = await connection.new_tab()
            if await tab.evaluate("1 + 1") != 2:
                raise StartError("its pages do not work", connection.last_words)
            return str(connection.version.get("product", ""))
        finally:
            await connection.close()
    finally:
        await asyncio.to_thread(_delete, profile)


def _new_profile(program: str) -> Path:
    return Path(tempfile.mkdtemp(prefix=PROFILE_PREFIX, dir=_place_for(program)))


def _delete(profile: Path) -> None:
    """Delete a profile. Windows holds on to the files of a program for a moment after its end."""
    for _ in range(20):
        shutil.rmtree(profile, ignore_errors=True)
        if not profile.exists():
            return
        time.sleep(0.1)
    _log.warning("The temporary folder of a browser could not be deleted: %s", profile)


# ---------------------------------------------------------------- the process


class _Process:
    """One browser, from the moment when somebody wants it until nothing is left of it."""

    def __init__(self, gpu: bool) -> None:
        self.gpu = gpu  # whether the graphics card draws
        self.spaces: set[Space] = set()
        self.found: Found | None = None
        self.profile: Path | None = None
        self.connection: Connection | None = None
        self.over = ""  # why it is at its end
        self.failed: StartError | None = None
        self.timer: asyncio.TimerHandle | None = None
        self.starting: asyncio.Task[None]
        # Whatever is checked has a session: pages, and what they start. With the page that it belongs to, if that is known
        self._sessions: dict[str, tuple[Space, Tab, Tab | None]] = {}

    def watch(self, space: Space, tab: Tab, page: Tab | None) -> None:
        self._sessions[tab.session] = space, tab, page

    def take(self, child: Tab) -> Sequence[Call] | None:
        """A page has started a worker or a frame. It is checked from its first request on. Windows are closed."""
        space = next((s for s in self.spaces if s.context_id and s.context_id == child.context), None)
        if space is None or child.kind == "page":
            return None
        page = child.opener
        while page is not None and page.kind != "page":
            page = page.opener
        self.watch(space, child, page)
        return [("Fetch.enable", fetch_options())]

    def hear(self, session: str, name: str, data: dict[str, Any]) -> None:
        if name == "Target.detachedFromTarget":
            self._sessions.pop(data.get("sessionId", ""), None)
        elif name.startswith("Fetch.") and (known := self._sessions.get(session)):
            space, tab, page = known
            space._check(name, tab, page, data)


class Space:
    """A closed-off part of the browser, for one chat or one check. Made by `BrowserRuntime.space`.

    Calling it opens an empty page. `decide` is asked about every request of its pages, and of their workers and frames,
    before it goes out, and may only look and note: nothing waits for it. Whatever it says, the space lets nothing through
    that `may` forbids, and the gate decides about the rest once more. `on_end` hears why, if the browser is gone while
    the space is open.
    """

    def __init__(self, owner: str, root: Path | None, gpu: bool, process: _Process, gate: Gate) -> None:
        self.owner = owner
        self.gate = gate
        self.gpu_asked = gpu
        self.context_id = ""
        self.tabs: list[Tab] = []
        self.ended = ""  # why it can't be used any more
        self.decide: Decide = lambda page, event: True
        self.on_end: Callable[[str], None] = lambda why: None
        self._root = root
        self._process = process

    async def __call__(self) -> Tab:
        """Open an empty page. Every request of it is checked. `on_event` of the page is free for whoever uses it."""
        tab = await self._new_tab()
        # The same size in every browser, and no page waits for the focus that another one has
        looks = (("Emulation.setDeviceMetricsOverride", _VIEW), ("Emulation.setFocusEmulationEnabled", {"enabled": True}))
        await asyncio.gather(*(tab.send(method, wait=3.0, **params) for method, params in looks), return_exceptions=True)
        self.tabs.append(tab)
        return tab

    async def close_tab(self, tab: Tab) -> None:
        if tab in self.tabs:
            self.tabs.remove(tab)
        await tab.close()

    def may(self, url: str) -> bool:
        """Whether a page may ask for this at all. Of the files of this computer, only those of the project."""
        if url.startswith("file:"):
            return self._root is not None and file_allowed(url, self._root)
        return url.startswith(_SCHEMES)

    @property
    def gpu(self) -> bool:
        """Whether the browser was started to draw with the graphics card. What really draws tells WebGL."""
        return self._process.gpu

    @property
    def drawing_note(self) -> str:
        """For whoever reads frame numbers, when another space had already decided what draws. Empty if all is as asked."""
        if self.gpu == self.gpu_asked:
            return ""
        other = "the graphics card" if self.gpu else "software"
        return f"Another chat had the browser open first, so it draws with {other}. Once that one is closed, opening the page again changes it."

    @property
    def alone(self) -> bool:
        """Whether nobody else has a part of the browser now, so that closing this one and opening a new one can change what draws."""
        return self._process.spaces <= {self}

    @property
    def found(self) -> Found | None:
        """Which browser it is."""
        return self._process.found

    @property
    def process(self) -> asyncio.subprocess.Process | None:
        """The browser, which all spaces share."""
        return self._process.connection.process if self._process.connection else None

    @property
    def profile(self) -> Path | None:
        """Its temporary folder, which all spaces share too."""
        return self._process.profile

    # ------------------------------------------------------------ for the runtime

    @property
    def _connection(self) -> Connection:
        if self.ended or self._process.connection is None:
            raise BrowserError(self.ended or "the browser has not started")
        return self._process.connection

    async def _open(self) -> None:
        """Wait for the browser and take a part of it."""
        await self.gate.__aenter__()
        await asyncio.wait({self._process.starting})
        if failed := self._process.failed:
            raise StartError(str(failed), failed.said, late=failed.late)
        said = await self._connection.send("Target.createBrowserContext", disposeOnDetach=True, **context_options(self.gate))
        self.context_id = said["browserContextId"]
        with suppress(BrowserError):
            await self._connection.send("Browser.setDownloadBehavior", wait=3.0, behavior="deny", browserContextId=self.context_id)
        if not self.gate.known.is_set():
            await self._show_the_secret()

    async def _show_the_secret(self) -> None:
        """Let the browser learn the secret of the gate. WebSockets and some workers can't be asked for it, see `auth_answer`."""
        usual, self.decide = self.decide, lambda page, event: event["request"]["url"] == self.gate.ready_url  # no icon for it
        tab = await self._new_tab()
        try:
            async with asyncio.timeout(_KNOWN_SECONDS):
                await tab.send("Page.navigate", url=self.gate.ready_url)
                await self.gate.known.wait()
        except TimeoutError:
            _log.warning("The browser did not come to its gate in time, so WebSockets may be refused")
        finally:
            await tab.close()
            self.decide = usual

    async def _new_tab(self) -> Tab:
        tab = await self._connection.new_tab(self.context_id)
        self._process.watch(self, tab, tab)
        await tab.send("Fetch.enable", **fetch_options())
        return tab

    def _check(self, name: str, tab: Tab, page: Tab | None, event: dict[str, Any]) -> None:
        number = event.get("requestId", "")
        if name == "Fetch.authRequired":
            tab.tell("Fetch.continueWithAuth", requestId=number, authChallengeResponse=auth_answer(self.gate, event))
        elif name == "Fetch.requestPaused":
            try:
                goes = self.decide(page, event) is True and self.may(event["request"]["url"])
            except Exception:  # a check that fails is a no
                _log.exception("It could not be found out whether a page may send a request")
                goes = False
            if goes:
                tab.tell("Fetch.continueRequest", requestId=number)
            else:
                tab.tell("Fetch.failRequest", requestId=number, errorReason="BlockedByClient")

    def _end(self, why: str) -> None:
        if self.ended:
            return
        self.ended = why
        try:
            self.on_end(why)
        except Exception:
            _log.exception("The end of the browser could not be taken")


# ---------------------------------------------------------------- the runtime


class AppBrowser(BaseModel):
    """Which browser the app uses, and how it stands with its own one. For the settings."""

    build: BuildState  # the app's own: its version, a newer one, a download that goes on and why the last one failed
    busy: bool = False  # it is being downloaded, tried or changed
    program: str = ""  # the browser that is used next, empty if there is none
    source: Literal["", "chosen", "own", "installed"] = ""
    version: str = ""
    why: str = ""  # why this one
    running: bool = False
    in_use: bool = False  # a chat or a check has a part of it, so its files can't be changed now


class BrowserRuntime:
    """The browser of the app. One for the app, and the only thing that starts one."""

    def __init__(self, config_dir: Path, *, builds: BrowserBuilds | None = None, idle_seconds: float = IDLE_SECONDS) -> None:
        self.builds = builds or BrowserBuilds(config_dir, start=_try)
        self.idle_seconds = idle_seconds
        self._process: _Process | None = None
        self._left_out: dict[tuple[str, bool], tuple[float, StartError]] = {}  # until when, by program and way of drawing
        self._versions: dict[str, str] = {}  # what the programs have called themselves
        self._download: asyncio.Task[None] | None = None
        self._changing = False
        self._closed = False
        self._begun: set[asyncio.Task[Any]] = set()
        self._cleaning: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------ which browser

    def available(self) -> bool:
        """Whether there is a browser that can be tried."""
        return self.which() is not None

    def which(self, *, gpu: bool = False) -> Found | None:
        """The browser that is used next, and why. Where none of them starts, the first one with the reason for that."""
        found = self._here()
        first = self._next(found, gpu)
        if first is None and found:
            first = replace(found[0], why=f"It does not start: {self._why_left_out(found[0], gpu)}.")
        return replace(first, version=first.version or self._versions.get(first.program, "")) if first else None

    def _here(self) -> list[Found]:
        return _candidates(self.builds, without_own=self._changing)

    def _next(self, found: list[Found], gpu: bool) -> Found | None:
        """The first one that has not failed lately."""
        return next((f for f in found if not self._why_left_out(f, gpu)), None)

    def _why_left_out(self, found: Found, gpu: bool) -> StartError | None:
        until, why = self._left_out.get((found.program, gpu), (0.0, None))
        return why if time.monotonic() < until else None

    def state(self) -> AppBrowser:
        """Cheap enough to ask every second."""
        found, process = self.which(), self._process
        return AppBrowser(
            build=self.builds.state(),
            busy=self._changing or (self._download is not None and not self._download.done()),
            **({"program": found.program, "source": found.source, "version": found.version, "why": found.why} if found else {}),
            running=process is not None,
            in_use=process is not None and bool(process.spaces),
        )

    # ------------------------------------------------------------ the app's own one

    def start_download(self) -> None:
        """Get the app's own browser in the background, or try the one that is here again. Only for a click of the user.

        How it goes is in `state`.
        """
        if self._changing or self._closed:
            raise BuildError("It is being changed at the moment.")
        if reason := self.builds.state().why_not:
            raise BuildError(reason)
        if self._download is None or self._download.done():
            self._download = self._soon(self._get())

    async def _get(self) -> None:
        try:
            await self.builds.fetch()
        except BuildError as exc:  # `state` says it too
            _log.warning("The app's own browser could not be had: %s", exc)
        finally:
            self._left_out.clear()

    async def stop_download(self) -> None:
        if self._download is not None and not self._download.done():
            self._download.cancel()
            await asyncio.wait({self._download})

    async def change_build(self, *, remove: bool) -> None:
        """Remove the app's own browser, or go back to the version before."""
        process = self._process
        if self.state().busy:
            raise BuildError("It is being downloaded, tried or changed at the moment.")
        if process is not None and process.spaces and (process.found is None or process.found.source == "own"):
            raise BuildError("A chat or a check is using the browser at the moment. Close it there first.")
        self._changing = True
        try:
            if process is not None and not process.spaces:
                self._end(process, "the app's browser was changed in the settings")
            if self._cleaning:
                await asyncio.wait(set(self._cleaning))
            await asyncio.to_thread(self.builds.remove if remove else self.builds.go_back)
        finally:
            self._changing = False
            self._left_out.clear()

    # ------------------------------------------------------------ spaces

    @asynccontextmanager
    async def space(
        self, owner: str, allowed: Allowed = lambda host, port: False, *, root: Path | None = None, gpu: bool = False
    ) -> AsyncIterator[Space]:
        """Open a closed-off part of the browser. The browser is started if it does not run.

        `allowed(host, port)` says where its pages may go, see `Gate`. Of the files of this computer they can load those
        below `root`, and without it none. `gpu` asks for drawing with the graphics card.
        """
        space = self._join(owner, allowed, root, gpu)
        opening = self._soon(space._open())
        try:
            await asyncio.shield(opening)
            yield space
        finally:
            space.ended = space.ended or "it was closed"
            leaving = self._soon(self._leave(space, opening))
            if opening.done():  # else whoever wanted it is gone already, and waits for nothing
                await asyncio.shield(leaving)

    def _join(self, owner: str, allowed: Allowed, root: Path | None, gpu: bool) -> Space:
        """Take the browser that runs or is just starting, or begin to start one. Without waiting, so that nobody comes between."""
        if self._closed:
            raise BrowserError("the app is closing")
        process = self._process
        if process is not None and not process.spaces and not self._fits(process, gpu):
            self._end(process, "another one was wanted")
            process = None
        if process is None:
            process = self._process = _Process(gpu)
            process.starting = self._soon(self._start(process))
        if process.timer is not None:
            process.timer.cancel()
            process.timer = None
        space = Space(owner, root, gpu, process, Gate(allowed, secret=GATE_SECRET))
        process.spaces.add(space)
        return space

    def _fits(self, process: _Process, gpu: bool) -> bool:
        """Whether a browser that nobody uses is the one that would be started now."""
        if process.gpu != gpu:
            return False
        first = self.which(gpu=gpu)
        return process.found is None or (first is not None and first.program == process.found.program)

    async def _leave(self, space: Space, opening: asyncio.Task[None]) -> None:
        """Close the part of the browser. After the last one, the browser has its time to go."""
        process, answers = space._process, True
        await asyncio.wait({opening})
        process.spaces.discard(space)
        if space.context_id and process.connection and not process.over:
            try:
                await process.connection.send("Target.disposeBrowserContext", wait=3.0, browserContextId=space.context_id)
            except BrowserError:
                answers = False
        await space.gate.close()
        if process.over or process.spaces:
            return
        if process.timer is not None:
            process.timer.cancel()
        wait = self.idle_seconds if answers else 0.0
        process.timer = asyncio.get_running_loop().call_later(wait, self._end, process, "nobody used it any more")

    # ------------------------------------------------------------ the process

    async def _start(self, process: _Process) -> None:
        """Start the browser that comes first, or the next one if it does not start."""
        failed: StartError | None = None
        second_try = True
        try:
            while found := self._next(self._here(), process.gpu):
                try:
                    await self._launch(process, found)
                    return
                except BrowserError as exc:
                    failed = exc if isinstance(exc, StartError) else StartError(str(exc))
                    _log.warning("The browser %s does not start: %s. %s", found.program, failed, failed.said[-500:])
                if found.source == "own" and second_try and not failed.late:
                    second_try = False
                    with suppress(BuildError):  # it finds out whether the copy is broken. Then the version before takes over
                        await self.builds.try_out()
                        continue
                self._left_out[found.program, process.gpu] = time.monotonic() + LEFT_OUT_SECONDS, failed
            first = next(iter(self._here()), None)
            process.failed = failed or (first and self._why_left_out(first, process.gpu)) or StartError("there is none")
        except OSError as exc:  # no room for its folder
            process.failed = StartError(exc.strerror or str(exc))
        finally:
            if process.connection is None:
                self._end(process, str(process.failed or "it did not start"))

    async def _launch(self, process: _Process, found: Found) -> None:
        profile = _new_profile(found.program)
        try:
            options = [*start_options(gpu=process.gpu), "about:blank"]
            connection = await cdp.start(found.program, options, profile=profile, env=browser_env())
            if connection.ended:
                raise StartError(connection.ended, connection.last_words)
        except BaseException:
            self._soon(asyncio.to_thread(_delete, profile))
            raise
        if name := re.search(r"/([\d.]+)", str(connection.version.get("product", ""))):
            self._versions[found.program] = name[1]
        connection.on_event, connection.on_child = process.hear, process.take
        connection.on_end = lambda why: self._died(process, why)
        process.found, process.profile, process.connection = found, profile, connection

    def _died(self, process: _Process, why: str) -> None:
        if not process.over:
            said = process.connection.last_words if process.connection else ""
            _log.warning("The browser is gone, %d had a part of it: %s. %s", len(process.spaces), why, said[-500:])
            self._end(process, why)

    def _end(self, process: _Process, why: str) -> None:
        """End a browser. Nobody has to wait for it: the next one has a folder and a connection of its own."""
        if process.over:
            return
        process.over = why
        if self._process is process:
            self._process = None
        if process.timer is not None:
            process.timer.cancel()
        for space in list(process.spaces):
            space._end(why)
        cleaning = self._soon(self._clean(process))
        self._cleaning.add(cleaning)
        cleaning.add_done_callback(self._cleaning.discard)

    async def _clean(self, process: _Process) -> None:
        process.starting.cancel()  # which does nothing when it has started
        await asyncio.wait({process.starting})
        if process.connection is not None:
            await process.connection.close()
        for space in list(process.spaces):
            await space.gate.close()
        if process.profile is not None:
            await asyncio.to_thread(_delete, process.profile)

    async def close(self) -> None:
        """End everything at once, also what is only starting or downloading. Nothing can be opened after that."""
        self._closed = True
        await self.stop_download()
        if self._process is not None:
            self._end(self._process, "the app is closing")
        while self._begun:
            await asyncio.wait(set(self._begun))

    def _soon(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        """Begin something and hold on to it. Its mistakes are for whoever waits for it, if anybody does."""
        task = asyncio.ensure_future(work)
        self._begun.add(task)
        task.add_done_callback(self._done)
        return task

    def _done(self, task: asyncio.Task[None]) -> None:
        self._begun.discard(task)
        if not task.cancelled() and (problem := task.exception()) and not isinstance(problem, BrowserError):
            _log.error("Something went wrong with the browser", exc_info=problem)
