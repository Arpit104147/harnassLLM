"""The one browser of the app: closed-off spaces in one process, its start and its end, and what it does when it breaks.

What a test needs that runs in both kinds of browser understands the stand-in of `fakes/cdp_flat.py` too.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import stat
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx
import pytest

from harnass.config import HarnessConfig
from harnass.engine.page_check import look
from harnass.runtime import browser_gate, browser_runtime, cdp
from harnass.runtime.browser_builds import BrowserBuilds, BuildError
from harnass.runtime.browser_gate import only_ports
from harnass.runtime.browser_runtime import BrowserRuntime, Space, find, start_options
from harnass.runtime.cdp import BrowserError, StartError, Tab
from tests.fakes.gate_pages import Site, Trap, wanted
from tests.real_browser import missing
from tests.test_in_a_real_browser import _still_there

FAKE = Path(__file__).parent / "fakes" / "cdp_flat.py"
STAND_IN = f'exec "{sys.executable}" "{FAKE}" "$@"'
not_on_windows = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in is a shell script, which Windows does not start")


def _program(place: Path, *lines: str) -> Path:
    """A program that notes its number in `starts`, and then does this."""
    place.parent.mkdir(parents=True, exist_ok=True)
    place.write_text("\n".join(["#!/bin/sh", f'echo $$ >> "{_starts(place)}"', *lines, ""]))
    place.chmod(place.stat().st_mode | stat.S_IXUSR)
    return place


def _starts(program: Path) -> Path:
    return program.with_name("starts")


def _started(program: Path) -> list[int]:
    """The numbers of the processes that this program was started as."""
    return [int(line) for line in _starts(program).read_text().split()] if _starts(program).exists() else []


@pytest.fixture(autouse=True)
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder for temporary files, so that a test sees what is left there."""
    place = tmp_path / "temporary"
    place.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(place))
    return place


@pytest.fixture
def stand_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if sys.platform == "win32":
        pytest.skip("the stand-in is a shell script, which Windows does not start")
    program = _program(tmp_path / "bin" / "browser", STAND_IN)
    monkeypatch.setenv("HARNASS_BROWSER", str(program))
    monkeypatch.setenv("FAKE_CDP_LOADS", "1")
    return program


@pytest.fixture(params=["stand-in", "real"])
def browser(request: pytest.FixtureRequest) -> str:
    """Which browser the test runs in."""
    request.getfixturevalue("real_browser" if request.param == "real" else "stand_in")
    return request.param


@pytest.fixture
async def runtime(tmp_path: Path, folder: Path) -> AsyncIterator[BrowserRuntime]:
    """The runtime of an app. When it is closed nothing may be left: no task, no gate, no folder."""
    before = asyncio.all_tasks()
    made = BrowserRuntime(tmp_path / "config", idle_seconds=0.3)
    yield made
    await made.close()
    await asyncio.sleep(0)
    assert asyncio.all_tasks() - before - {asyncio.current_task()} == set()
    assert list(folder.glob("harnass-browser-*")) == [] and not browser_gate._gates


