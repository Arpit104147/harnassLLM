"""Starts the browsers of the trial, each with an empty profile, and connects to them in the ways that the app may use.

Chromium: a pipe (`--remote-debugging-pipe`), which is no address that another program could connect to, or a port as today.
Lightpanda: a socket file that only this user can open.
"""

from __future__ import annotations

import asyncio
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from benchmarks.browser import wire
from harnass.engine.page_check import browser_env
from harnass.runtime import devtools
from harnass.runtime.devtools import BrowserError

START_SECONDS = 60.0  # the very first start of a fresh program can take long on Windows and macOS, which look into it
#: The ways to hand a pipe to Chromium, and to wait for it. The first one that works is used for the other questions
PIPE_WAYS = ("handles", "threads") if sys.platform == "win32" else ("preexec", "posix_spawn", "shell")
# What Lightpanda leaves out unless it is asked for. Without them it would be compared on pages that it only half loads
LIGHTPANDA_RESOURCES = ("stylesheet", "iframe", "image", "worker", "beacon")
LIGHTPANDA_ENV = {"LIGHTPANDA_DISABLE_TELEMETRY": "true"}


def app_flags(*, gpu: bool = False) -> list[str]:
    """The options that the app starts a browser with today, without the one that opens a port."""
    drawing = devtools.GPU_FLAGS if gpu else devtools.SOFTWARE_FLAGS
    return [flag for flag in (*devtools._FLAGS, *drawing) if not flag.startswith("--remote-debugging-port")]


@dataclass
class Engine:
    """A started browser and the connection to it."""

    process: Any  # an asyncio process, or something that looks like one
    link: wire.Connection
    profile: Path
    log: Path
    ready: float = 0.0  # seconds from the start until it answered for the first time
    sessions: list[wire.Session] = field(default_factory=list)

    async def tab(self, context: str = "") -> wire.Session:
        tab = await wire.open_tab(self.link, context)
        self.sessions.append(tab)
        return tab

    async def space(self, **params: Any) -> str:
        """A closed-off space with cookies and storage of its own."""
        return (await self.link.send("Target.createBrowserContext", **params))["browserContextId"]

    def said(self) -> str:
        return last_words(self.log)


def last_words(log: Path, count: int = 1500) -> str:
    """The end of what a browser wrote, which tells why it did not start."""
    with suppress(OSError):
        return log.read_text("utf-8", "replace").strip()[-count:]
    return ""


@asynccontextmanager
async def _profile() -> AsyncIterator[tuple[Path, Path]]:
    """An empty folder for the browser, and a file for what it writes. A short name: the path of a socket may not be long."""
    with tempfile.TemporaryDirectory(prefix="et-", ignore_cleanup_errors=True) as folder:
        profile = Path(folder) / "p"
        profile.mkdir()
        yield profile, Path(folder) / "log"


async def _end(process: Any) -> None:
    """End a browser and everything it started."""
    if process.returncode is None:
        with suppress(ProcessLookupError, PermissionError, OSError):
            if sys.platform == "win32":
                process.kill()
            else:
                os.killpg(process.pid, 9)
    with suppress(TimeoutError):
        await asyncio.wait_for(process.wait(), 5.0)


@asynccontextmanager
async def chromium(
    program: Path, *, way: str = "", flags: Sequence[str] = (), gpu: bool = False, drop: str = "",
    prepare: Callable[[Path], None] | None = None,
) -> AsyncIterator[Engine]:  # fmt: skip
    """Start a Chromium. `way` is `port` or one of PIPE_WAYS. `drop` is how an option of the app begins that is left out, and
    `prepare` may put something into the empty profile."""
    way = way or PIPE_WAYS[0]
    async with _profile() as (profile, log):
        if prepare:
            prepare(profile)
        ours = [flag for flag in app_flags(gpu=gpu) if not drop or not flag.startswith(drop)]
        if "headless-shell" in program.name:  # it knows only one kind of hidden. Question a also tries it with the app's own word
            ours = ["--headless" if flag == "--headless=new" else flag for flag in ours]
        command = [str(program), *ours, *flags, f"--user-data-dir={profile}", "--enable-logging=stderr"]
        began = time.monotonic()
        with log.open("wb") as said:
            if way == "port":
                process, link = await _with_port([*command, "--remote-debugging-port=0", "about:blank"], profile, said, log)
            else:
                process, link = await _with_pipe([*command, "--remote-debugging-pipe", "about:blank"], way, said)
        engine = Engine(process, link, profile, log)
        try:
            await _first_answer(engine, began)
            yield engine
        finally:
            await link.close()
            await _end(process)


