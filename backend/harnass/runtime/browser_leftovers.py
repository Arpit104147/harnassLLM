"""Keeps the browsers that the app starts apart from the user's own, and leaves none of them behind.

`kept` is the one place that makes a profile folder. It is new and empty, and it goes when the browser has ended. Before
the folder is there and before the browser starts, a small note about it lies in `<config folder>/browsers/running/`.

When the app is killed, it cannot tidy up. Then, in this order:

- The pipe to the browser closes. Chromium then shuts itself down (`DevToolsPipeHandler::OnDisconnect` in its
  content/browser/devtools/devtools_pipe_handler.cc), and its other processes end when they lose the first one
  (`TerminateSelfOnDisconnect` in content/child/child_thread_impl.cc). One that hangs does not notice.
- Linux and Windows end it from outside, see `end_program.py`.
- What is left after all, above all the folders, is tidied at the next start: `end_leftovers`.

A note may be wrong by then: its number can belong to another program, or to the browser of another window of the app. So
`end_leftovers` ends only what has the same number, the same start time and the same program file, and only if the app that
wrote the note is gone. It deletes only folders that `check_profile` would take too.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import time
from asyncio import to_thread
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, dataclass
from pathlib import Path

from harnass.end_program import WindowsJob, end_with_children, ends_with_app
from harnass.in_place import delete, delete_folder, put_in_place

#: Start options that keep what belongs to the user out of the browser. Those of the gate (`CHROMIUM_FLAGS` in
#: `browser_gate.py`) go with them. No option keeps out the rules of an administrator (policies). The headless shell, which
#: the app fetches for itself, has no code of its own for them, but an installed browser always follows them
CLEAN_FLAGS = (
    "--no-first-run",  # takes nothing over from another browser
    "--no-default-browser-check",
    "--disable-extensions",
    "--disable-component-extensions-with-background-pages",  # those that the full Chrome brings along
    "--disable-default-apps",
    "--disable-sync",
    "--password-store=basic",  # no question to the password store of Linux
    "--use-mock-keychain",  # nor to that of macOS
    "--disable-crashpad-for-testing",  # no picture of a page's memory on the disk, and no helper program for it
)

_PREFIX = "harnass-browser-"
_NAME_RE = re.compile(rf"{_PREFIX}[0-9a-f]{{16}}")
_DRAFT = ".draft"
_LARGEST_NOTE = 64 * 1024
_END_SECONDS = 5.0
_PS_RE = re.compile(r"\s*(\S+)\s+(\w{3}\s+\w{3}\s+\d+\s+\d\d:\d\d:\d\d\s+\d{4})\s+(\S.*?)\s*")
_log = logging.getLogger(__name__)


# ---------------------------------------------------------------- which program has a number now


@dataclass(frozen=True)
class Running:
    """What the system says about a running program."""

    started: str  # as exactly as the system knows it
    program: str  # its file


class Unclear(Exception):
    """The system does not say what a number stands for, for example because it is another user's program."""


def look_at(pid: int) -> Running | None:
    """Ask the system which program has this number. None when none has, or when it has ended already."""
    if pid <= 0:
        return None
    if sys.platform == "win32":
        return _ask_windows(pid)
    return _ask_proc(pid) if Path("/proc/self/stat").exists() else _ask_ps(pid)


def _ask_proc(pid: int) -> Running | None:
    try:
        text = Path(f"/proc/{pid}/stat").read_text("utf-8", "replace")
        started = text.rpartition(")")[2].split()[19]  # the name before may hold spaces and brackets
        return Running(started, os.readlink(f"/proc/{pid}/exe").removesuffix(" (deleted)"))  # after an update
    except (FileNotFoundError, ProcessLookupError):  # also for one that has ended and waits for somebody to ask how
        return None
    except (OSError, IndexError, ValueError) as exc:
        raise Unclear(pid) from exc


