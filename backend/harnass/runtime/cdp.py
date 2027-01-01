"""One connection to a browser that carries all its pages, without any extra library.

Chromium and Lightpanda speak the same language, the DevTools protocol. Only what carries it differs:

- a pipe, for a browser that the app starts itself. No other program on this computer can join in;
- a socket file that only the user may open, for Lightpanda;
- a port on 127.0.0.1, which every program on this computer can reach. It is the way out where no pipe can be made.

Each page is a "session" of the one connection, and so is everything that a page starts beside itself: a window, a
worker, a frame from another site. Chromium stops each of these before it does anything (`Target.setAutoAttach`) and
says so here. `Connection.on_child` then decides, without waiting for anything:

- It returns calls, such as `Fetch.enable`. They reach the new one before its first line runs, then it is let go.
- It returns None, as it does when nobody asks for these things. A window is closed before it has loaded anything, as
  nobody would see or check it. Workers and frames are let go and not listened to, because a page waits for them.

So nothing is left standing, and a page cannot start something that escapes the check of its requests. That check is
only the second one: what a worker asks for goes through the proxy of its browser context, like all the rest.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal


START_SECONDS = 12.0
_LARGEST = 2**28  # bytes of one message. A picture of a very long page has about 2**26
_BLOCK = 2**18
_BACKLOG = 2**20  # what may lie unread here, in bytes. Beyond that the browser has to wait
_KEPT_WORDS = 4096
_MAGIC = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  # of every WebSocket, see RFC 6455
# Chromium reads its orders from descriptor 3 and answers on 4. The shell moves the two pipes there and becomes the
# browser. So Python closes our ends in every other program that it starts, and nothing runs between fork and exec
_MOVE_THE_PIPES = 'exec "$0" "$@" 3<&0 4>&1 </dev/null >/dev/null'
_OPENS_ANEW = ("Page.navigate", "Page.reload", "Page.navigateToHistoryEntry")

Call = tuple[str, dict[str, Any]]
_HOLD: Call = ("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True})
_LET_GO: Call = ("Runtime.runIfWaitingForDebugger", {})

_log = logging.getLogger(__name__)


class BrowserError(RuntimeError):
    """The browser did not start, or stopped answering."""


class StartError(BrowserError):
    """The browser cannot be started hidden on this computer. `said` is what it wrote about that itself.

    `late`: it was still running, but it had not answered in time, as on a computer that is very busy.
    """

    def __init__(self, text: str, said: str = "", *, late: bool = False) -> None:
        super().__init__(text)
        self.said, self.late = said, late


# ---------------------------------------------------------------- how messages are packed


class _Garbled(Exception):
    """What came is no message at all."""


class ZeroByte:
    """Messages in a pipe: each one ends with a zero byte."""

    bye = b""
    over = False

    def __init__(self, largest: int = _LARGEST) -> None:
        self._largest = largest
        self._parts: list[bytes] = []
        self._size = 0

    def pack(self, data: bytes) -> bytes:
        return data + b"\0"

    def take(self, block: bytes) -> list[bytes]:
        """Return the messages that are whole now. One that is too large is left out."""
        *ends, rest = block.split(b"\0")
        whole = []
        for end in ends:
            self._keep(end)
            if self._size <= self._largest:
                whole.append(b"".join(self._parts))
            self._parts, self._size = [], 0
        self._keep(rest)
        return whole

    def reply(self) -> bytes:
        return b""

    def _keep(self, part: bytes) -> None:
        self._size += len(part)
        if self._size > self._largest:
            self._parts = []  # a page may print as much as it likes, but not into our memory
        elif part:
            self._parts.append(part)


class Frames:
    """Messages in a WebSocket, as RFC 6455 wants them from the side that called."""

    TEXT, CLOSE, PING, PONG = 1, 8, 9, 10

    def __init__(self, largest: int = _LARGEST) -> None:
        self._largest = largest
        self._buffer = bytearray()
        self._skip = 0  # bytes still to come of a frame that is too large
        self._parts: list[bytes] | None = None  # of a message that comes in fragments
        self._size = 0
        self._replies: list[bytes] = []
        self.over = False  # the browser said goodbye
        self.bye = self.pack((1000).to_bytes(2, "big"), self.CLOSE)

    def pack(self, data: bytes, kind: int = TEXT) -> bytes:
        size, mask = len(data), os.urandom(4)
        if size < 126:
            head = bytes([0x80 | kind, 0x80 | size])
        elif size < 2**16:
            head = bytes([0x80 | kind, 0x80 | 126]) + size.to_bytes(2, "big")
        else:
            head = bytes([0x80 | kind, 0x80 | 127]) + size.to_bytes(8, "big")
        return head + mask + masked(data, mask)

    def take(self, block: bytes) -> list[bytes]:
        """Return the messages that are whole now, however the bytes were cut. One that is too large is left out."""
        self._buffer += block
        whole = []
        while not self.over and (frame := self._next()) is not None:
            first, data = frame
            last, kind = bool(first & 0x80), first & 0x0F
            if kind >= 8:
                self._answer(kind, data, last)
            elif (message := self._join(kind, data, last)) is not None:
                whole.append(message)
        return whole

    def reply(self) -> bytes:
        """What the other side waits for now: the answer to a ping or to its goodbye."""
        said, self._replies = b"".join(self._replies), []
        return said

    def _next(self) -> tuple[int, bytes] | None:
        """Take one frame off the front. None while it is not all there."""
        buffer = self._buffer
        if self._skip:
            gone = min(self._skip, len(buffer))
            del buffer[:gone]
            self._skip -= gone
        if self._skip or len(buffer) < 2:
            return None
        first, size, at = buffer[0], buffer[1], 2
        if first & 0x70 or size & 0x80:
            raise _Garbled  # no extension was agreed on, and only our side masks what it sends
        if size > 125:
            at = 4 if size == 126 else 10
            if len(buffer) < at:
                return None
            size = int.from_bytes(buffer[2:at], "big")
            if size >= 2**63:
                raise _Garbled
        if first & 0x08 and (size > 125 or not first & 0x80):
            raise _Garbled
        if size > self._largest:
            del buffer[:at]
            self._skip, self._size = size, size
            return first, b""
        if len(buffer) < at + size:
            return None
        data = bytes(memoryview(buffer)[at : at + size])
        del buffer[: at + size]
        return first, data

    def _join(self, kind: int, data: bytes, last: bool) -> bytes | None:
        if (kind == 0) != (self._parts is not None) or kind > 2:
            raise _Garbled
        parts = self._parts if self._parts is not None else []
        self._size += len(data)
        if self._size > self._largest:
            parts.clear()
        else:
            parts.append(data)
        self._parts = None if last else parts
        if not last:
            return None
        whole, self._size = self._size <= self._largest, 0
        return b"".join(parts) if whole else None

    def _answer(self, kind: int, data: bytes, last: bool) -> None:
        if kind == self.PING:
            self._replies.append(self.pack(data, self.PONG))
        elif kind == self.CLOSE:
            self._replies.append(self.pack(data[:2], self.CLOSE))
            self.over = True
        elif kind != self.PONG:
            raise _Garbled


def masked(data: bytes, mask: bytes) -> bytes:
    """Change the bytes as a WebSocket wants them from a caller. As one big number, because byte by byte takes seconds."""
    size = len(data)
    pattern = (mask * (size // 4 + 1))[:size]
    return (int.from_bytes(data, "little") ^ int.from_bytes(pattern, "little")).to_bytes(size, "little")


# ---------------------------------------------------------------- one page


class Tab:
    """One page of the browser, or something a page has started beside itself. `kind` says what."""

    def __init__(
        self,
        connection: Connection,
        session: str = "",
        target: str = "",
        *,
        kind: str = "page",
        url: str = "",
        context: str = "",
        opener: Tab | None = None,
        parent: str = "",
    ) -> None:
        self.connection = connection
        self.session = session
        self.target = target
        self.kind = kind  # page, iframe, worker, shared_worker, service_worker, as the browser calls them
        self.url = url  # where it was going when it was first seen
        self.context = context  # the browser context it lives in
        self.opener = opener  # the page that started it. None when the browser does not say
        self.parent = parent  # the session that heard of it
        self.ended = ""  # why it is gone
        self.crashed = False
        self.on_event: Callable[[str, dict[str, Any]], None] = lambda name, data: None

    async def send(self, method: str, *, wait: float = 10.0, **params: Any) -> dict[str, Any]:
        """Ask the page for something and return the answer."""
        if self.ended:
            raise BrowserError(self.ended)
        if self.crashed:
            if method not in _OPENS_ANEW:  # nothing else gets an answer, so nobody has to wait for that
                raise BrowserError("the page crashed")
            self.crashed = False
        return await self.connection.send(method, session=self.session, wait=wait, **params)

    def tell(self, method: str, **params: Any) -> None:
        """Say something to the page without waiting for its answer. Nothing happens if it is gone."""
        if not self.ended and not self.crashed:
            self.connection._write(method, self.session, params)

    async def evaluate(self, code: str, *, wait: float = 10.0) -> Any:
        """Run one line of JavaScript in the page and return its value."""
        said = await self.send("Runtime.evaluate", wait=wait, expression=code, returnByValue=True, awaitPromise=True)
        return said.get("result", {}).get("value")

    async def close(self) -> None:
        """Close the page. One that has a connection for itself closes that."""
        await self.connection._close_tab(self)


# ---------------------------------------------------------------- the connection


class Connection:
    """The line to one browser. Made by `start`, `over_pipe`, `over_socket` or `over_port`.

    `on_event` hears everything with the session it came from, "" for the browser itself. `on_child` is described at
    the top of this file. `on_end` hears once why the connection is over, also when it was closed on purpose. All three
    are called at once and must not wait. Nothing is collected for them: while they work, the browser has to wait with
    what it sends next.
    """

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        wire: ZeroByte | Frames,
        way: Literal["pipe", "socket", "port"],
        process: asyncio.subprocess.Process | None = None,
    ) -> None:
        self.way = way
        self.process = process  # the browser, when it was started for this connection
        self.version: dict[str, Any] = {}  # what the browser says about itself, after `start`
        self.ended = ""  # why nothing can be asked any more
        self.on_event: Callable[[str, str, dict[str, Any]], None] = lambda session, name, data: None
        self.on_child: Callable[[Tab], Sequence[Call] | None] = lambda tab: None
        self.on_end: Callable[[str], None] = lambda why: None
        self._reader, self._writer, self._wire = reader, writer, wire
        self._number = 0
        self._waiting: dict[int, tuple[str, asyncio.Future[dict[str, Any]]]] = {}
        self._tabs: dict[str, Tab] = {}  # by their session
        self._unclaimed: dict[str, Tab] = {}  # pages that nobody opened, or that `new_tab` is just opening
        self._opening = 0
        self._holds = False
        self._lock = asyncio.Lock()
        self._words = b""
        self._tasks = [asyncio.create_task(self._listen())]
        if process is not None and process.stderr is not None:
            self._tasks.append(asyncio.create_task(self._hear_words(process.stderr)))

    @property
    def last_words(self) -> str:
        """The end of what the browser wrote as its errors."""
        return self._words.decode("utf-8", "replace").strip()

    async def send(self, method: str, *, session: str = "", wait: float = 10.0, **params: Any) -> dict[str, Any]:
        """Ask the browser, or one of its sessions, for something and return the answer."""
        number = 0
        try:
            async with asyncio.timeout(wait):
                # One that reads nothing gets nothing more, so that it does not pile up here
                await self._writer.drain()
                if self.ended:
                    raise BrowserError(self.ended)
                number, answer = self._write(method, session, params), asyncio.get_running_loop().create_future()
                self._waiting[number] = session, answer
                said = await answer
        except TimeoutError as exc:
            raise BrowserError(f"no answer to {method}") from exc
        except OSError as exc:
            raise BrowserError(self.ended or "the browser closed the connection") from exc
        finally:
            self._waiting.pop(number, None)
        if "error" in said:
            raise BrowserError(str(said["error"].get("message", said["error"])))
        return said.get("result", {})

    def page(self) -> Tab:
        """The page at the other end, when the connection goes to one page and not to a browser."""
        return self._tabs.setdefault("", Tab(self))

    async def new_tab(self, context: str = "") -> Tab:
        """Open an empty page, in one browser context or in the usual one."""
        await self._hold_children()
        self._opening += 1
        try:
            where = {"browserContextId": context} if context else {}
            target = str((await self.send("Target.createTarget", url="about:blank", **where)).get("targetId", ""))
            if target not in self._unclaimed:  # not every browser tells of it by itself
                session = (await self.send("Target.attachToTarget", targetId=target, flatten=True)).get("sessionId", "")
                facts = {"targetId": target, "type": "page", "browserContextId": context}
                self._attached("", {"sessionId": session, "targetInfo": facts})
            tab = self._unclaimed.pop(target, None)
        finally:
            self._opening -= 1
            if not self._opening:
                for other in self._take_unclaimed():
                    self._decide(other)
        if tab is None or tab.ended:
            raise BrowserError("the browser opened no page")
        calls = (self.send(method, session=tab.session, wait=3.0, **params) for method, params in (_HOLD, _LET_GO))
        await asyncio.gather(*calls, return_exceptions=True)  # both at once: one may be answered only after the other
        return tab

    async def _close_tab(self, tab: Tab) -> None:
        if not tab.session:
            await self.close()
            return
        if not tab.ended:
            with suppress(BrowserError):
                await self.send("Target.closeTarget", targetId=tab.target, wait=3.0)
            self._lose(tab.session, "the page was closed")

    async def close(self) -> None:
        """Close the connection. A browser that was started for it ends with everything it has started."""
        says_goodbye = self._wire.bye and not self.ended
        self._end("the browser was closed")
        for task in self._tasks:
            task.cancel()
        with suppress(OSError, RuntimeError):
            if says_goodbye:
                self._writer.write(self._wire.bye)
            self._writer.close()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self.process is not None:
            await end_browser(self.process)

    # ------------------------------------------------------------ messages

    def _write(self, method: str, session: str, params: dict[str, Any]) -> int:
        self._number += 1
        message = {"id": self._number, "method": method, "params": params}
        if session:
            message["sessionId"] = session
        with suppress(OSError, RuntimeError):
            self._writer.write(self._wire.pack(json.dumps(message).encode()))
        return self._number

    async def _listen(self) -> None:
        why = "the browser closed the connection"
        try:
            while not self._wire.over and (block := await self._reader.read(_BLOCK)):
                for raw in self._wire.take(block):
                    self._hear(raw)
                if said := self._wire.reply():
                    self._writer.write(said)
        except OSError:
            pass
        except _Garbled:
            why = "the browser sent something that cannot be read"
        except Exception:  # a mistake of ours. Whoever waits must hear of it nevertheless
            _log.exception("The line to the browser broke")
        if self.process is not None:
            with suppress(TimeoutError):  # its code and its last words are known a moment later
                await asyncio.wait_for(self.process.wait(), 0.2)
                if words := self._tasks[1:]:
                    await asyncio.wait(words, timeout=0.2)
            if self.process.returncode is not None:
                why = f"the browser ended with code {self.process.returncode}"
        self._end(why)
        with suppress(OSError, RuntimeError):
            self._writer.close()

    def _hear(self, raw: bytes) -> None:
        try:
            said = json.loads(raw)
        except ValueError:
            return
        if not isinstance(said, dict):
            return
        if "id" in said:
            _, answer = self._waiting.get(said["id"], ("", None))
            if answer is not None and not answer.done():
                answer.set_result(said)
        elif "method" in said:
            session, name, data = said.get("sessionId", ""), said["method"], said.get("params", {})
            self._note(session, name, data)
            if tab := self._tabs.get(session):
                _tell(tab.on_event, name, data)
            _tell(self.on_event, session, name, data)

    async def _hear_words(self, stream: asyncio.StreamReader) -> None:
        while block := await stream.read(_KEPT_WORDS):
            self._words = (self._words + block)[-_KEPT_WORDS:]

    # ------------------------------------------------------------ what becomes of the pages

    def _note(self, session: str, name: str, data: dict[str, Any]) -> None:
        if name == "Target.attachedToTarget":
            self._attached(session, data)
        elif name == "Target.detachedFromTarget":
            self._lose(data.get("sessionId", ""), "the page was closed")
        elif name == "Inspector.targetCrashed":
            self._crash(session)
        elif name == "Target.targetCrashed":
            for tab in [t for t in self._tabs.values() if t.target == data.get("targetId")]:
                self._crash(tab.session)

    def _attached(self, parent: str, data: dict[str, Any]) -> None:
        session, facts = data.get("sessionId", ""), data.get("targetInfo", {})
        if not session or session in self._tabs:
            return
        opener = next((t for t in self._tabs.values() if t.target == facts.get("openerId")), self._tabs.get(parent))
        tab = self._tabs[session] = Tab(
            self, session, facts.get("targetId", ""), kind=facts.get("type", ""), url=facts.get("url", ""),
            context=facts.get("browserContextId", ""), opener=opener, parent=parent,
        )  # fmt: skip
        if tab.kind == "page" and opener is None and (self._opening or not self._holds):
            self._unclaimed[tab.target] = tab  # whose it is shows the answer that comes next
        else:
            self._decide(tab)

    async def _hold_children(self) -> None:
        """Have the browser stop and name everything that a page starts beside itself."""
        async with self._lock:
            if self._holds:
                return
            with suppress(BrowserError):
                await self.send(_HOLD[0], **_HOLD[1])
            self._holds = True
            for tab in self._take_unclaimed():  # the empty page that a browser opens at its start is left as it is
                self._let_go(tab)

    def _take_unclaimed(self) -> list[Tab]:
        found = list(self._unclaimed.values())
        self._unclaimed.clear()
        return found

    def _decide(self, tab: Tab) -> None:
        """Ask what to do with something that a page has started, and do it without waiting for any answer."""
        calls = None
        try:
            calls = self.on_child(tab)
        except Exception:
            _log.exception("Nobody could take a new %s", tab.kind)
        if calls is not None:
            for method, params in (_HOLD, *calls, _LET_GO):
                self._write(method, tab.session, params)
        elif tab.kind == "page":
            self._write("Fetch.enable", tab.session, {"patterns": [{"urlPattern": "*"}]})  # so that nothing gets out
            self._write("Target.closeTarget", "", {"targetId": tab.target})
            self._write(_LET_GO[0], tab.session, _LET_GO[1])
            self._lose(tab.session, "the page was closed")
        else:
            self._let_go(tab)

    def _let_go(self, tab: Tab) -> None:
        """Let it run, and hear nothing more of it."""
        self._write(_LET_GO[0], tab.session, _LET_GO[1])
        self._write("Target.detachFromTarget", tab.parent, {"sessionId": tab.session})
        self._lose(tab.session, "nobody listens to it")

    def _crash(self, session: str) -> None:
        if tab := self._tabs.get(session):
            tab.crashed = True
        self._give_up("the page crashed", session)

    def _lose(self, session: str, why: str) -> None:
        """A page is gone, and with it what it has started."""
        if tab := self._tabs.pop(session, None):
            tab.ended = why
            self._unclaimed.pop(tab.target, None)
            _tell(tab.on_event, "Inspector.detached", {"reason": why})
        self._give_up(why, session)
        for child in [t for t in self._tabs.values() if session and t.parent == session]:
            self._lose(child.session, why)

    def _end(self, why: str) -> None:
        if self.ended:
            return
        self.ended = why
        for session in list(self._tabs):
            self._lose(session, why)
        self._give_up(why)
        _tell(self.on_end, why)

    def _give_up(self, why: str, session: str | None = None) -> None:
        """End the waiting for answers that never come, of one session or of all."""
        for asked, answer in self._waiting.values():
            if session in (None, asked) and not answer.done():
                answer.set_exception(BrowserError(why))


def _tell(listener: Callable[..., None], *what: Any) -> None:
    """Call somebody who listens. A mistake there must not get in the way of the browser."""
    try:
        listener(*what)
    except Exception:
        _log.exception("A browser event could not be taken")


# ---------------------------------------------------------------- the ways to a browser


Began = Callable[[int], None]


async def start(
    program: str, args: Sequence[str] = (), *, profile: Path, env: Mapping[str, str] | None = None,
    before: Sequence[str] = (), began: Began = lambda pid: None,
) -> Connection:  # fmt: skip
    """Start a browser with this folder as its profile. Returns once it answers, and fails with what it said.

    `before` is a command that becomes the browser, such as `setpriv --pdeathsig KILL`. `began` hears the number of the
    process as soon as there is one. On Windows that can be two in a row, as said below.
    """
    args = [*args, f"--user-data-dir={profile}"]
    more: dict[str, Any] = {"env": env, "before": before, "began": began}
    try:
        try:
            return await _first_answer(await over_pipe(program, args, **more))
        except (BrowserError, OSError, NotImplementedError) as exc:
            if sys.platform != "win32":
                raise
            _log.warning("The browser gets a port, as it did not answer through a pipe: %s", exc)
        return await _first_answer(await over_own_port(program, args, profile=profile, **more))
    except OSError as exc:
        raise StartError(exc.strerror or str(exc)) from exc


async def _first_answer(connection: Connection) -> Connection:
    try:
        connection.version = await connection.send("Browser.getVersion", wait=START_SECONDS)
    except BaseException as exc:
        late = isinstance(exc.__cause__, TimeoutError) and not connection.ended
        if isinstance(exc, BrowserError) and not late:
            await asyncio.wait(connection._tasks[:1], timeout=1.0)  # its pipe breaks a moment before its code is known
        ended = connection.ended
        await connection.close()
        if isinstance(exc, BrowserError):
            why = "the browser did not start in time" if late else ended or str(exc)
            raise StartError(why, connection.last_words, late=late) from exc
        raise
    return connection


async def _spawn(*command: str, began: Began, **options: Any) -> asyncio.subprocess.Process:
    """Start a program. Whoever gives up in the middle of it leaves nothing behind.

    Python itself forgets half of the pipes then, so the start is brought to its end first. That takes no time.
    """
    starting = asyncio.ensure_future(asyncio.create_subprocess_exec(*command, **options))
    try:
        process = await asyncio.shield(starting)
    except asyncio.CancelledError:
        with suppress(OSError):
            await end_browser(await starting)
        raise
    _tell(began, process.pid)
    return process


async def over_pipe(
    program: str, args: Sequence[str] = (), *, env: Mapping[str, str] | None = None,
    before: Sequence[str] = (), began: Began = lambda pid: None,
) -> Connection:  # fmt: skip
    """Start a browser and drive it through a pipe that nobody else can reach. It ends with the connection."""
    if sys.platform == "win32":
        process, reader, writer = await _start_on_windows(program, args, env, began)
        return Connection(reader, writer, ZeroByte(), "pipe", process)
    process = await _spawn(
        "/bin/sh", "-c", _MOVE_THE_PIPES, *before, program, *args, "--remote-debugging-pipe", began=began,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=env, limit=_BACKLOG, start_new_session=True,
    )  # fmt: skip
    assert process.stdin and process.stdout
    return Connection(process.stdout, process.stdin, ZeroByte(), "pipe", process)


async def over_socket(path: Path | str) -> Connection:
    """Connect to a browser that listens on a socket file, as Lightpanda does. Linux and macOS only."""
    if not hasattr(asyncio, "open_unix_connection"):
        raise BrowserError("this system has no socket files")
    reader, writer = await asyncio.open_unix_connection(str(path), limit=_BACKLOG)
    await _shake_hands(reader, writer, "localhost", "/")
    return Connection(reader, writer, Frames(), "socket")


async def over_port(port: int, path: str, *, process: asyncio.subprocess.Process | None = None) -> Connection:
    """Connect to a port of this computer: to a browser, or to one of its pages, as the path says."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port, limit=_BACKLOG)
    await _shake_hands(reader, writer, f"127.0.0.1:{port}", path)
    return Connection(reader, writer, Frames(), "port", process)


