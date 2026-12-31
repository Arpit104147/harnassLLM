"""Runs the tests of a project in its copy, where a deliberate mistake can do no harm.

The programs get a home folder, folders for settings and a temporary folder of their own beside the copy, and no
keys, passwords or addresses from the environment. On Linux the system lets them write nowhere else, see
`tools.walls`. The memory of all of them together is limited, and they end with the run.
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import re
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

from harnass.engine.checks import CheckResult, TestStatus, run_check
from harnass.engine.mutation import CannotRun
from harnass.models import SessionInfo
from harnass.runtime.system import process_memory, read_memory
from harnass.storage.layout import WorkspaceLayout
from harnass.tools import walls
from harnass.tools.pty_runner import _BASIC_ENV_KEYS, _NEVER_WAIT, PtyTerminalRunner

GB = 1024**3
_MOST_MEMORY, _LEAST_MEMORY = 2 * GB, GB // 2
TOO_MUCH_MEMORY = "The tests used too much memory and were stopped."
# What programs need to be found and to start. Anything else could lead to real data, such as DATABASE_URL
_KEPT = _BASIC_ENV_KEYS | {
    *_NEVER_WAIT, "PWD", "TERM", "NO_COLOR", "CI", "TZ", "PYTHONDONTWRITEBYTECODE", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH",
    "PYENV_ROOT", "VOLTA_HOME", "NVM_DIR", "FNM_DIR", "COREPACK_HOME", "JAVA_HOME", "SYSTEMDRIVE", "PROGRAMFILES",
    "PROGRAMFILES(X86)", "PROGRAMW6432", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS",
}  # fmt: skip
_COUNTS_RE = (re.compile(r"^Tests:?\s.*?(\d+) passed", re.MULTILINE), re.compile(r"(\d+) passed"), re.compile(r"^Ran (\d+) tests?", re.MULTILINE))


def own_environment(env: dict[str, str], beside: Path) -> dict[str, str]:
    """The environment of a command, with every folder of the user replaced by an empty one in `beside`."""
    home, temporary = beside / ".home", beside / ".tmp"
    folders = {
        "HOME": home, "USERPROFILE": home, "APPDATA": home / "AppData" / "Roaming", "LOCALAPPDATA": home / "AppData" / "Local",
        "XDG_CONFIG_HOME": home / ".config", "XDG_CACHE_HOME": home / ".cache", "XDG_DATA_HOME": home / ".local" / "share",
        "XDG_STATE_HOME": home / ".local" / "state", "XDG_RUNTIME_DIR": home / ".run",
        "TMPDIR": temporary, "TEMP": temporary, "TMP": temporary,
    }  # fmt: skip
    for folder in folders.values():
        folder.mkdir(parents=True, exist_ok=True)
    kept = {name: value for name, value in env.items() if name in _KEPT}
    # Packages that were installed for this user only, which Python looks for in the home folder
    kept["PYTHONUSERBASE"] = os.environ.get("PYTHONUSERBASE") or str(
        Path(env.get("APPDATA", "")) / "Python" if sys.platform == "win32" else Path.home() / ".local"
    )
    return kept | {name: str(folder) for name, folder in folders.items()}


def memory_limit() -> int:
    """How much memory the tests may use: a quarter of what is free, at most 2 GB."""
    free = read_memory().available
    if not free:
        return GB  # this system does not say
    if free < 2 * _LEAST_MEMORY:
        raise CannotRun("too little memory is free.")
    return max(_LEAST_MEMORY, min(_MOST_MEMORY, free // 4))


class CopyRunner(PtyTerminalRunner):
    """The app's terminal for one run of the tests in the copy."""

    def __init__(self, of: PtyTerminalRunner, beside: Path, limit: int) -> None:
        layout = WorkspaceLayout(beside / ".logs", of.layout.global_config_dir)  # long output stays out of the project
        super().__init__(config=of.config, layout=layout, permissions=of.permissions)
        self.beside, self.limit = beside, limit
        self.stop = asyncio.Event()
        self.too_big = False
        self._watchers: list[asyncio.Task[None]] = []
        self._pids: list[int] = []
        self._jobs: list[WindowsJob] = []

    def _prepare(self, argv: list[str], env: dict[str, str]) -> tuple[list[str], dict[str, str]]:
        if sys.platform == "linux":  # one process alone may get twice as much, because it asks for more than it uses
            argv = walls.command_for(argv, self.beside, 2 * self.limit)
        return argv, own_environment(env, self.beside)

    def _started(self, pid: int) -> None:
        self._pids.append(pid)
        if sys.platform == "win32":
            job = WindowsJob(self.limit)
            self._jobs.append(job)
            if job.add(pid):
                return
        self._watchers.append(asyncio.create_task(self._watch(pid)))

    async def _watch(self, pid: int) -> None:
        while True:
            if await asyncio.to_thread(tree_memory, pid) > self.limit:
                self.too_big = True
                self.stop.set()
                return
            await asyncio.sleep(0.15 if sys.platform == "linux" else 0.5)

    async def check(self, session: SessionInfo, folder: Path, command: str, timeout_s: int, cancel: asyncio.Event) -> CheckResult:
        """Run the tests in `folder`. Nothing of them goes on afterwards."""

        async def pass_on() -> None:
            await cancel.wait()
            self.stop.set()

        said: list[str] = []

        async def hear(text: str) -> None:
            said.append(text)
            del said[:-20]

        passing = asyncio.create_task(pass_on())
        try:
            there = session.model_copy(update={"workspace_root": str(folder)})
            result = await run_check(self, there, command, timeout_s=timeout_s, cancel_event=self.stop, on_output=hear)
        finally:
            for task in (passing, *self._watchers):
                task.cancel()
            self._end_all()
            await asyncio.gather(passing, *self._watchers, return_exceptions=True)
        if self.too_big and not cancel.is_set():
            return result.model_copy(update={"status": TestStatus.TIMED_OUT, "ran": False, "ok": False, "note": TOO_MUCH_MEMORY})
        return result if result.passed else result.model_copy(update={"passed": _count_of("".join(said))})

    def _end_all(self) -> None:
        for job in self._jobs:
            job.close()
        if sys.platform != "win32":
            for pid in self._pids:
                with suppress(ProcessLookupError, PermissionError):
                    os.killpg(pid, signal.SIGKILL)