async def _until(there: Callable[[], object], seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while not there():
        assert time.monotonic() < end, "It did not come"
        await asyncio.sleep(0.02)


def _gone(number: int) -> bool:
    with suppress(ProcessLookupError):
        os.kill(number, 0)
        return False
    return True


async def _state(space: Space) -> dict[str, Any]:
    """All that the stand-in knows."""
    return await space._connection.send("Fake.state")


async def _show(tab: Tab, url: str) -> None:
    await tab.send("Page.navigate", url=url)
    for _ in range(100):
        if await tab.evaluate("document.readyState") in ("complete", None):  # the stand-in has no such thing
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{url} did not load")


@pytest.fixture
def opens(runtime: BrowserRuntime) -> Callable[..., Any]:
    """Open a space. Where the real browser does not start, the test is left out, or fails on GitHub."""

    def go(owner: str = "chat", *ports: int, **more: Any) -> Any:
        return _Try(runtime.space(owner, only_ports(lambda: set(ports)), **more))

    return go


class _Try:
    def __init__(self, space: Any) -> None:
        self._space = space

    async def __aenter__(self) -> Space:
        try:
            return await self._space.__aenter__()
        except StartError as exc:
            missing(f"the browser does not work here: {exc}. {exc.said[-500:]}")

    async def __aexit__(self, *why: Any) -> Any:
        return await self._space.__aexit__(*why)


# ---------------------------------------------------------------------------------------- one process, closed-off spaces


async def test_two_chats_do_not_see_each_others_cookies_and_storage(browser: str, opens: Any) -> None:
    async with Site() as site, opens("one", site.port) as one, opens("two", site.port) as two:
        tabs = {name: await space() for name, space in (("one", one), ("two", two))}
        for name, tab in tabs.items():
            await _show(tab, f"{site.address}/")
            await tab.evaluate(f"document.cookie = 'who={name}'")
            await tab.evaluate(f"localStorage.setItem('who', '{name}')")
        for name, tab in tabs.items():
            assert await tab.evaluate("document.cookie") == f"who={name}"
            assert await tab.evaluate("localStorage.getItem('who')") == name
        assert one.process and one.process is two.process and one.profile == two.profile  # in one browser
        async with opens("one", site.port) as again:  # what a chat leaves is gone when it opens the browser anew
            await _show(tab := await again(), f"{site.address}/")
            assert await tab.evaluate("document.cookie") == "" and await tab.evaluate("localStorage.getItem('who')") is None
        assert await tabs["two"].evaluate("document.cookie") == "who=two"  # closing one leaves the others alone
        assert again.ended == "it was closed"
        with pytest.raises(BrowserError, match="it was closed"):
            await again()


async def test_a_page_check_while_a_chat_has_the_browser_starts_no_second_one(
    browser: str, opens: Any, runtime: BrowserRuntime, tmp_path: Path, folder: Path
) -> None:
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "index.html").write_text("<!doctype html><title>x</title><link rel=icon href='data:,'><h1>Hi</h1>\n<script>console.error('boom') // LOG boom\n</script>")
    async with opens("chat") as space:
        tab = await space()
        before = space.process
        report = await look(tmp_path / "project", "index.html", runtime)
        assert report and "index.html line 2: boom" in report.mistakes
        assert space.process is before and before.returncode is None and runtime._process.spaces == {space}
        assert len(list(folder.glob("harnass-browser-*"))) == 1
        assert await tab.evaluate("1") in (1, None) and not space.ended
        if browser == "stand-in":
            assert len(_started(Path(os.environ["HARNASS_BROWSER"]))) == 1


async def test_a_killed_browser_comes_back_with_the_next_call(browser: str, opens: Any, runtime: BrowserRuntime) -> None:
    heard: list[tuple[str, str]] = []
    async with opens("one") as one, opens("two") as two:
        for space in (one, two):
            space.on_end = lambda why, name=space.owner: heard.append((name, why))
        tab, other = await one(), await two()
        waits = asyncio.create_task(other.evaluate("new Promise(() => {})" if browser == "real" else "fake.silence()", wait=30))
        await other.evaluate("1")
        began, first, profile = time.monotonic(), one.process, one.profile
        assert first and profile
        first.kill()
        with pytest.raises(BrowserError, match="the browser"):
            await waits
        assert time.monotonic() - began < 5
        await _until(lambda: len(heard) == 2)
        why = "the browser ended with code -9" if sys.platform != "win32" else heard[0][1]
        assert heard == [("one", why), ("two", why)] or heard == [("two", why), ("one", why)]
        await _until(lambda: not {one.gate.port, two.gate.port} & browser_gate._gates)  # they lead nowhere any more
        for broken in (one(), tab.evaluate("1")):
            with pytest.raises(BrowserError, match="the browser"):
                await broken
        async with opens("one") as new:
            assert new.process is not first and new.process and new.process.returncode is None
            assert await (await new()).send("Page.getNavigationHistory")
            await _until(lambda: not profile.exists())
            if sys.platform == "linux":  # what the killed one had started is gone too
                await _until(lambda: not _still_there(first.pid, profile))
    assert len(heard) == 2  # once, and not again when the space is closed


@pytest.mark.parametrize("path", ["/port", "/socket", "/worker"])
async def test_no_page_gets_past_the_gate_of_its_space(real_browser: str, opens: Any, path: str) -> None:
    """With the gate alone: here the space lets every request go out to it. All tries are in `test_gate_in_a_browser.py`."""
    async with Trap() as trap, Site(trap.port) as site, opens("chat", site.port) as space:
        assert space.gate.known.is_set()
        space.may = lambda url: True
        tab = await space()
        await tab.send("Page.navigate", url=f"{site.address}{path}")
        for _ in range(200):
            if await tab.evaluate("document.title") == "done":
                break
            await asyncio.sleep(0.1)
        said = await tab.evaluate("window.said")
        assert "reached" not in said.values() and trap.came == [], (said, trap.came)
        assert await tab.evaluate("document.title") == "done", said
        refused = {(note.host, note.port, note.kind) for note in space.gate.refused}
        assert wanted(path, trap.port) <= refused, (said, refused)