def _ask_ps(pid: int) -> Running | None:
    """For macOS. The same words for the time wherever the computer stands."""
    try:
        done = subprocess.run(
            ["ps", "-o", "state=", "-o", "lstart=", "-o", "comm=", "-p", str(pid)],
            capture_output=True, text=True, errors="replace", timeout=5, check=False, env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unclear(pid) from exc
    if not done.stdout.strip():
        if done.stderr.strip():
            raise Unclear(pid)
        return None
    if (found := _PS_RE.fullmatch(done.stdout)) is None:
        raise Unclear(pid)
    return None if found[1].startswith("Z") else Running(" ".join(found[2].split()), found[3])


def _ask_windows(pid: int) -> Running | None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    number, handle, pointer = ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p
    kernel.OpenProcess.restype, kernel.OpenProcess.argtypes = handle, [number, ctypes.c_int, number]
    kernel.CloseHandle.argtypes = [handle]
    kernel.GetExitCodeProcess.argtypes = [handle, pointer]
    kernel.GetProcessTimes.argtypes = [handle, pointer, pointer, pointer, pointer]
    kernel.QueryFullProcessImageNameW.argtypes = [handle, number, ctypes.c_wchar_p, pointer]
    process = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        if ctypes.get_last_error() == 87:  # type: ignore[attr-defined]  # ERROR_INVALID_PARAMETER: nobody has the number
            return None
        raise Unclear(pid)
    try:
        code, size = number(), number(32_768)
        times = [ctypes.c_uint64() for _ in range(4)]  # started, ended, in the system, in the program
        name = ctypes.create_unicode_buffer(size.value)
        if not kernel.GetExitCodeProcess(process, ctypes.byref(code)):
            raise Unclear(pid)
        if code.value != 259:  # STILL_ACTIVE. Somebody may still hold what is left of a program that has ended
            return None
        if not kernel.GetProcessTimes(process, *map(ctypes.byref, times)):
            raise Unclear(pid)
        if not kernel.QueryFullProcessImageNameW(process, 0, name, ctypes.byref(size)):
            raise Unclear(pid)
        return Running(str(times[0].value), name.value)
    finally:
        kernel.CloseHandle(process)


def _where() -> tuple[str, str]:
    """Which start of the computer this is, and which set of numbers. Numbers and start times count only there.

    macOS and Windows name start times by the calendar, so a number that is used again is noticed without this.
    """
    boot = names = ""
    if sys.platform == "linux":
        with suppress(OSError):
            boot = Path("/proc/sys/kernel/random/boot_id").read_text("ascii").strip()
        with suppress(OSError):  # another one in a container that shares the home folder
            names = os.readlink("/proc/self/ns/pid")
    return boot, names


# ---------------------------------------------------------------- where profiles lie


def _place_for(program: str) -> Path:
    """A browser from the Snap store cannot see the usual folder for temporary files, only one of its own."""
    path = Path(program)
    if "/snap/" not in str(path) and path.resolve().name != "snap":
        return Path(tempfile.gettempdir())
    own = Path.home() / "snap" / path.name / "common"
    own.mkdir(parents=True, exist_ok=True)
    return own


def _is_a_place(folder: Path) -> bool:
    real, snap = folder.resolve(), (Path.home() / "snap").resolve()
    return real == Path(tempfile.gettempdir()).resolve() or (real.name == "common" and real.parent.parent == snap)


def check_profile(profile: Path) -> None:
    """Refuse every folder that the app has not made itself for a browser, above all the profile of a person."""
    refused = PermissionError(f"The app starts no browser with the folder {profile}, because it did not make it.")
    if not _NAME_RE.fullmatch(profile.name) or not _is_a_place(profile.parent):
        raise refused
    try:
        facts = profile.lstat()
    except OSError as exc:
        raise refused from exc
    is_link = not stat.S_ISDIR(facts.st_mode) or profile.is_junction()  # or a file, or what Windows calls a junction
    if is_link or (hasattr(os, "getuid") and facts.st_uid != os.getuid()):
        raise refused


def _delete_profile(profile: Path) -> bool:
    """Delete a profile folder. Returns whether there is nothing more to do with it."""
    if _NAME_RE.fullmatch(profile.name) and not _is_a_place(profile.parent):
        return not os.path.lexists(profile)  # made with another folder for temporary files. Perhaps the next start has that one
    for pause in (0.0, 0.1, 0.3, 1.0):  # an ending browser may still write, and Windows keeps open files
        time.sleep(pause)
        try:
            check_profile(profile)
        except PermissionError:
            return True  # gone, or nothing that the app may touch
        with suppress(OSError):
            delete_folder(profile)
            return True
    return False


# ---------------------------------------------------------------- one browser while it runs


@dataclass
class _Note:
    """What the next start has to know about a browser. Nothing in it is a secret."""

    profile: str
    program: str  # as the app wanted to start it
    boot: str
    names: str
    app: int
    app_started: str
    pid: int = 0
    started: str = ""
    file: str = ""  # which file it really is, after a start script or a shell has become the browser


class Kept:
    """The profile folder of one browser, and what the app notes about it. Made by `kept`.

    `begun` has to come right after the program was started, `answered` as soon as the browser has said something.
    """

    def __init__(self, folder: Path, program: str) -> None:
        self.program = program
        self.profile = _place_for(program) / f"{_PREFIX}{secrets.token_hex(8)}"
        self._path = folder / f"{self.profile.name}.json"
        self._before = ends_with_app()
        self._job = WindowsJob()
        own = None
        with suppress(Unclear):
            own = look_at(os.getpid())
        boot, names = _where()
        real = str(Path(program).resolve())
        self._note = _Note(str(self.profile), real, boot, names, os.getpid(), own.started if own else "")

    def before(self) -> tuple[str, ...]:
        """What to write before the program, so that the system ends it with the app. Often nothing."""
        return self._before

    def begun(self, pid: int) -> None:
        """The program runs. From now on the system ends it with the app, and the note knows its number."""
        self._job.take(pid)
        self._look(pid)
        self._note.file = ""  # it may still be the shell that starts it
        self._write()

    def answered(self) -> None:
        """The browser is there, so its number now belongs to its own file."""
        self._look(self._note.pid)
        self._write()

    def _look(self, pid: int) -> None:
        with suppress(Unclear):
            if found := look_at(pid):
                self._note.pid, self._note.started, self._note.file = pid, found.started, found.program

    def _write(self) -> None:
        """Without a note the browser works too, so a full disk is no reason to stop."""
        draft = self._path.with_suffix(_DRAFT)
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            draft.write_text(json.dumps(asdict(self._note)), "utf-8")
            put_in_place(draft, self._path)
        except OSError as exc:
            _log.warning("No note about the browser could be written: %s", exc)

    def _open(self) -> None:
        self._write()
        self.profile.mkdir(mode=0o700)  # fails when there is something already
        check_profile(self.profile)

    def _close(self) -> None:
        self._job.end()
        if _delete_profile(self.profile):  # else the next start tries again
            _forget(self._path)


@asynccontextmanager
async def kept(config_dir: Path, program: str) -> AsyncIterator[Kept]:
    """Give a browser a new, empty profile folder, and tidy up after it. Whoever starts it here also ends it here."""
    browser = await to_thread(Kept, _notes(config_dir), program)
    try:
        browser._open()
        yield browser
    finally:
        await to_thread(browser._close)


def _notes(config_dir: Path) -> Path:
    return config_dir.expanduser().resolve() / "browsers" / "running"


def _forget(path: Path) -> None:
    with suppress(OSError):
        delete(path)


# ---------------------------------------------------------------- after a crash


def end_leftovers(config_dir: Path) -> int:
    """End the browsers that a killed app has left, and delete their folders. Returns how many still ran.

    It reads and waits, so it belongs into a thread. A second window may do the same at the same time.
    """
    ended = 0
    with suppress(OSError):
        for path in sorted(_notes(config_dir).iterdir()):
            if path.suffix == _DRAFT:  # half a second of a crash, or of another window right now
                with suppress(OSError):
                    if time.time() - path.stat().st_mtime > 60:
                        _forget(path)
            elif path.suffix == ".json":
                try:
                    ended += _tidy(path)
                except (OSError, Unclear) as exc:
                    _log.info("A browser of an earlier run was left as it is: %s", exc)
    return ended


def _tidy(path: Path) -> bool:
    """Do what one note asks for. Returns whether a browser had to be ended."""
    note = _read(path)
    if note is None:
        _forget(path)
        return False
    boot, names = _where()
    ended = False
    if note.boot == boot:  # else the computer was started anew, and no program of then runs any more
        if note.names != names:
            return False  # the numbers are those of a container, or the other way round
        if (app := look_at(note.app)) is not None and note.app_started in ("", app.started):
            return False  # another window of the app, or this one
        ended = _end(note)
    if _delete_profile(Path(note.profile)):
        _forget(path)
    return ended


def _read(path: Path) -> _Note | None:
    try:
        if path.is_symlink() or path.stat().st_size > _LARGEST_NOTE:
            return None
        note = _Note(**json.loads(path.read_text("utf-8")))
    except (ValueError, TypeError):
        return None
    wanted = _Note("", "", "", "", 0, "")
    same = all(type(value) is type(getattr(wanted, name)) for name, value in asdict(note).items())
    return note if same else None


def _end(note: _Note) -> bool:
    """End a browser whose number and start time fit, if its file fits too. Else nobody knows what it is."""
    found = look_at(note.pid)
    if found is None or found.started != note.started:
        return False  # the number is free, or somebody else has it now
    if found.program not in (note.file, note.program):
        raise Unclear(f"number {note.pid} is now {found.program}")
    if sys.platform == "win32":
        end_with_children(note.pid)
    else:
        with suppress(ProcessLookupError):
            if os.getpgid(note.pid) == note.pid:  # the app starts each browser in a group of its own
                os.killpg(note.pid, signal.SIGKILL)
            else:
                os.kill(note.pid, signal.SIGKILL)
    limit = time.monotonic() + _END_SECONDS
    while (still := look_at(note.pid)) is not None and still.started == note.started:
        if time.monotonic() > limit:
            raise Unclear(f"number {note.pid} does not end")
        time.sleep(0.02)
    return True