async def _first_answer(engine: Engine, began: float) -> None:
    """Wait for the browser to answer, or say why it does not."""
    asked = asyncio.ensure_future(engine.link.send("Browser.getVersion", wait=START_SECONDS))
    ended = asyncio.ensure_future(engine.process.wait())
    try:
        await asyncio.wait({asked, ended}, return_when=asyncio.FIRST_COMPLETED)
        if not (asked.done() and asked.exception() is None):  # the other half of the reason comes a moment later
            await asyncio.wait({asked, ended}, timeout=1.0)
        if asked.done() and asked.exception() is None:
            engine.ready = time.monotonic() - began
            return
        why = f"it ended with code {ended.result()}" if ended.done() else str(asked.exception())
    finally:
        for task in (asked, ended):
            task.cancel()
        await asyncio.gather(asked, ended, return_exceptions=True)
    raise BrowserError(f"the browser did not start: {why}. It wrote: {engine.said() or 'nothing'}")


async def _with_port(command: list[str], profile: Path, said: Any, log: Path) -> tuple[Any, wire.Connection]:
    """As the app does it today, but with one connection for the whole browser."""
    process = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.DEVNULL, stdout=said, stderr=said, env=browser_env(), start_new_session=sys.platform != "win32"
    )
    end = time.monotonic() + START_SECONDS
    try:
        while time.monotonic() < end:
            if place := _port_and_path(profile, log):
                reader, writer = await asyncio.open_connection("127.0.0.1", place[0], limit=wire.LIMIT)
                return process, await wire.over_socket(reader, writer, place[1], f"127.0.0.1:{place[0]}")
            if process.returncode is not None:
                raise BrowserError(f"the browser ended with code {process.returncode}. It wrote: {last_words(log) or 'nothing'}")
            await asyncio.sleep(0.05)
        raise BrowserError(f"the browser named no port in {START_SECONDS:.0f} s. It wrote: {last_words(log) or 'nothing'}")
    except BaseException:
        await _end(process)
        raise


def _port_and_path(profile: Path, log: Path) -> tuple[int, str] | None:
    """Where the browser listens: from the file that the app reads, or from the line that it writes for people."""
    with suppress(OSError, ValueError):
        port, path = (profile / "DevToolsActivePort").read_text().splitlines()[:2]
        return int(port), path
    with suppress(OSError):
        if said := re.search(r"DevTools listening on ws://[^/:]+:(\d+)(/\S+)", log.read_text("utf-8", "replace")):
            return int(said[1]), said[2]
    return None


# ---------------------------------------------------------------------------------------- the pipe


async def _with_pipe(command: list[str], way: str, said: Any) -> tuple[Any, wire.Connection]:
    if way == "handles":
        return await _on_windows(command, said)
    if way == "threads":
        return await _on_windows_with_threads(command, said)
    return await _with_descriptors(command, way, said)


async def _with_descriptors(command: list[str], way: str, said: Any) -> tuple[Any, wire.Connection]:
    """Linux and macOS: Chromium reads questions from descriptor 3 and writes answers to descriptor 4."""
    import fcntl  # not on Windows

    def high(number: int) -> int:
        """The same end under a number that is far from 3 and 4, so that moving one never closes the other."""
        moved = fcntl.fcntl(number, fcntl.F_DUPFD_CLOEXEC, 50)
        os.close(number)
        return moved

    questions, ask = map(high, os.pipe())
    hear, answers = map(high, os.pipe())
    try:
        process = await _STARTERS[way](command, questions, answers, said)
    except BaseException:
        os.close(ask)
        os.close(hear)
        raise
    finally:
        os.close(questions)
        os.close(answers)
    return process, await _connect_pipe(os.fdopen(hear, "rb", 0), os.fdopen(ask, "wb", 0))


