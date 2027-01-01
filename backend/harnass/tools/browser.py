"""A hidden browser that the model drives itself, on the project's own pages and its local dev servers.

Each session gets a browser of its own, with an empty profile in a temporary folder, never the user's.
The project's files are given out by a tiny server of the app on this computer, so a page cannot read a
file outside the project. Every request the page makes is held until the app has looked at it: only the
project, and the local dev servers the user started or allowed, get through. The browser closes when the
session is deleted, when the user stops the answer, when the model closes it, and when nobody used it for
a while.
"""

from __future__ import annotations

import asyncio
import difflib
import re
import time
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from harnass.engine.page_check import browser_env, served
from harnass.engine.rule_check import checks_something
from harnass.models import Attachment, SessionInfo, ToolCall, ToolExecutionResult
from harnass.runtime.devtools import BrowserError, StartError, find_browser, hidden_browser
from harnass.tools import browser_js as js
from harnass.tools.browser_actions import _LOADS, _NOT_OPENED, SOFTWARE_NOTE, _Run, check_arguments, rendering_note, report
from harnass.tools.browser_pages import (
    DATA_NOTE,
    BrowserRefused,
    Findings,
    _Open,
    _Page,
    _remember_place,
    address_of,
    allowed_request,
    project_file,
)

# The parts of the tool are in `browser_pages.py` and `browser_actions.py`. Others take all of it from here
__all__ = [
    "DATA_NOTE", "SOFTWARE_NOTE", "BrowserRefused", "BrowserState", "BrowserStep", "BrowserTab", "BrowserTools", "Findings",
    "address_of", "allowed_request", "check_arguments", "project_file", "rendering_note", "report",
]  # fmt: skip

IDLE_SECONDS = 300.0
_STEPS_KEPT = 100


# ---------------------------------------------------------------------------------------- what the user sees


class BrowserTab(BaseModel):
    title: str
    url: str
    current: bool


class BrowserStep(BaseModel):
    """One action of the model, for the Browser panel."""

    number: int
    action: str
    detail: str = ""
    ok: bool
    said: str = ""  # the beginning of what came back
    screenshot_id: str = ""
    at: float = 0.0


class BrowserState(BaseModel):
    """What the browser of a session did, for the Browser panel."""

    available: bool  # a browser was found on this computer
    enabled: bool  # the setting is on
    running: bool
    tabs: list[BrowserTab] = Field(default_factory=list)
    steps: list[BrowserStep] = Field(default_factory=list)
    screenshot_id: str = ""
    console: list[str] = Field(default_factory=list)
    checks: list[str] = Field(default_factory=list)  # what assert and measure found
    network: list[str] = Field(default_factory=list)  # requests that failed or were blocked
    verdict: str = ""  # what the checks of finished work made of it, the last time


# ---------------------------------------------------------------------------------------- the tool


