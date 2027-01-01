"""The line to a browser: pipe, socket file and port, many pages over one connection, and what a page starts itself."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from harnass.engine.page_check import browser_env
from harnass.runtime import cdp
from harnass.runtime.cdp import BrowserError, Connection, Frames, StartError, Tab, ZeroByte, masked
from harnass.runtime.devtools import FLAGS, SOFTWARE_FLAGS
from tests.real_browser import missing


FAKE = str(Path(__file__).parent / "fakes" / "cdp_flat.py")
WAYS = ["pipe", "port", *(["socket"] if hasattr(asyncio, "start_unix_server") else [])]


# ---------------------------------------------------------------- how messages are packed


def _server_frame(data: bytes, first: int = 0x81) -> bytes:
    size = len(data)
    long = bytes([size]) if size < 126 else b"\x7e" + size.to_bytes(2, "big") if size < 2**16 else b"\x7f" + size.to_bytes(8, "big")
    return bytes([first]) + long + data


def test_the_examples_of_rfc_6455(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cdp.os, "urandom", lambda size: bytes.fromhex("37fa213d")[:size])
    assert Frames().pack(b"Hello") == bytes.fromhex("818537fa213d7f9f4d5158")
    assert Frames().pack(b"Hello", Frames.PONG) == bytes.fromhex("8a8537fa213d7f9f4d5158")
    wire = Frames()
    assert wire.take(bytes.fromhex("810548656c6c6f")) == [b"Hello"]
    assert wire.take(bytes.fromhex("010348656c") + bytes.fromhex("80026c6f")) == [b"Hello"]
    assert wire.take(bytes.fromhex("890548656c6c6f")) == [] and wire.reply() == bytes.fromhex("8a8537fa213d7f9f4d5158")
    assert wire.take(bytes.fromhex("827e0100") + bytes(256)) == [bytes(256)]
    assert wire.take(bytes.fromhex("827f0000000000010000") + bytes(65536)) == [bytes(65536)]


@pytest.mark.parametrize(("size", "head"), [(0, 2), (125, 2), (126, 4), (65_535, 4), (65_536, 10), (1_000_003, 10)])
def test_every_length_has_its_own_head(size: int, head: int) -> None:
    data = os.urandom(size)
    sent = Frames().pack(data)
    mask, body = sent[head : head + 4], sent[head + 4 :]
    assert len(sent) == head + 4 + size and sent[1] & 0x80
    assert body == bytes(b ^ mask[i % 4] for i, b in enumerate(data)) and masked(body, mask) == data
    assert Frames().take(_server_frame(data)) == [data]


def test_messages_arrive_cut_anywhere() -> None:
    long = b"z" * 200
    stream = _server_frame(b"one") + _server_frame(long[:150], 0x01) + _server_frame(b"", 0x89) + _server_frame(long[150:], 0x80) + _server_frame(b"")
    pipe = b"one\0" + long + b"\0\0"
    for step in (1, 2, 3, 7, 128, 999):
        frames, zero = Frames(), ZeroByte()
        assert [m for at in range(0, len(stream), step) for m in frames.take(stream[at : at + step])] == [b"one", long, b""]
        assert [m for at in range(0, len(pipe), step) for m in zero.take(pipe[at : at + step])] == [b"one", long, b""]
        assert len(frames.reply()) == 6  # the ping in the middle was answered


@pytest.mark.parametrize(
    "wrong",
    [
        b"\xc1\x00",  # an extension that nobody agreed on
        b"\x81\x80\x00\x00\x00\x00",  # a browser does not mask
        b"\x80\x00",  # the end of a message that never began
        b"\x01\x00\x81\x00",  # a new message in the middle of another
        b"\x09\x00",  # a ping in fragments
        b"\x89\x7e\x00\x7e",  # a ping that is too long
        b"\x83\x00",  # kinds that do not exist
        b"\x8b\x00",
        b"\x81\x7f\xff" + bytes(7),  # a length below zero
    ],
)
def test_what_is_no_websocket_is_refused(wrong: bytes) -> None:
    with pytest.raises(cdp._Garbled):
        Frames().take(wrong)


def test_a_goodbye_is_answered_and_ends_it() -> None:
    wire = Frames()
    assert wire.take(_server_frame(b"\x03\xe8bye", 0x88) + _server_frame(b"late")) == [] and wire.over
    assert wire.reply()[:2] == b"\x88\x82"


def test_a_message_that_is_too_large_is_left_out_and_not_kept() -> None:
    """A page can print as much as it likes into its console."""
    frames, zero = Frames(largest=100), ZeroByte(largest=100)
    big = b"b" * 101
    for stream in (_server_frame(big), _server_frame(big, 0x01) + _server_frame(b"", 0x80), b"".join(
        _server_frame(b"b" * 60, first) for first in (0x01, 0x00, 0x80)
    )):  # fmt: skip
        assert frames.take(stream + _server_frame(b"next")) == [b"next"]
    for at in range(0, 5000, 50):
        assert frames.take((_server_frame(b"c" * 5000)[:4] if not at else b"") + b"c" * 50) == []
        assert zero.take(b"c" * 50) == []
        assert len(frames._buffer) < 100 and sum(map(len, zero._parts)) <= 100
    assert frames.take(_server_frame(b"next")) == [b"next"] and zero.take(b"\0next\0") == [b"next"]


# ---------------------------------------------------------------- with a stand-in browser


@pytest.fixture
async def connect(tmp_path: Path) -> AsyncIterator[Callable[..., Any]]:
    """Start the stand-in and connect to it this way."""
    opened: list[Connection] = []
    processes: list[asyncio.subprocess.Process] = []

    async def go(way: str = "pipe") -> Connection:
        if way == "pipe":
            connection = await cdp.over_pipe(sys.executable, [FAKE])
        elif way == "port":
            connection = await cdp.over_own_port(sys.executable, [FAKE, f"--user-data-dir={tmp_path}"], profile=tmp_path)
        else:
            file = tmp_path / "s"
            processes.append(await asyncio.create_subprocess_exec(sys.executable, FAKE, f"--unix-socket={file}"))
            while not file.exists():
                await asyncio.sleep(0.01)
            connection = await cdp.over_socket(file)
        opened.append(connection)
        return connection

    yield go
    for connection in opened:
        await connection.close()
    for process in processes:
        process.kill()
        await process.wait()


async def _targets(connection: Connection) -> dict[str, dict[str, Any]]:
    return {t["url"]: t for t in (await connection.send("Fake.state"))["targets"]}


def _lines(tab: Tab) -> list[str]:
    """What the page writes into its console from now on."""
    lines: list[str] = []
    tab.on_event = lambda name, data: lines.append(data["args"][0]["value"]) if name == "Runtime.consoleAPICalled" else None
    return lines


async def _wait_for(is_so: Callable[[], Any]) -> None:
    async with asyncio.timeout(5):
        while not is_so():
            await asyncio.sleep(0.005)


@pytest.mark.parametrize("way", WAYS)
async def test_two_pages_over_one_connection(connect: Callable[..., Any], way: str) -> None:
    connection = await connect(way)
    assert connection.way == way and (await connection.send("Browser.getVersion"))["product"].startswith("HeadlessChrome/")
    first, second = await connection.new_tab(), await connection.new_tab()
    everything: list[tuple[str, str]] = []
    connection.on_event = lambda session, name, data: everything.append((session, name))
    one, two = _lines(first), _lines(second)
    said = await asyncio.gather(*(tab.evaluate(f'fake.say("{tab.target} {n}")') for n in range(20) for tab in (first, second)))
    assert said == [None] * 40
    assert one == [f"{first.target} {n}" for n in range(20)] and two == [f"{second.target} {n}" for n in range(20)]
    assert set(everything) == {(first.session, "Runtime.consoleAPICalled"), (second.session, "Runtime.consoleAPICalled")}
    with pytest.raises(BrowserError, match="wasn't found"):
        await connection.send("Nothing.likeThis")


@pytest.mark.parametrize("way", WAYS)
async def test_large_messages_both_ways_at_once(connect: Callable[..., Any], way: str) -> None:
    connection = await connect(way)
    tab, other = await connection.new_tab(), await connection.new_tab()
    script = "ä" * 1_000_000  # twelve times as much on the way, as JSON writes it
    answers = await asyncio.gather(
        tab.evaluate("fake.text(30000000)"),
        other.send("Page.addScriptToEvaluateOnNewDocument", source=script),
        tab.evaluate("fake.text(3)"),
    )
    assert len(answers[0]) == 30_000_000 and answers[1:] == [{"identifier": "1000000"}, "xxx"]


async def test_contexts_are_named_and_closed_pages_say_so(connect: Callable[..., Any]) -> None:
    connection = await connect()
    context = (await connection.send("Target.createBrowserContext"))["browserContextId"]
    tab, other = await connection.new_tab(context), await connection.new_tab()
    assert (tab.context, other.context, tab.kind, tab.opener) == (context, "usual", "page", None)
    waits = asyncio.create_task(tab.evaluate("fake.silence()"))
    await tab.evaluate("fake.text(1)")
    await connection.send("Target.disposeBrowserContext", browserContextId=context)
    with pytest.raises(BrowserError, match="the page was closed"):
        await waits
    with pytest.raises(BrowserError, match="the page was closed"):
        await tab.evaluate("1")
    await other.close()
    assert other.ended and not connection.ended and connection._tabs == {}
    await other.close()  # it is gone already


async def test_a_page_that_crashes_ends_only_its_own_waiting(connect: Callable[..., Any]) -> None:
    connection = await connect()
    tab, other = await connection.new_tab(), await connection.new_tab()
    waits, goes_on = (asyncio.create_task(t.evaluate("fake.silence()", wait=30)) for t in (tab, other))
    began = time.monotonic()
    with pytest.raises(BrowserError, match="the page crashed"):
        await tab.evaluate("fake.crash()", wait=30)
    with pytest.raises(BrowserError, match="the page crashed"):
        await waits
    with pytest.raises(BrowserError, match="the page crashed"):  # it is known, so nobody waits for it
        await tab.evaluate("1", wait=30)
    assert time.monotonic() - began < 5 and tab.crashed and not tab.ended
    assert await other.evaluate("fake.text(2)") == "xx" and not goes_on.done()
    tab.on_event = lambda name, data: asyncio.ensure_future(tab.send("Fetch.continueRequest", requestId=data["requestId"])) if "requestId" in data else None
    await tab.send("Page.navigate", url="http://127.0.0.1:1/")  # it comes back with the next page
    assert not tab.crashed and await tab.evaluate("fake.text(2)") == "xx"
    goes_on.cancel()


async def test_a_crash_that_only_the_browser_tells(connect: Callable[..., Any]) -> None:
    connection = await connect()
    tab = await connection.new_tab()
    waits = asyncio.create_task(tab.evaluate("fake.silence()", wait=30))
    await asyncio.sleep(0)
    connection._hear(json.dumps({"method": "Target.targetCrashed", "params": {"targetId": tab.target}}).encode())
    await asyncio.wait({waits}, timeout=5)
    assert str(waits.exception()) == "the page crashed"


@pytest.mark.parametrize("way", ["pipe", "port"])
async def test_a_browser_that_dies_ends_all_waiting_at_once(connect: Callable[..., Any], way: str) -> None:
    connection = await connect(way)
    tabs = [await connection.new_tab() for _ in range(2)]
    gone: list[Any] = []
    tabs[0].on_event = lambda name, data: gone.append((name, data))
    waits = [asyncio.create_task(tab.evaluate("fake.silence()", wait=30)) for tab in tabs]
    await tabs[1].evaluate("fake.text(1)")
    began = time.monotonic()
    connection.process.kill()
    for wait in waits:
        with pytest.raises(BrowserError, match=r"the browser ended with code -?\d+"):
            await wait
    assert time.monotonic() - began < 2
    assert gone == [("Inspector.detached", {"reason": connection.ended})]
    with pytest.raises(BrowserError, match="the browser ended"):
        await connection.send("Browser.getVersion")


async def test_the_end_is_heard_once_and_a_word_to_a_page_waits_for_nothing(connect: Callable[..., Any]) -> None:
    connection = await connect()
    heard: list[str] = []
    connection.on_end = heard.append
    tab = await connection.new_tab()
    tab.tell("Runtime.evaluate", expression="fake.exit(7, \"bye\")")
    await _wait_for(lambda: heard)
    tab.tell("Runtime.evaluate", expression="1")  # and nothing happens
    await connection.close()
    assert heard == ["the browser ended with code 7"]


async def test_no_answer_is_said_and_leaves_nothing_behind(connect: Callable[..., Any]) -> None:
    connection = await connect()
    tab = await connection.new_tab()
    with pytest.raises(BrowserError, match="no answer to Runtime.evaluate"):
        await tab.evaluate("fake.silence()", wait=0.05)
    assert connection._waiting == {} and await tab.evaluate("fake.text(1)") == "x"


async def test_a_listener_that_fails_does_not_end_the_line(connect: Callable[..., Any]) -> None:
    connection = await connect()
    tab = await connection.new_tab()

    def fail(*_: Any) -> None:
        raise KeyError("a mistake")

    tab.on_event = connection.on_event = fail
    await tab.evaluate('fake.say("a")')
    assert await tab.evaluate("fake.text(1)") == "x"


@pytest.mark.parametrize("way", WAYS)
async def test_a_slow_listener_lets_the_browser_wait_and_keeps_nothing(connect: Callable[..., Any], way: str) -> None:
    """60 MB of events for a listener that is slow at first: they stay with the browser until they are taken."""
    connection = await connect(way)
    tab = await connection.new_tab()
    most, count = 0, 0

    def slowly(name: str, data: dict[str, Any]) -> None:
        nonlocal most, count
        count += 1
        most = max(most, len(connection._reader._buffer))
        if count < 5:
            time.sleep(0.05)

    tab.on_event = slowly
    await tab.evaluate("fake.flood(3000, 20000)", wait=30)
    assert count == 3000 and most < 4_000_000


async def test_a_browser_that_reads_nothing_gets_nothing_more() -> None:
    """Orders do not pile up for it, and nobody waits longer than asked."""
    connection = await cdp.over_pipe(sys.executable, ["-c", "import time; time.sleep(30)"])
    try:
        for _ in range(5):
            with pytest.raises(BrowserError, match="no answer"):
                await connection.send("Page.enable", wait=0.05, text="x" * 1_000_000)
        assert connection._writer.transport.get_write_buffer_size() < 2_000_000
    finally:
        await connection.close()


async def test_the_pipe_ends_with_the_connection_and_no_other_program_holds_it(connect: Callable[..., Any], tmp_path: Path) -> None:
    connection = await connect()
    state = await connection.send("Fake.state")
    assert not [a for a in state["arguments"] if a.startswith("--remote-debugging-port")]  # so there is no port to find
    # Programs that the app starts meanwhile, also carelessly, do not keep the pipe open
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], close_fds=False)
    try:
        connection._writer.close()  # as when the app is killed: nobody ends the browser, only its pipe is gone
        assert await asyncio.wait_for(connection.process.wait(), 5) == 0
    finally:
        other.kill()
        other.wait()


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="only Linux shows the open files of a program")
async def test_the_browser_gets_two_descriptors_and_nothing_else(connect: Callable[..., Any], tmp_path: Path) -> None:
    with (tmp_path / "secret").open("w") as file:
        os.set_inheritable(file.fileno(), True)
        connection = await connect()
        pid = (await connection.send("Fake.state"))["pid"]
        assert pid == connection.process.pid  # the shell became the browser
        fds = {int(p.name): os.readlink(p) for p in Path(f"/proc/{pid}/fd").iterdir()}
    assert fds[0] == fds[1] == "/dev/null" and fds[3].startswith("pipe:") and fds[4].startswith("pipe:") and fds[3] != fds[4]
    assert not [place for place in fds.values() if "secret" in place]
    ours = [os.readlink(p) for p in Path("/proc/self/fd").iterdir() if p.is_symlink()]
    assert ours.count(fds[3]) == ours.count(fds[4]) == 1  # only our own end of each


def _ports_of(group: int) -> set[str]:
    """The ports at which the programs of this group listen. Only Linux can say that."""
    listening = {}
    for table in (t for name in ("tcp", "tcp6") if (t := Path("/proc/net", name)).exists()):
        for line in table.read_text().splitlines()[1:]:
            facts = line.split()
            if facts[3] == "0A":
                listening[f"socket:[{facts[9]}]"] = facts[1]
    found = set()
    for folder in Path("/proc").glob("[0-9]*"):
        with suppress(OSError):
            if os.getpgid(int(folder.name)) == group:
                found |= {listening[place] for fd in (folder / "fd").iterdir() if (place := os.readlink(fd)) in listening}
    return found


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux shows who listens at a port")
async def test_through_a_pipe_there_is_no_port_to_find(connect: Callable[..., Any]) -> None:
    assert _ports_of((await connect("pipe")).process.pid) == set()
    assert len(_ports_of((await connect("port")).process.pid)) == 1  # the way of today, which every program can join


# ---------------------------------------------------------------- what a page starts itself


async def test_windows_that_nobody_wants_are_closed_before_they_load(connect: Callable[..., Any]) -> None:
    connection = await connect()
    tab = await connection.new_tab()
    await tab.evaluate('fake.window("http://127.0.0.1:9/secret?a=1")')
    await tab.evaluate('fake.worker("http://127.0.0.1:9/worker.js")')
    await tab.evaluate('fake.iframe("http://localhost:9/frame.html")')
    found = await _targets(connection)
    window, worker, frame = (found[f"http://{place}"] for place in ("127.0.0.1:9/secret?a=1", "127.0.0.1:9/worker.js", "localhost:9/frame.html"))
    assert window["closed"] and window["got_out"] == []
    assert window["heard_while_held"] == ["Fetch.enable"]  # a real one may still begin to load while it closes
    # A page waits for its workers and frames, so these run. They go through the proxy of their context
    assert not worker["held"] and worker["got_out"] and not frame["held"] and frame["got_out"]
    assert list(connection._tabs.values()) == [tab] and not connection._unclaimed


async def test_what_a_page_starts_can_be_taken_and_checked_from_its_first_request(connect: Callable[..., Any]) -> None:
    connection = await connect()
    context = (await connection.send("Target.createBrowserContext"))["browserContextId"]
    tab = await connection.new_tab(context)
    taken: list[Tab] = []
    asked: list[tuple[str, str]] = []

    def take(child: Tab) -> list[cdp.Call]:
        taken.append(child)
        child.on_event = lambda name, data: asked.append((child.kind, data["request"]["url"])) if name == "Fetch.requestPaused" else None
        return [("Fetch.enable", {"patterns": [{"urlPattern": "*"}]}), ("Network.enable", {})]

    connection.on_child = take
    await tab.evaluate('fake.window("http://127.0.0.1:9/window")')
    await tab.evaluate('fake.worker("http://127.0.0.1:9/worker.js")')
    await _wait_for(lambda: len(asked) == 2)
    window, worker = taken
    assert [(t.kind, t.context, t.opener) for t in taken] == [("page", context, tab), ("worker", context, tab)]
    assert asked == [("page", "http://127.0.0.1:9/window"), ("worker", "http://127.0.0.1:9/worker.js")]
    found = await _targets(connection)
    for url in ("http://127.0.0.1:9/window", "http://127.0.0.1:9/worker.js"):
        assert found[url]["got_out"] == []  # held by the check, until somebody lets it go on
        assert found[url]["heard_while_held"] == ["Target.setAutoAttach", "Fetch.enable", "Network.enable", "Runtime.runIfWaitingForDebugger"]
    await worker.send("Fetch.continueRequest", requestId="start")
    await window.send("Fetch.failRequest", requestId="start", errorReason="BlockedByClient")
    await worker.evaluate('fake.worker("http://127.0.0.1:9/inner.js")')  # a worker of a worker is announced too
    await _wait_for(lambda: len(taken) == 3)
    assert taken[2].opener is worker and taken[2].parent == worker.session
    await tab.close()
    assert worker.ended and taken[2].ended and not window.ended  # a window lives on without the page that opened it
    found = await _targets(connection)
    assert found["http://127.0.0.1:9/worker.js"]["got_out"] and not found["http://127.0.0.1:9/window"]["got_out"]


async def test_a_page_goes_on_when_nobody_can_take_what_it_starts(connect: Callable[..., Any]) -> None:
    connection = await connect()
    tab = await connection.new_tab()

    def fail(child: Tab) -> None:
        raise ValueError("a mistake")

    connection.on_child = fail
    await tab.evaluate('fake.worker("http://127.0.0.1:9/worker.js")')
    assert not (await _targets(connection))["http://127.0.0.1:9/worker.js"]["held"]


async def test_the_empty_page_of_the_start_is_nobodys(connect: Callable[..., Any]) -> None:
    connection = await connect()
    taken: list[Tab] = []
    connection.on_child = lambda child: taken.append(child)  # type: ignore[func-returns-value]
    tabs = await asyncio.gather(*(connection.new_tab() for _ in range(3)))  # at once, also the first time
    targets = (await connection.send("Fake.state"))["targets"]
    assert taken == [] and len({t.target for t in tabs}) == 3
    assert [t["id"] for t in targets if t["closed"] or t["held"]] == [] and len(targets) == 4


async def test_a_browser_that_announces_nothing(connect: Callable[..., Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """As long as it can open a page and attach to it, that is enough."""
    monkeypatch.setattr(cdp, "_HOLD", ("Target.unknown", {}))
    connection = await connect()
    tab = await connection.new_tab()
    assert await tab.evaluate("fake.text(1)") == "x"


# ---------------------------------------------------------------- starting


async def test_start_gives_the_version_or_says_why_not(tmp_path: Path) -> None:
    connection = await cdp.start(sys.executable, [FAKE], profile=tmp_path)
    assert connection.version["product"] == "HeadlessChrome/159.0.0.0" and connection.way == "pipe"
    await connection.close()
    assert connection.process.returncode is not None
    program = "import sys; print('first', file=sys.stderr); sys.exit('No usable sandbox!')"
    with pytest.raises(StartError, match="the browser ended with code 1") as caught:
        await cdp.start(sys.executable, ["-c", program], profile=tmp_path)
    assert caught.value.said.splitlines()[-1] == "No usable sandbox!"
    with pytest.raises(StartError):
        await cdp.start(str(tmp_path / "missing"), profile=tmp_path)


async def test_whoever_starts_it_hears_its_number_and_may_put_a_command_before_it(tmp_path: Path) -> None:
    began: list[int] = []
    before = [] if sys.platform == "win32" else ["/usr/bin/env", "-u", "PATH"]
    connection = await cdp.start(sys.executable, [FAKE], profile=tmp_path, before=before, began=began.append)
    assert began[-1] == connection.process.pid == (await connection.send("Fake.state"))["pid"]
    await connection.close()
    if before:
        connection = await cdp.over_own_port(sys.executable, [FAKE, f"--user-data-dir={tmp_path}"], profile=tmp_path, before=before, began=began.append)
        assert began[-1] == connection.process.pid
        await connection.close()


@pytest.mark.skipif(sys.platform == "win32", reason="it closes its end as Linux and macOS have it")
async def test_a_browser_whose_pipe_breaks_before_it_is_over_is_not_called_slow() -> None:
    program = "import os, sys, time; os.close(3); time.sleep(0.3); sys.exit('No usable sandbox!')"
    connection = await cdp.over_pipe(sys.executable, ["-c", program])
    await asyncio.sleep(0.15)  # our side hears of the pipe, and nobody knows a code yet
    with pytest.raises(StartError, match="the browser ended with code 1") as caught:
        await cdp._first_answer(connection)
    assert caught.value.said == "No usable sandbox!" and not caught.value.late


async def test_a_browser_that_says_nothing_is_ended(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cdp, "START_SECONDS", 0.3)
    note = tmp_path / "pid"
    program = f"import os, time; open({str(note)!r}, 'w').write(str(os.getpid())); time.sleep(30)"
    with pytest.raises(StartError, match="did not start in time") as caught:
        await cdp.start(sys.executable, ["-c", program], profile=tmp_path)
    assert caught.value.late
    if sys.platform != "win32":
        with pytest.raises(ProcessLookupError):
            os.kill(int(note.read_text()), 0)


async def test_a_last_word_is_kept_and_not_a_whole_log(connect: Callable[..., Any]) -> None:
    connection = await connect()
    tab = await connection.new_tab()
    with pytest.raises(BrowserError, match="the browser ended with code 3"):
        await tab.evaluate(f"fake.exit(3, {json.dumps('y' * 50_000 + ' the end')})")
    assert connection.last_words.endswith("y the end") and len(connection.last_words) <= 4096


async def test_where_the_pipe_cannot_be_made_windows_gets_a_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_pipe(*_: Any, **__: Any) -> Connection:
        raise NotImplementedError

    monkeypatch.setattr(cdp, "over_pipe", no_pipe)
    monkeypatch.setattr(cdp.sys, "platform", "win32")
    connection = await cdp.start(sys.executable, [FAKE], profile=tmp_path)
    assert connection.way == "port" and (await connection.new_tab()).session
    await connection.close()
    with pytest.raises(StartError, match="the browser ended with code 1") as caught:
        await cdp.start(sys.executable, ["-c", "import sys; sys.exit('No usable sandbox!')"], profile=tmp_path)
    assert caught.value.said == "No usable sandbox!"


@pytest.mark.parametrize("answer", [b"HTTP/1.1 403 Forbidden\r\n\r\n", b"HTTP/1.1 101 x\r\nSec-WebSocket-Accept: bm8=\r\n\r\n", b"what?", b""])
async def test_a_port_that_is_no_browser(answer: bytes) -> None:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(answer)
        writer.close()

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
        with pytest.raises(BrowserError, match="refused the connection"):
            await cdp.over_port(server.sockets[0].getsockname()[1], "/devtools/browser/x")


@pytest.mark.skipif(sys.platform == "win32", reason="pipes there are made in another way")
async def test_reader_and_writer_from_bare_pipes() -> None:
    """Windows makes its pipes by hand, and this part of that runs everywhere."""
    (read, far_write), (far_read, write) = os.pipe(), os.pipe()
    reader, writer = await cdp.streams(os.fdopen(read, "rb", 0), os.fdopen(write, "wb", 0))
    connection = Connection(reader, writer, ZeroByte(), "pipe")
    asked = asyncio.create_task(connection.send("Browser.getVersion"))
    sent = json.loads((await asyncio.to_thread(os.read, far_read, 1000)).rstrip(b"\0"))
    os.write(far_write, json.dumps({"id": sent["id"], "result": {"product": "x"}}).encode() + b"\0")
    assert await asked == {"product": "x"}
    os.close(far_write)
    await _wait_for(lambda: connection.ended == "the browser closed the connection")
    await connection.close()
    os.close(far_read)


# ---------------------------------------------------------------- in a real browser, as on GitHub


PAGES = {
    "/": "<!doctype html><title>Start</title><link rel=icon href=data:,>",
    "/window": "<!doctype html><title>Window</title><link rel=icon href=data:,>",
    "/worker.js": "fetch('/from-the-worker').then(() => postMessage('done'))",
}


@pytest.fixture
def site() -> Iterator[tuple[str, list[str]]]:
    """A small server, and what it was asked for."""
    asked: list[str] = []

    class Answer(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript" if self.path.endswith(".js") else "text/html")
            self.end_headers()
            self.wfile.write(PAGES.get(self.path, "").encode())

        def log_message(self, *_: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Answer) as server:
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}", asked
        server.shutdown()


@pytest.fixture
async def chromium(real_browser: str, tmp_path: Path) -> AsyncIterator[Connection]:
    try:
        connection = await cdp.start(real_browser, [*FLAGS, *SOFTWARE_FLAGS, "about:blank"], profile=tmp_path, env=browser_env())
    except StartError as exc:
        missing(f"{real_browser} cannot be started hidden here: {exc}. {exc.said[-500:]}")
    yield connection
    await connection.close()


async def test_a_real_browser_is_driven_through_the_pipe(chromium: Connection, tmp_path: Path) -> None:
    assert "Chrome/" in chromium.version["product"]
    if sys.platform != "win32":  # there the pipe is new, and a port is the way out
        assert chromium.way == "pipe" and not (tmp_path / "DevToolsActivePort").exists()
    if sys.platform.startswith("linux"):
        assert _ports_of(chromium.process.pid) == set()
    tab, other = await chromium.new_tab(), await chromium.new_tab()
    answers = await asyncio.gather(
        tab.evaluate("'x'.repeat(3e7)", wait=60),
        other.send("Page.addScriptToEvaluateOnNewDocument", source="/*" + "y" * 1_000_000 + "*/ window.added = 42", wait=60),
    )
    assert len(answers[0]) == 30_000_000
    await other.send("Page.navigate", url="data:text/html,x")
    assert await other.evaluate("window.added") == 42 and await tab.evaluate("window.added ?? 'none'") == "none"
    await tab.close()
    assert await other.evaluate("1 + 1") == 2


async def test_what_a_real_page_starts_itself(chromium: Connection, site: tuple[str, list[str]]) -> None:
    address, asked = site
    context = (await chromium.send("Target.createBrowserContext"))["browserContextId"]
    tab = await chromium.new_tab(context)
    await tab.send("Page.navigate", url=f"{address}/")
    opens = {"expression": "window.open('/window', '_blank') && 0", "userGesture": True}
    await tab.send("Runtime.evaluate", **opens)
    worked = "new Promise((done) => { new Worker('/worker.js').onmessage = (e) => done(e.data); })"
    assert await tab.evaluate(worked) == "done"  # nobody takes the worker, and it runs all the same
    assert asked == ["/", "/worker.js", "/from-the-worker"]  # the window was closed before it asked for anything

    seen: list[tuple[str, str]] = []
    begun: set[asyncio.Task[Any]] = set()

    def take(child: Tab) -> list[cdp.Call]:
        def hear(name: str, data: dict[str, Any]) -> None:
            if name == "Fetch.requestPaused":
                seen.append((child.kind, data["request"]["url"].removeprefix(address)))
                begun.add(asyncio.create_task(child.send("Fetch.continueRequest", requestId=data["requestId"])))

        assert child.opener is tab and child.context == context
        child.on_event = hear
        return [("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})]

    chromium.on_child = take
    await tab.send("Runtime.evaluate", **opens)
    assert await tab.evaluate(worked) == "done"
    await _wait_for(lambda: len(seen) >= 2)
    assert ("page", "/window") in seen and ("worker", "/from-the-worker") in seen


async def test_a_real_page_and_a_real_browser_that_die(chromium: Connection) -> None:
    tab, other = await chromium.new_tab(), await chromium.new_tab()
    began = time.monotonic()
    with pytest.raises(BrowserError, match="the page crashed"):
        await tab.send("Page.navigate", url="chrome://crash", wait=30)
        await tab.evaluate("new Promise(() => {})", wait=30)
    assert time.monotonic() - began < 20 and await other.evaluate("1 + 1") == 2
    waits = asyncio.create_task(other.evaluate("new Promise(() => {})", wait=30))
    await other.evaluate("1")
    chromium._writer.close()  # as when the app is killed
    with pytest.raises(BrowserError):
        await waits
    await asyncio.wait_for(chromium.process.wait(), 10)  # it ends by itself