# ---------------------------------------------------------------------------------------- what a page may ask for


async def test_every_request_is_decided_and_goes_through_the_gate(browser: str, opens: Any) -> None:
    asked: list[str] = []
    async with Trap() as trap, Site(trap.port) as site, opens("chat", site.port) as space:
        tab = await space()

        def decide(page: Tab | None, event: dict[str, Any]) -> bool:
            assert page is tab
            asked.append(event["request"]["url"])
            return "secret" not in asked[-1]

        space.decide = decide
        await _show(tab, f"{site.address}/page")
        assert f"{site.address}/page" in asked
        assert any(head.startswith("GET /page ") for head in site.asked)
        await tab.send("Page.navigate", url=f"{site.address}/secret")
        assert not any("/secret" in head for head in site.asked)  # whoever uses the space said no
        await tab.send("Page.navigate", url=f"http://127.0.0.1:{trap.port}/")
        await _until(lambda: space.gate.refused)
        assert trap.came == [] and space.gate.refused[0].port == trap.port  # and here the gate


async def test_only_files_of_the_project_are_loaded(browser: str, opens: Any, tmp_path: Path, runtime: BrowserRuntime) -> None:
    root = tmp_path / "project"
    (root / "sub").mkdir(parents=True)
    icon = "<!doctype html><title>x</title><link rel=icon href='data:,'><h1>Hi</h1>"
    (tmp_path / "lib.js").write_text("window.lib = 1")
    (root / "own.js").write_text("window.own = 1;\nconsole.error('own runs') // LOG own runs\n")
    (root / ".env").write_text("KEY=1")
    (root / "index.html").write_text(f"{icon}<script src='own.js'></script><img src='../lib.png'>")
    (root / "outside.html").write_text(f"{icon}<script src='../lib.js'></script>")
    (root / "module.html").write_text(f'{icon}<script type="module" src="own.js"></script>')
    report = await look(root, "index.html", runtime)
    assert report and "own.js line 2: own runs" in report.mistakes
    assert not any("lib.png" in line for line in report.mistakes)  # nobody can say that it is missing
    assert await look(root, "outside.html", runtime) is None  # it may work for the user, and here it can't
    report = await look(root, "module.html", runtime)
    assert report and report.mistakes[0].startswith("With a double click nothing starts") and "own.js line 2: own runs" in report.mistakes
    async with opens("chat", root=root) as space, opens("other") as without:
        for name, goes in (("own.js", True), (".env", False), ("../lib.js", False)):
            assert space.may((root / name).resolve().as_uri()) is goes
        assert not without.may((root / "own.js").as_uri())
        assert not space.may("chrome://version") and not space.may("ftp://127.0.0.1/") and space.may("data:,x")
        tab = await space()  # nobody decides about its requests here, and it holds all the same
        assert "errorText" not in await tab.send("Page.navigate", url=(root / "index.html").as_uri())
        for name in (".env", "../lib.js"):
            refused = await tab.send("Page.navigate", url=(root / name).resolve().as_uri())
            assert "ERR_BLOCKED_BY_CLIENT" in refused["errorText"]


async def test_what_a_page_starts_is_checked_from_its_first_request(stand_in: Path, opens: Any) -> None:
    asked: list[tuple[Tab | None, str]] = []
    async with opens("chat") as space:
        tab = await space()
        space.decide = lambda page, event: not asked.append((page, event["request"]["url"])) and "good" in event["request"]["url"]
        for word in ("worker", "iframe", "window"):
            await tab.evaluate(f'fake.{word}("http://good.test/{word}")')
            await tab.evaluate(f'fake.{word}("http://bad.test/{word}")')
        await _until(lambda: len(asked) == 4)
        got_out = [url for target in (await _state(space))["targets"] for url in target["got_out"]]
        assert sorted(got_out) == ["http://good.test/iframe", "http://good.test/worker"]  # and no window ever
        assert {page for page, _ in asked} == {tab}