async def over_own_port(
    program: str, args: Sequence[str] = (), *, profile: Path, env: Mapping[str, str] | None = None,
    before: Sequence[str] = (), began: Began = lambda pid: None,
) -> Connection:  # fmt: skip
    """Start a browser that listens on a port it chooses itself. Every program of this computer can reach that one."""
    note = profile / "DevToolsActivePort"
    note.unlink(missing_ok=True)
    process = await _spawn(
        *before, program, *args, "--remote-debugging-port=0", began=began,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        env=env, start_new_session=sys.platform != "win32", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )  # fmt: skip
    try:
        return await over_port(*await port_of(process, note), process=process)
    except BaseException as exc:
        await end_browser(process)
        if isinstance(exc, StartError) and process.stderr:
            with suppress(TimeoutError):
                exc.said = (await asyncio.wait_for(process.stderr.read(), 0.5))[-_KEPT_WORDS:].decode("utf-8", "replace").strip()
        raise


async def _shake_hands(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, host: str, path: str) -> None:
    key = base64.b64encode(os.urandom(16))
    writer.write(
        f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key.decode()}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
    )
    try:
        answer = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5.0)
        first, *rest = answer.split(b"\r\n")
        heads = {name.strip().lower(): value.strip() for name, _, value in (line.partition(b":") for line in rest)}
        proof = base64.b64encode(hashlib.sha1(key + _MAGIC).digest())
        if b" 101 " not in first + b" " or heads.get(b"sec-websocket-accept", proof) != proof:
            raise BrowserError("the browser refused the connection")
    except BaseException as exc:
        writer.close()
        if isinstance(exc, asyncio.IncompleteReadError | asyncio.LimitOverrunError | TimeoutError | OSError):
            raise BrowserError("the browser refused the connection") from exc
        raise