def _count_of(output: str) -> int:
    """How many tests passed, where the end of the output says so."""
    for pattern in _COUNTS_RE:
        if found := pattern.findall(output[-4_000:]):
            return int(found[-1])
    return 0


# ------------------------------------------------------------------ the memory of a program and all it has started


def tree_memory(top: int) -> int:
    """The memory in bytes of a program, of all that it started, and of what these started."""
    if sys.platform == "linux":
        found = _linux_processes()
    elif sys.platform == "win32":
        found = [(pid, parent, 0, -1) for pid, parent in _windows_processes()]
    else:
        found = _listed_processes()
    family, before = {top}, 0
    while len(family) != before:
        before = len(family)
        family |= {pid for pid, parent, group, _ in found if parent in family or group == top}
    return sum(process_memory(pid) if size < 0 else size for pid, _, _, size in found if pid in family)


def _linux_processes() -> list[tuple[int, int, int, int]]:
    """Each process with its parent, its session and its memory."""
    page, found = os.sysconf("SC_PAGE_SIZE"), []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                fields = Path(f"/proc/{name}/stat").read_text("utf-8", "replace").rpartition(")")[2].split()
                found.append((int(name), int(fields[1]), int(fields[3]), int(fields[21]) * page))
            except (OSError, ValueError, IndexError):
                continue  # it has ended
    return found