async def test_a_check_that_fails_is_a_no(stand_in: Path, opens: Any, caplog: pytest.LogCaptureFixture) -> None:
    async with Site() as site, opens("chat", site.port) as space:
        tab = await space()
        space.decide = lambda page, event: 1 / 0 > 0
        assert "BLOCKED" in (await tab.send("Page.navigate", url=f"{site.address}/"))["errorText"]
        assert site.asked == [] and "could not be found out" in caplog.text


async def test_the_gate_knows_the_browser_and_nobody_else(stand_in: Path, opens: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async with Site() as site, opens("chat", site.port) as space:
        assert space.gate.known.is_set()
        context = (await _state(space))["contexts"][space.context_id]
        assert context["proxy"] == f"http://{space.gate.address}" and context["bypass"] == "<-loopback>"
        async with httpx.AsyncClient(proxy=f"http://{space.gate.address}", trust_env=False) as other:
            assert (await other.get(f"{site.address}/")).status_code == 407
        assert site.asked == []
    monkeypatch.setattr(browser_runtime, "GATE_SECRET", False)  # the switch for after the trial
    async with Site() as site, opens("chat", site.port) as space:
        assert space.gate.known.is_set()
        await _show(await space(), f"{site.address}/")
        assert sum(asked.startswith("GET / ") for asked in site.asked) == 1  # the browser may ask for an icon too


# ---------------------------------------------------------------------------------------- start and end


async def test_nothing_of_it_stays(browser: str, opens: Any, runtime: BrowserRuntime, folder: Path) -> None:
    async with opens("one") as one, opens("two") as two:
        await asyncio.gather(one(), two(), two())
        process, profile = one.process, one.profile
        assert process and profile and profile.parent == folder
        if sys.platform == "linux":
            assert _still_there(process.pid, profile)
    await _until(lambda: process.returncode is not None and not profile.exists())
    if sys.platform == "linux":
        await _until(lambda: not _still_there(process.pid, profile))


async def test_it_ends_a_little_after_the_last_space(stand_in: Path, opens: Any, runtime: BrowserRuntime, folder: Path) -> None:
    async with opens("one") as one:
        first = one.process
    assert runtime.state().running and not runtime.state().in_use
    async with opens("two") as two:  # within the time, so it is the same one
        assert two.process is first
        await asyncio.sleep(0.5)
        assert first.returncode is None  # it stays as long as somebody has a space
        assert runtime.state().in_use
    await _until(lambda: first.returncode is not None)
    await _until(lambda: not list(folder.iterdir()))
    assert not runtime.state().running and len(_started(stand_in)) == 1
    async with opens("three") as three:
        assert three.process is not first


async def test_a_space_that_is_opened_while_the_browser_ends_gets_a_new_one(stand_in: Path, opens: Any, runtime: BrowserRuntime) -> None:
    async with opens("one") as one:
        first = one.process
    runtime._end(runtime._process, "nobody used it any more")
    async with opens("two") as two:
        assert two.process is not first and await (await two()).send("Page.getNavigationHistory")
        await _until(lambda: first.returncode is not None)
        assert two.process.returncode is None
    assert len(_started(stand_in)) == 2


async def test_many_at_once_share_one_start(stand_in: Path, opens: Any) -> None:
    async def one(number: int) -> int:
        async with opens(f"chat {number}") as space:
            await space()
            return space.process.pid

    assert len(set(await asyncio.gather(*(one(number) for number in range(8))))) == 1
    assert len(_started(stand_in)) == 1


async def test_whoever_gives_up_leaves_nothing_and_ends_nothing_for_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stand_in: Path, runtime: BrowserRuntime, folder: Path
) -> None:
    slow = _program(tmp_path / "slow" / "browser", "sleep 0.3", STAND_IN)
    monkeypatch.setenv("HARNASS_BROWSER", str(slow))

    async def wants(name: str) -> int:
        async with runtime.space(name) as space:
            return space.process.pid

    alone = asyncio.create_task(wants("alone"))
    await asyncio.sleep(0.1)
    alone.cancel()
    began = time.monotonic()
    with pytest.raises(asyncio.CancelledError):
        await alone
    assert time.monotonic() - began < 0.2  # it does not wait for the start
    first, second = asyncio.create_task(wants("first")), asyncio.create_task(wants("second"))
    await asyncio.sleep(0.05)
    first.cancel()
    assert await second == _started(slow)[0]  # the start that the first one began goes on for all
    await _until(lambda: not runtime.state().running and not list(folder.iterdir()))
    assert len(_started(slow)) == 1 and _gone(_started(slow)[0])
    assert not browser_gate._gates