async def port_of(process: asyncio.subprocess.Process, note: Path) -> tuple[int, str]:
    """Wait until the browser has written down which port it took, and the address of the browser there."""
    for _ in range(int(START_SECONDS / 0.05)):
        with suppress(OSError, ValueError):
            port, path = note.read_text().split()
            return int(port), path
        if process.returncode is not None:
            raise StartError(f"the browser ended with code {process.returncode}")
        await asyncio.sleep(0.05)
    raise StartError("the browser did not start in time", late=True)


async def end_browser(process: asyncio.subprocess.Process) -> None:
    """End the browser and everything it started."""
    if process.returncode is None:
        with suppress(ProcessLookupError, PermissionError):  # macOS says the second of one that is just ending
            if sys.platform == "win32":
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
    with suppress(TimeoutError):
        await asyncio.wait_for(process.wait(), 5.0)


# ---------------------------------------------------------------- Windows


async def _start_on_windows(
    program: str, args: Sequence[str], env: Mapping[str, str] | None, began: Began
) -> tuple[asyncio.subprocess.Process, asyncio.StreamReader, asyncio.StreamWriter]:
    """Give the browser two pipes by the numbers of their handles.

    Written after Chromium's and Python's sources. Nobody has tried it with a real browser yet, so `start` uses a port
    when this fails.
    """
    from asyncio import windows_utils  # only there

    # Our ends are for asyncio, which waits without a thread. The browser wants to wait in its own, so its ends are
    # plain ones. asyncio also reads from the end it writes to, to notice that the other side is gone
    their_in, our_out = (windows_utils.PipeHandle(h) for h in windows_utils.pipe(duplex=True, overlapped=(False, True), bufsize=_BLOCK))
    try:
        our_in, their_out = (windows_utils.PipeHandle(h) for h in windows_utils.pipe(overlapped=(True, False), bufsize=_BLOCK))
    except OSError:
        their_in.close()
        our_out.close()
        raise
    theirs = [their_in.fileno(), their_out.fileno()]
    try:
        for handle in theirs:
            os.set_handle_inheritable(handle, True)
        process = await _spawn(
            program, *args, "--remote-debugging-pipe", f"--remote-debugging-io-pipes={theirs[0]},{theirs[1]}", began=began,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            env=env, creationflags=subprocess.CREATE_NO_WINDOW,
            startupinfo=subprocess.STARTUPINFO(lpAttributeList={"handle_list": theirs}),  # these and no others
        )  # fmt: skip
    except BaseException:
        our_in.close()
        our_out.close()
        raise
    finally:  # as long as we hold them too, nobody notices that the browser is gone
        their_in.close()
        their_out.close()
    try:
        return process, *await streams(our_in, our_out)
    except BaseException:
        await end_browser(process)
        raise


async def streams(read: Any, write: Any) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Make the usual reader and writer out of the ends of two pipes."""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=_BACKLOG)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), read)
    transport, protocol = await loop.connect_write_pipe(lambda: asyncio.StreamReaderProtocol(asyncio.StreamReader()), write)
    return reader, asyncio.StreamWriter(transport, protocol, None, loop)