async def _connect_pipe(hear: Any, ask: Any) -> wire.Connection:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=wire.LIMIT, loop=loop)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader, loop=loop), hear)
    writer, _ = await loop.connect_write_pipe(asyncio.BaseProtocol, ask)
    return wire.Connection(reader, writer, frames=False)


async def _by_preexec(command: list[str], questions: int, answers: int, said: Any) -> Any:
    """Python moves the ends into place between fork and exec. Simple, but Python warns about it where threads run."""

    def hand_over() -> None:
        os.dup2(questions, 3)
        os.dup2(answers, 4)

    return await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.DEVNULL, stdout=said, stderr=said, env=browser_env(), start_new_session=True,
        close_fds=False, preexec_fn=hand_over,
    )  # fmt: skip


async def _by_shell(command: list[str], questions: int, answers: int, said: Any) -> Any:
    """The small shell of the system opens both ends again under 3 and 4, then becomes the browser. No code runs after fork."""
    script = f'exec "$@" 3</dev/fd/{questions} 4>/dev/fd/{answers}'
    return await asyncio.create_subprocess_exec(
        "/bin/sh", "-c", script, "sh", *command, stdin=asyncio.subprocess.DEVNULL, stdout=said, stderr=said, env=browser_env(),
        start_new_session=True, pass_fds=(questions, answers),
    )  # fmt: skip