async def test_a_space_that_is_given_up_while_it_is_made_leaves_no_context(
    stand_in: Path, opens: Any, runtime: BrowserRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = asyncio.Event()

    async def wants() -> None:
        async with runtime.space("given up"):
            await asyncio.sleep(60)

    async with opens("stays") as stays:
        for steps in range(12):
            given_up = asyncio.create_task(wants())
            await asyncio.sleep(steps * 0.003)
            given_up.cancel()
            await asyncio.wait({given_up})
        sends = stays._connection.send

        async def says(method: str, **more: Any) -> Any:
            answer = asyncio.ensure_future(sends(method, **more))
            if method == "Target.createBrowserContext":
                await asyncio.sleep(0)  # the browser is just about to make it
                asked.set()
            return await answer

        monkeypatch.setattr(stays._connection, "send", says)
        given_up = asyncio.create_task(wants())
        await asked.wait()
        given_up.cancel()
        await asyncio.wait({given_up})
        await _until(lambda: runtime._process.spaces == {stays} and not runtime._begun)
        state = await _state(stays)
        assert set(state["contexts"]) == {"usual", stays.context_id}
        assert [target for target in state["targets"] if not target["closed"] and target["context"] != "usual"] == []
        assert browser_gate._gates == {stays.gate.port}


async def test_the_app_does_not_wait_for_a_browser_that_says_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stand_in: Path, folder: Path
) -> None:
    silent = _program(tmp_path / "silent" / "browser", "sleep 30")
    monkeypatch.setenv("HARNASS_BROWSER", str(silent))
    runtime = BrowserRuntime(tmp_path / "config")
    waits = asyncio.create_task(runtime.space("chat").__aenter__())
    await _until(lambda: _started(silent))
    began = time.monotonic()
    await runtime.close()
    assert time.monotonic() - began < 3 and _gone(_started(silent)[0]) and list(folder.iterdir()) == []
    with pytest.raises(BrowserError, match="the app is closing"):
        await waits


@pytest.mark.parametrize("moment", [0.0, 0.05, 0.25, 0.45])
async def test_the_app_ends_in_the_middle_of_a_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stand_in: Path, folder: Path, moment: float
) -> None:
    slow = _program(tmp_path / "slow" / "browser", "sleep 0.2", STAND_IN)
    monkeypatch.setenv("HARNASS_BROWSER", str(slow))
    runtime = BrowserRuntime(tmp_path / "config")

    async def wants() -> str:
        try:
            async with runtime.space("chat") as space:
                await asyncio.sleep(30 if not space.ended else 0)
        except BrowserError as exc:
            return str(exc)
        return "open"

    waits = asyncio.create_task(wants())
    await asyncio.sleep(moment)
    await runtime.close()
    with suppress(TimeoutError):
        assert await asyncio.wait_for(waits, 1.0) in ("the app is closing", "the browser was closed")
    with pytest.raises(BrowserError, match="the app is closing"):
        async with runtime.space("late"):
            pass
    assert list(folder.iterdir()) == [] and all(_gone(number) for number in _started(slow))
    assert not browser_gate._gates and not runtime._begun


async def test_a_browser_that_closes_no_space_is_ended_at_once(stand_in: Path, opens: Any, monkeypatch: pytest.MonkeyPatch, runtime: BrowserRuntime) -> None:
    runtime.idle_seconds = 60
    async with opens("chat") as space:
        first, sends = space.process, space._connection.send

        async def deaf(method: str, **more: Any) -> Any:
            if method == "Target.disposeBrowserContext":
                raise BrowserError("no answer")
            return await sends(method, **more)

        monkeypatch.setattr(space._connection, "send", deaf)
    await _until(lambda: first.returncode is not None)