class BrowserTools:
    """The browsers of all sessions, and what each one did."""

    def __init__(
        self,
        allowed_ports: Callable[[str], set[int]] = lambda session_id: set(),
        *,
        own_port: Callable[[str], int | None] = lambda session_id: None,
        enabled: Callable[[], bool] = lambda: True,
        idle_seconds: float = IDLE_SECONDS,
        gpu: Callable[[], bool] = lambda: False,
    ) -> None:
        self._allowed_ports = allowed_ports
        self.own_port = own_port  # of the dev server that a session started last
        self._enabled = enabled
        self._gpu = gpu
        self.idle_seconds = idle_seconds
        self._open: dict[str, _Open] = {}
        self._steps: dict[str, list[BrowserStep]] = {}
        self._checks: dict[str, list[str]] = {}
        self._shots: dict[str, str] = {}
        self._console: dict[str, list[str]] = {}
        self._network: dict[str, list[str]] = {}
        self._found: dict[str, Findings] = {}
        self._verdict: dict[str, str] = {}
        self._vision: dict[str, bool] = {}
        self._begun: set[asyncio.Task[Any]] = set()

    # ------------------------------------------------------------------ life of a browser

    def is_open(self, session_id: str) -> bool:
        return session_id in self._open

    def enabled(self) -> bool:
        return self._enabled()

    def profile_of(self, session_id: str) -> Path | None:
        """The temporary profile folder of a running browser, for tests."""
        opened = self._open.get(session_id)
        return opened.browser.profile if opened else None

    def process_of(self, session_id: str) -> asyncio.subprocess.Process | None:
        opened = self._open.get(session_id)
        return opened.browser.process if opened else None

    async def _start(self, session: SessionInfo) -> _Open:
        program = find_browser()
        if program is None:
            raise BrowserRefused("No browser was found on this computer. Chrome, Chromium, Edge or Brave is needed.")
        root = Path(session.workspace_root).resolve()
        stack = AsyncExitStack()
        try:
            address = await stack.enter_async_context(served(root))
            browser = await stack.enter_async_context(hidden_browser(program, browser_env(), gpu=self._gpu()))
        except BaseException:
            await stack.aclose()
            raise
        opened = _Open(session.id, root, stack, browser, address)
        opened.gpu = self._gpu()
        own_port = int(address.rsplit(":", 1)[1])
        opened.allowed = lambda: {own_port, *self._allowed_ports(session.id)}
        self._open[session.id] = opened
        opened.watchers[0] = asyncio.create_task(self._close_when_idle(opened))
        await self._new_page(opened)
        return opened

    async def _new_page(self, opened: _Open) -> _Page:
        tab = await opened.browser()
        page = _Page(tab, opened.allowed, opened.shown)
        tab.on_event = page.hear
        # Every request waits for the app first, also the first one of the page
        await tab.send("Fetch.enable", patterns=[{"urlPattern": "*"}])
        for part in ("Page", "Runtime", "Log", "Network"):
            await tab.send(f"{part}.enable")
        await tab.send("Page.addScriptToEvaluateOnNewDocument", source=js.WATCH)
        for method, params in (
            ("Emulation.setFocusEmulationEnabled", {"enabled": True}),
            ("Browser.setDownloadBehavior", {"behavior": "deny"}),
            ("Page.setDownloadBehavior", {"behavior": "deny"}),
        ):
            with suppress(BrowserError):
                await tab.send(method, wait=3.0, **params)
        opened.pages.append(page)
        opened.current = len(opened.pages) - 1
        return page

    async def _close_when_idle(self, opened: _Open) -> None:
        while self._open.get(opened.session_id) is opened:
            await asyncio.sleep(max(0.05, min(30.0, self.idle_seconds / 4)))
            if not opened.lock.locked() and time.monotonic() - opened.last_used > self.idle_seconds:
                await self.close(opened.session_id, "Closed after it was not used for a while.")

    def close_on(self, session_id: str, stop: asyncio.Event) -> None:
        """Close the browser of a session when this turn is stopped."""
        opened = self._open.get(session_id)
        if opened is None or id(stop) in opened.watchers:
            return

        async def wait() -> None:
            await stop.wait()
            await self.close(session_id, "Closed because the answer was stopped.")

        opened.watchers[id(stop)] = asyncio.create_task(wait())

    async def close(self, session_id: str, why: str = "") -> bool:
        """End the browser of a session, its server and its profile. Returns whether one was open."""
        opened = self._open.get(session_id)
        if opened is None:
            return False
        self._take(session_id, opened)
        del self._open[session_id]
        for task in opened.watchers.values():
            if task is not asyncio.current_task():
                task.cancel()
        with suppress(Exception):
            await opened.stack.aclose()
        if why:
            self._note(session_id, BrowserStep(number=self._next(session_id), action="close", ok=True, said=why, at=time.time()))
        return True

    async def close_all(self) -> None:
        for session_id in list(self._open):
            await self.close(session_id)

    def forget(self, session_id: str) -> None:
        """Forget what the browser of a deleted session did."""
        for kept in (self._steps, self._checks, self._shots, self._console, self._network, self._found, self._verdict):
            kept.pop(session_id, None)

    # ------------------------------------------------------------------ for the checks of finished work

    def _take(self, session_id: str, opened: _Open, *, loaded: bool = False) -> None:
        """Move what the pages said since the last time into the findings of this message."""
        found = self._found.setdefault(session_id, Findings())
        console = [line for page in opened.pages for line in page.console.take()]
        network = [line for page in opened.pages for line in page.network.take()]
        lost = [line for page in opened.pages for line in page.lost.take()]
        blocked = [line for page in opened.pages for line in page.blocked.take()]
        if loaded:
            found.opened()
        if opened.pages and (loaded or found.used):
            shown = opened.page
            found.place, found.answer = opened.place_of(shown.url), shown.answer
            found.late = shown.url != "about:blank" and not shown.loaded.is_set()
        found.lost, found.blocked = [*found.lost, *lost][-20:], list(dict.fromkeys([*found.blocked, *blocked]))[-20:]
        found.console = [*found.console, *(line for line in console if line.startswith(("error", "exception")))][-20:]
        found.network = [*found.network, *network][-20:]
        self._network[session_id] = [*self._network.get(session_id, []), *network][-60:]

    def findings(self, session_id: str) -> Findings:
        """What the browser showed since `clear_findings`, also what came after its last action."""
        if opened := self._open.get(session_id):
            self._take(session_id, opened)
        return self._found.setdefault(session_id, Findings())

    def clear_findings(self, session_id: str) -> None:
        """A new message of the user begins. What the pages said up to now stays with the panel."""
        if opened := self._open.get(session_id):
            for page in opened.pages:
                for log in (page.console, page.network, page.lost, page.blocked):
                    log.taken = len(log.lines)
        self._found[session_id] = Findings()

    def note_verdict(self, session_id: str, text: str) -> None:
        """What the checks of finished work made of the findings, for the panel."""
        self._verdict[session_id] = text

    def _later(self, work: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.ensure_future(work)
        self._begun.add(task)
        task.add_done_callback(self._begun.discard)

    # ------------------------------------------------------------------ what the panel shows

    def state(self, session_id: str, *, available: bool, enabled: bool) -> BrowserState:
        opened = self._open.get(session_id)
        tabs = (
            [BrowserTab(title=p.title, url=opened.shown(p.url), current=i == opened.current) for i, p in enumerate(opened.pages)]
            if opened
            else []
        )
        return BrowserState(
            available=available,
            enabled=enabled,
            running=opened is not None,
            tabs=tabs,
            steps=self._steps.get(session_id, [])[-_STEPS_KEPT:],
            screenshot_id=self._shots.get(session_id, ""),
            console=self._console.get(session_id, [])[-60:],
            checks=self._checks.get(session_id, [])[-20:],
            network=self._network.get(session_id, [])[-60:],
            verdict=self._verdict.get(session_id, ""),
        )

    def _next(self, session_id: str) -> int:
        steps = self._steps.get(session_id)
        return steps[-1].number + 1 if steps else 1

    def _note(self, session_id: str, step: BrowserStep) -> None:
        steps = self._steps.setdefault(session_id, [])
        steps.append(step)
        del steps[:-_STEPS_KEPT]

    # ------------------------------------------------------------------ what a model can see

    async def sees_pictures(self, model_id: str, models: Callable[[], Awaitable[list[Any]]]) -> bool:
        """Whether the model takes pictures. A model whose engine does not say gets text."""
        if model_id not in self._vision:
            try:
                found = next((m for m in await models() if m.model_id == model_id), None)
            except Exception:
                return False
            self._vision[model_id] = bool(found and found.supports_vision)
        return self._vision[model_id]

    # ------------------------------------------------------------------ one call

    async def run(
        self, session: SessionInfo, tc: ToolCall, *, vision: bool = False, save_dir: Path | None = None
    ) -> ToolExecutionResult:
        """Do one action of the model and return what it should know about it."""
        started = time.time()
        action = str(tc.argument("action") or "").strip().lower()
        attachments: list[Attachment] = []
        shot, broken = "", ""
        verdict: bool | None = None
        loads = action in _LOADS and (action != "new_tab" or bool(tc.argument("url")))  # an empty tab is no page
        try:
            if not self._enabled():
                raise BrowserRefused("The browser is switched off in the settings.")
            check_arguments(action, tc.arguments)
            if action == "close" and tc.argument("value") is None:
                closed = await self.close(session.id)
                output = "Closed the browser and its profile." if closed else "No browser was open."
            else:
                if action == "open" and (old := self._open.get(session.id)) and old.gpu != self._gpu():
                    await self.close(session.id, "Closed, because what draws the pages was changed in the settings.")
                opened = self._open.get(session.id) or await self._start(session)
                async with opened.lock:
                    opened.last_used = time.monotonic()
                    self._take(session.id, opened)  # what came up before this action
                    run = _Run(self, opened, tc.arguments, vision=vision, save_dir=save_dir)
                    output = await run.do(action)
                    attachments, shot, verdict = run.attachments, run.shot, run.verdict
                    opened.last_used = time.monotonic()
                    if self._open.get(session.id) is opened:
                        await _remember_place(opened)
                        self._take(session.id, opened, loaded=loads)
                        self._console[session.id] = [line for p in opened.pages for line in p.console.lines][-60:]
            ok, error = True, None
        except BrowserRefused as refused:
            ok, output, error = False, "", str(refused)
            broken = str(refused) if loads and str(refused).startswith(_NOT_OPENED) else ""
        except asyncio.CancelledError:
            self._later(self.close(session.id, "Closed because the answer was stopped."))
            raise
        except StartError as exc:
            await self.close(session.id)
            ok, output, error = False, "", f"The browser did not start: {exc}."
            broken = error
        except (BrowserError, OSError, TimeoutError) as exc:
            # A browser that does not answer is no use to anyone. The next call starts a fresh one
            await self.close(session.id)
            ok, output, error = False, "", f"The browser stopped answering ({exc}). It was closed; the next call starts a new one."
            broken = f"The browser stopped answering ({exc})."
        if shot:
            self._shots[session.id] = shot
        if ok and action in ("assert", "measure"):
            checks = self._checks.setdefault(session.id, [])
            checks.append(output.replace(DATA_NOTE, "").strip())
            del checks[:-20]
        if broken:
            self._found_nothing(session.id, broken, loads)
        self._found_after(session.id, action, ok, output, tc, verdict)
        detail = next((str(v) for k in ("url", "target", "text", "key", "code", "value") if (v := tc.arguments.get(k))), "")
        said = (output or error or "").strip().split("\n", 1)[0]
        self._note(
            session.id,
            BrowserStep(number=self._next(session.id), action=action or "?", detail=detail[:120], ok=ok, said=said[:200], screenshot_id=shot, at=started),
        )
        return ToolExecutionResult(
            tool_call_id=tc.id, tool_name=tc.name, ok=ok, output=output, error=error, attachments=attachments
        )

    def _found_nothing(self, session_id: str, why: str, loads: bool) -> None:
        """The newest look saw no page, so nobody can say that all is well."""
        if opened := self._open.get(session_id):
            self._take(session_id, opened)
        found = self._found.setdefault(session_id, Findings())
        if loads:
            found.opened()
        found.used, found.at, found.broken = True, time.time(), why

    def _found_after(self, session_id: str, action: str, ok: bool, output: str, tc: ToolCall, verdict: bool | None) -> None:
        """Keep the result of an assert or a measurement for the checks of finished work."""
        if not ok or action == "close":
            return
        found = self._found.setdefault(session_id, Findings())
        found.used, found.at = True, time.time()
        if action == "assert":
            code = str(tc.argument("code") or "").strip()
            found.asserts.pop(code, None)  # the newest last
            if verdict:  # the same question, asked rightly now
                found.asserts = {old: passed for old, passed in found.asserts.items() if passed or not _put_right(old, code)}
            if verdict is not None:  # else it only read a value
                found.asserts[code] = verdict
            if verdict and checks_something(code):
                found.proofs[code] = found.at
        elif action == "measure":
            found.measures = [*found.measures, output][-3:]
            found.gl = [line for line in output.splitlines() if line.startswith("WebGL:") and ("errors:" in line or " lost." in line)]


_COMPARED_RE = re.compile(r"[=!]==?|[<>]=?")


def _put_right(old: str, new: str) -> bool:
    """Whether an assert is an earlier one with a slip in it repaired, such as a wrong selector.

    One that now expects something else is another one: a page with 3 cards does not have 5.
    """
    before, after = (_COMPARED_RE.split(" ".join(code.split())) for code in (old, new))
    return before[1:] == after[1:] and difflib.SequenceMatcher(None, before[0], after[0]).ratio() >= 0.75