class _Spawned:
    """What `os.posix_spawn` started, with the few things that an asyncio process offers here."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self._ended = asyncio.ensure_future(asyncio.to_thread(self._wait))

    def _wait(self) -> int:
        with suppress(ChildProcessError):
            return os.waitstatus_to_exitcode(os.waitpid(self.pid, 0)[1])
        return -1

    async def wait(self) -> int:
        self.returncode = await asyncio.shield(self._ended)
        return self.returncode

    def kill(self) -> None:
        os.kill(self.pid, 9)


async def _by_posix_spawn(command: list[str], questions: int, answers: int, said: Any) -> Any:
    """The system itself moves the ends while it starts the program. No code runs after fork, and no shell is needed."""
    nothing = os.open(os.devnull, os.O_RDONLY)
    moves = [(nothing, 0), (said.fileno(), 1), (said.fileno(), 2), (questions, 3), (answers, 4)]
    try:
        pid = os.posix_spawn(  # noqa: ASYNC221  it only starts the program and does not wait for it
            command[0], command, browser_env(), file_actions=[(os.POSIX_SPAWN_DUP2, old, new) for old, new in moves], setsid=True
        )
    finally:
        os.close(nothing)
    return _Spawned(pid)


_STARTERS = {"preexec": _by_preexec, "shell": _by_shell, "posix_spawn": _by_posix_spawn}


async def _on_windows(command: list[str], said: Any) -> tuple[Any, wire.Connection]:
    """Windows: two named pipes of Python's own event loop. Their far ends are handed over by number, for which Chromium has
    `--remote-debugging-io-pipes`. The near ends are the kind that the event loop can wait for."""
    import _winapi  # only on Windows
    from asyncio import windows_utils

    questions, ask = windows_utils.pipe(overlapped=(False, True), duplex=True)
    hear, answers = windows_utils.pipe(overlapped=(True, False))
    near = windows_utils.PipeHandle(hear), windows_utils.PipeHandle(ask)
    try:
        process = await _with_handles(command, questions, answers, said)
    except BaseException:
        for end in near:
            end.close()
        raise
    finally:
        for handle in (questions, answers):
            _winapi.CloseHandle(handle)
    return process, await _connect_pipe(*near)


async def _with_handles(command: list[str], questions: int, answers: int, said: Any) -> Any:
    """Start the browser with exactly these two handles more than usual, and tell it their numbers."""
    for handle in (questions, answers):
        os.set_handle_inheritable(handle, True)
    startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [questions, answers]})
    return await asyncio.create_subprocess_exec(
        *command[:-1], f"--remote-debugging-io-pipes={questions},{answers}", command[-1],
        stdin=asyncio.subprocess.DEVNULL, stdout=said, stderr=said, env=browser_env(), startupinfo=startup,
    )  # fmt: skip


async def _on_windows_with_threads(command: list[str], said: Any) -> tuple[Any, wire.Connection]:
    """Windows, if its event loop and Chromium do not get along: two plain pipes, and two threads that wait for them."""
    import msvcrt  # only on Windows

    questions, ask = os.pipe()
    hear, answers = os.pipe()
    try:
        process = await _with_handles(command, msvcrt.get_osfhandle(questions), msvcrt.get_osfhandle(answers), said)
    except BaseException:
        os.close(ask)
        os.close(hear)
        raise
    finally:
        os.close(questions)
        os.close(answers)
    return process, connect_by_threads(hear, ask)


class _Writer(threading.Thread):
    """Writes into a pipe from a thread of its own, so that a full pipe never stops the event loop."""

    def __init__(self, end: int) -> None:
        super().__init__(daemon=True)
        self._end = end
        self._waiting: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
        self.start()

    def write(self, data: bytes) -> None:
        self._waiting.put(data)

    def close(self) -> None:
        self._waiting.put(None)

    def run(self) -> None:
        with suppress(OSError):
            while (data := self._waiting.get()) is not None:
                while data:
                    data = data[os.write(self._end, data) :]
        with suppress(OSError):
            os.close(self._end)


def connect_by_threads(hear: int, ask: int) -> wire.Connection:
    """A connection over two descriptors that the event loop cannot wait for by itself."""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=wire.LIMIT, loop=loop)

    def listen() -> None:
        with suppress(OSError, RuntimeError):  # the browser is gone, or the event loop has ended
            while data := os.read(hear, 65_536):
                loop.call_soon_threadsafe(reader.feed_data, data)
        with suppress(OSError, RuntimeError):
            loop.call_soon_threadsafe(reader.feed_eof)
            os.close(hear)

    threading.Thread(target=listen, daemon=True).start()
    return wire.Connection(reader, _Writer(ask), frames=False)


# ---------------------------------------------------------------------------------------- Lightpanda


@asynccontextmanager
async def lightpanda(program: Path, *, flags: Sequence[str] = (), env: dict[str, str] | None = None) -> AsyncIterator[Engine]:
    """Start Lightpanda with a socket file that only this user can open, no page with numbers, and no reports to its makers."""
    async with _profile() as (profile, log):
        place = profile.parent / "s"
        loads = [word for name in LIGHTPANDA_RESOURCES for word in ("--load-resources", name)]
        surroundings = {**browser_env(), "HOME": str(profile), **(LIGHTPANDA_ENV if env is None else env)}
        surroundings.pop("XDG_DATA_HOME", None)  # it may write only into its own folder
        began = time.monotonic()
        with log.open("wb") as said:
            process = await asyncio.create_subprocess_exec(
                str(program), "serve", "--unix-socket", str(place), "--disable-metrics", *loads, *flags,
                stdin=asyncio.subprocess.DEVNULL, stdout=said, stderr=said, env=surroundings, start_new_session=True,
            )  # fmt: skip
        try:
            link = await _knock(process, place, log)
            engine = Engine(process, link, profile, log)
            try:
                await _first_answer(engine, began)
                yield engine
            finally:
                await link.close()
        finally:
            await _end(process)


async def _knock(process: Any, place: Path, log: Path) -> wire.Connection:
    """Wait until the socket file is there and somebody answers behind it."""
    end = time.monotonic() + START_SECONDS
    while time.monotonic() < end:
        with suppress(FileNotFoundError, ConnectionError):
            reader, writer = await asyncio.open_unix_connection(str(place), limit=wire.LIMIT)
            return await wire.over_socket(reader, writer, "/")
        if process.returncode is not None:
            raise BrowserError(f"Lightpanda ended with code {process.returncode}. It wrote: {last_words(log) or 'nothing'}")
        await asyncio.sleep(0.005)
    raise BrowserError(f"Lightpanda opened no socket in {START_SECONDS:.0f} s. It wrote: {last_words(log) or 'nothing'}")