@pytest.mark.filterwarnings("error")
async def test_asyncio_has_nothing_to_complain_about(stand_in: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    loop = asyncio.get_running_loop()
    loop.set_debug(True)
    loop.slow_callback_duration = 5  # how fast this computer is, is not the question
    runtime = BrowserRuntime(tmp_path / "config", idle_seconds=0.05)
    async with runtime.space("one") as one, runtime.space("two") as two:
        await asyncio.gather(one(), two())
        one.process.kill()
        await _until(lambda: one.ended and two.ended)
    async with runtime.space("three"):
        pass
    for moment in (0.0, 0.01, 0.1):
        given_up = asyncio.create_task(runtime.space("four").__aenter__())
        await asyncio.sleep(moment)
        given_up.cancel()
    await runtime.close()
    gc.collect()
    assert [record.getMessage() for record in caplog.records if record.name == "asyncio"] == []


# ---------------------------------------------------------------------------------------- what draws


async def test_the_first_space_decides_what_draws_and_the_others_are_told(stand_in: Path, opens: Any, runtime: BrowserRuntime) -> None:
    async with opens("software") as software:
        assert not software.gpu and software.drawing_note == ""
        async with opens("card", gpu=True) as card:
            assert card.process is software.process and card.gpu_asked and not card.gpu
            assert card.drawing_note.startswith("Another chat had the browser open first, so it draws with software.")
            assert not card.alone
        assert software.alone and software.found.source == "chosen"
        arguments = (await _state(software))["arguments"]
        assert set(browser_runtime.SOFTWARE_FLAGS) <= set(arguments) and "--enable-gpu" not in arguments
    async with opens("card", gpu=True) as card:  # nobody had the other one any more
        assert card.process is not software.process and card.gpu and card.drawing_note == ""
        assert set(browser_runtime.GPU_FLAGS) <= set((await _state(card))["arguments"])
        async with opens("software") as software:
            assert "draws with the graphics card" in software.drawing_note
    assert len(_started(stand_in)) == 2


def test_each_option_is_given_once() -> None:
    for gpu in (False, True):
        options = start_options(gpu=gpu)
        names = [option.partition("=")[0] for option in options]
        assert len(names) == len(set(names))
        assert set(browser_gate.CHROMIUM_FLAGS) <= set(options)
        assert f"--disable-features={','.join(browser_gate.CHROMIUM_FEATURES_OFF)}" in options and "--headless=new" in options
        assert not any("no-sandbox" in option or "remote-debugging" in option for option in options)


def test_the_browser_learns_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OPENAI_API_KEY", "MY_TOKEN", "LD_LIBRARY_PATH", "PYTHONPATH"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("LANG_OF_A_PAGE", "x")
    assert "LANG_OF_A_PAGE" in browser_runtime.browser_env()
    assert not {"OPENAI_API_KEY", "MY_TOKEN", "LD_LIBRARY_PATH", "PYTHONPATH"} & set(browser_runtime.browser_env())


# ---------------------------------------------------------------------------------------- which browser, and one that does not start


def _own(config: Path, version: str, *lines: str) -> Path:
    """A copy of the app's own browser that has started before."""
    place = config / "browsers" / "chromium" / version
    program = _program(place / "shell" / "browser", *lines)
    (place / ".works").write_text(json.dumps({"program": "shell/browser", "said": "x"}))
    return program


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Chrome is installed on this computer."""
    program = _program(tmp_path / "usr" / "google-chrome", STAND_IN)
    monkeypatch.delenv("HARNASS_BROWSER")
    monkeypatch.setattr(browser_runtime, "find_browser", lambda: str(program))
    return program


@not_on_windows
async def test_the_order_of_the_browsers(tmp_path: Path, installed: Path, monkeypatch: pytest.MonkeyPatch, runtime: BrowserRuntime) -> None:
    config = tmp_path / "config"
    found = runtime.which()
    assert found and (found.program, found.source, found.version) == (str(installed), "installed", "") and "none of its own" in found.why
    async with runtime.space("chat"):
        pass
    assert runtime.which().version == "159.0.0.0"  # which it has said itself now
    own = _own(config, "159.0.1.1", STAND_IN)
    found = runtime.which()
    assert found and (found.program, found.source, found.version) == (str(own), "own", "159.0.1.1")
    async with runtime.space("chat") as space:  # the other one was still there, but nobody had it
        assert space.process.pid == _started(own)[0]
    chosen = _program(tmp_path / "chosen" / "browser", STAND_IN)
    monkeypatch.setenv("HARNASS_BROWSER", str(chosen))
    assert runtime.which().source == "chosen" and find(config).program == str(chosen)
    monkeypatch.setenv("HARNASS_BROWSER", "own")
    assert [found.source for found in runtime._here()] == ["own"]
    own.unlink()
    assert runtime.which() is None  # the installed one is not taken in its place
    for nothing in ("off", str(tmp_path / "gone")):
        monkeypatch.setenv("HARNASS_BROWSER", nothing)
        assert runtime.which() is None and not runtime.available() and find(config) is None
        with pytest.raises(StartError, match="there is none"):
            async with runtime.space("chat"):
                pass


@not_on_windows
async def test_one_that_does_not_start_is_left_out_for_a_while(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime: BrowserRuntime, installed: Path
) -> None:
    broken = _program(tmp_path / "broken" / "browser", "echo 'No usable sandbox!' >&2", "exit 3")
    monkeypatch.setenv("HARNASS_BROWSER", str(broken))

    async def fails(**more: Any) -> None:
        with pytest.raises(StartError, match="code 3") as caught:
            async with runtime.space("chat", **more):
                pass
        assert "No usable sandbox!" in caught.value.said

    await asyncio.gather(fails(), fails(), fails())
    await fails()
    assert len(_started(broken)) == 1  # nobody tried again
    assert runtime.available() and "It does not start: the browser ended with code 3" in runtime.which().why
    await fails(gpu=True)  # a setting that changes how it is started
    assert len(_started(broken)) == 2
    monkeypatch.setattr(browser_runtime.time, "monotonic", lambda now=time.monotonic: now() + 301)
    await fails()
    assert len(_started(broken)) == 3


@not_on_windows
async def test_the_version_before_takes_over_and_then_the_installed_one(
    tmp_path: Path, runtime: BrowserRuntime, installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config"
    old, new = _own(config, "158.0.1.1", STAND_IN), _own(config, "159.0.1.1", "echo broken >&2", "exit 1")
    async with runtime.space("chat") as space:
        assert space.process.pid == _started(old)[-1]
    assert runtime.builds.program() == old and len(_started(new)) == 2  # the start, and the try that finds out more
    assert "It does not start" in runtime.state().build.problem and runtime.which().version == "158.0.1.1"
    old.unlink()
    async with runtime.space("chat") as space:
        assert space.process.pid == _started(installed)[-1]
    assert runtime.which().source == "installed"


@not_on_windows
async def test_a_busy_computer_is_no_reason_to_give_a_copy_up(
    tmp_path: Path, runtime: BrowserRuntime, installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = _own(tmp_path / "config", "159.0.1.1", "sleep 30")
    start = cdp.start

    async def impatient(program: str, *args: Any, **more: Any) -> cdp.Connection:
        monkeypatch.setattr(cdp, "START_SECONDS", 0.5 if program == str(own) else 12.0)
        return await start(program, *args, **more)

    monkeypatch.setattr(cdp, "start", impatient)
    async with runtime.space("chat") as space:
        assert space.process.pid == _started(installed)[0]
    assert len(_started(own)) == 1 and runtime.builds.program() == own  # it is tried again later
    await _until(lambda: _gone(_started(own)[0]))


@not_on_windows
async def test_trying_a_copy_opens_a_page_too(tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    program = _program(tmp_path / "browser", STAND_IN)
    with pytest.raises(StartError, match="its pages do not work"):  # the stand-in can't count
        await browser_runtime._try(program)
    monkeypatch.setattr(Tab, "evaluate", lambda self, code: asyncio.sleep(0, 2))
    assert await browser_runtime._try(program) == "HeadlessChrome/159.0.0.0"
    assert list(folder.iterdir()) == [] and all(_gone(number) for number in _started(program))


# ---------------------------------------------------------------------------------------- the routes of the settings


class _Builds(BrowserBuilds):
    """The app's own browser, without the internet: `fetch` brings a copy when it is let go."""

    def __init__(self, config: Path) -> None:
        super().__init__(config, start=browser_runtime._try)
        self.config, self.go, self.fetched, self.fails = config, asyncio.Event(), 0, ""

    async def fetch(self, engine: str = "chromium", on_progress: Any = None) -> Path:
        self.fetched += 1
        now = self._free(engine)
        now.step, now.error = "downloading", ""
        try:
            await self.go.wait()
            if self.fails:
                now.error = self.fails
                raise BuildError(self.fails)
            return _own(self.config, f"159.0.1.{self.fetched}", STAND_IN)
        finally:
            now.step = ""


@pytest.fixture
async def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    from harnass.server import create_app

    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "config", auto_index_graph=False)
    monkeypatch.delenv("HARNASS_BROWSER")
    monkeypatch.setattr(browser_runtime, "find_browser", lambda: None)
    made = create_app(config, auth_token="right")
    made.state.bundle.browser_runtime.builds = _Builds(tmp_path / "config")
    made.state.bundle.browser_runtime.idle_seconds = 0.05
    async with made.router.lifespan_context(made):
        yield made
    assert not made.state.bundle.browser_runtime._begun