def _listed_processes() -> list[tuple[int, int, int, int]]:
    """The same from `ps`, for macOS, which has no `/proc`."""
    try:
        done = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid=,rss="], capture_output=True, text=True, timeout=5, check=False)
        rows = [[int(part) for part in line.split()] for line in done.stdout.splitlines()]
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    return [(row[0], row[1], row[2], row[3] * 1024) for row in rows if len(row) == 4]


class _WindowsProcess(ctypes.Structure):
    """PROCESSENTRY32W"""

    _fields_ = [
        ("size", ctypes.c_uint32), ("usage", ctypes.c_uint32), ("pid", ctypes.c_uint32), ("heap", ctypes.c_size_t),
        ("module", ctypes.c_uint32), ("threads", ctypes.c_uint32), ("parent", ctypes.c_uint32), ("priority", ctypes.c_int32),
        ("flags", ctypes.c_uint32), ("file", ctypes.c_uint16 * 260),
    ]  # fmt: skip


def _kernel() -> Any:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    for name in ("CreateToolhelp32Snapshot", "CreateJobObjectW", "OpenProcess"):
        getattr(kernel, name).restype = ctypes.c_void_p  # a handle is wider than an int
    return kernel


def _windows_processes() -> list[tuple[int, int]]:
    """Each process with its parent."""
    found: list[tuple[int, int]] = []
    try:
        kernel = _kernel()
        listing = ctypes.c_void_p(kernel.CreateToolhelp32Snapshot(ctypes.c_uint32(2), ctypes.c_uint32(0)))
        entry = _WindowsProcess(size=ctypes.sizeof(_WindowsProcess))
        more = kernel.Process32FirstW(listing, ctypes.byref(entry))
        while more:
            found.append((entry.pid, entry.parent))
            more = kernel.Process32NextW(listing, ctypes.byref(entry))
        kernel.CloseHandle(listing)
    except (AttributeError, OSError):
        pass
    return found


class _BasicLimits(ctypes.Structure):
    """JOBOBJECT_BASIC_LIMIT_INFORMATION"""

    _fields_ = [
        ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", ctypes.c_uint32),
        ("least_set", ctypes.c_size_t), ("most_set", ctypes.c_size_t), ("processes", ctypes.c_uint32),
        ("affinity", ctypes.c_size_t), ("priority", ctypes.c_uint32), ("scheduling", ctypes.c_uint32),
    ]  # fmt: skip


class _JobLimits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION"""

    _fields_ = [
        ("basic", _BasicLimits), ("counters", ctypes.c_uint64 * 6), ("process_memory", ctypes.c_size_t),
        ("job_memory", ctypes.c_size_t), ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t),
    ]  # fmt: skip


class WindowsJob:
    """Windows limits the memory of a program and all it starts together, and ends them all when the job is closed."""

    _JOB_MEMORY, _END_ON_CLOSE = 0x200, 0x2000
    _SET_QUOTA_AND_TERMINATE = 0x0101

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._job: ctypes.c_void_p | None = None

    def add(self, pid: int) -> bool:
        """Put a program that was just started into the job. False when Windows did not do it."""
        try:
            kernel = _kernel()
            self._job = ctypes.c_void_p(kernel.CreateJobObjectW(None, None))
            limits = _JobLimits(job_memory=self.limit)
            limits.basic.flags = self._JOB_MEMORY | self._END_ON_CLOSE
            if not self._job or not kernel.SetInformationJobObject(self._job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                return False
            process = ctypes.c_void_p(kernel.OpenProcess(ctypes.c_uint32(self._SET_QUOTA_AND_TERMINATE), 0, ctypes.c_uint32(pid)))
            if not process:
                return False
            try:
                return bool(kernel.AssignProcessToJobObject(self._job, process))
            finally:
                kernel.CloseHandle(process)
        except (AttributeError, OSError):
            return False

    def close(self) -> None:
        if self._job:
            with suppress(AttributeError, OSError):
                _kernel().CloseHandle(self._job)
            self._job = None