@pytest.fixture
async def client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    headers = {"Authorization": "Bearer right"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers) as made:
        yield made


@not_on_windows
async def test_the_settings_get_the_browser_go_back_and_remove_it(app: Any, client: httpx.AsyncClient, tmp_path: Path) -> None:
    runtime: BrowserRuntime = app.state.bundle.browser_runtime
    builds: Any = runtime.builds
    state = (await client.get("/browser")).json()
    assert (state["program"], state["source"], state["busy"], state["running"]) == ("", "", False, False)
    assert state["build"]["newest"] and state["build"]["size"] > 50_000_000 and builds.fetched == 0  # nothing comes by itself
    assert (await client.post("/browser/back")).status_code == 409
    assert (await client.post("/browser/download")).json()["busy"] is True
    assert (await client.post("/browser/download")).json()["busy"] is True  # a second click changes nothing
    await asyncio.sleep(0)
    assert builds.fetched == 1 and (await client.get("/browser")).json()["build"]["step"] == "downloading"
    refused = await client.delete("/browser")
    assert refused.status_code == 409 and "at the moment" in refused.json()["detail"]
    stopped = (await client.delete("/browser/download")).json()
    assert (stopped["busy"], stopped["build"]["step"], stopped["build"]["error"], stopped["source"]) == (False, "", "", "")
    builds.go.set()
    for version in ("159.0.1.2", "159.0.1.3"):
        await client.post("/browser/download")
        await _until(lambda: not runtime.state().busy)
        state = (await client.get("/browser")).json()
        assert (state["source"], state["version"]) == ("own", version) and state["why"] == "It is the app's own."
    async with runtime.space("chat") as space:
        refused = await client.delete("/browser")
        assert refused.status_code == 409 and "Close it there first" in refused.json()["detail"]
        assert (await client.get("/browser")).json()["in_use"] is True and not space.ended
    process = space.process
    back = (await client.post("/browser/back")).json()
    assert back["version"] == "159.0.1.2" and process.returncode is not None  # it was ended before its files went
    assert (await client.delete("/browser")).json()["program"] == ""
    assert list((tmp_path / "config" / "browsers" / "chromium").iterdir()) == []


@not_on_windows
async def test_a_download_that_fails_says_why_and_may_be_tried_again(app: Any, client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime: BrowserRuntime = app.state.bundle.browser_runtime
    builds: Any = runtime.builds
    builds.fails = "The disk is full. Make some room and try again."
    builds.go.set()
    await client.post("/browser/download")
    await _until(lambda: not runtime.state().busy)
    assert (await client.get("/browser")).json()["build"]["error"] == builds.fails
    runtime._left_out["x", False] = time.monotonic() + 99, StartError("x")
    builds.fails = ""
    await client.post("/browser/download")
    await _until(lambda: not runtime.state().busy)
    assert runtime.which().source == "own" and not runtime._left_out  # one that did not start gets a new try
    monkeypatch.setattr(builds, "_pins", {})
    refused = await client.post("/browser/download")
    assert refused.status_code == 409 and "no such browser" in refused.json()["detail"]


async def test_the_routes_want_the_password(app: Any) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as nobody:
        for method, path in (("GET", "/browser"), ("POST", "/browser/download"), ("DELETE", "/browser/download"), ("POST", "/browser/back"), ("DELETE", "/browser")):
            assert (await nobody.request(method, path)).status_code == 401


@not_on_windows
async def test_the_app_ends_its_browser_and_its_download(tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from harnass.server import create_app

    program = _program(tmp_path / "bin" / "browser", STAND_IN)
    monkeypatch.setenv("HARNASS_BROWSER", str(program))
    made = create_app(HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "config", auto_index_graph=False))
    runtime: BrowserRuntime = made.state.bundle.browser_runtime
    runtime.builds = _Builds(tmp_path / "config")
    async with made.router.lifespan_context(made):
        async with runtime.space("chat"):
            pass
        runtime.start_download()
        assert runtime.state().running and runtime.state().busy
    assert not runtime.state().running and not runtime.state().busy and _gone(_started(program)[0]) and list(folder.iterdir()) == []
