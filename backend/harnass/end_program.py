"""Ends programs that the app has started, also when nobody can run any code any more because the app was killed.

On Windows, `end_with_children` ends a program with everything it has started. Elsewhere, a signal to its group does that.

When the app itself is killed, only the system can still do something:

- Linux sends a signal to a program whose starter has died, if it was asked to: `ends_with_app`. It goes to that one
  program only. Python could ask for it between fork and exec (`preexec_fn`), but in a program with threads that can
  hang for ever, as another thread may hold a lock at that moment. So a small program of the system does it.
- Windows ends a whole "job" when nobody holds it any more: `WindowsJob`.
- macOS has nothing like it. There only a program that notices its closed pipe ends by itself.
"""

from __future__ import annotations

import ctypes
import functools
import logging
import shutil
import subprocess
import sys
from contextlib import suppress
from typing import Any

_log = logging.getLogger(__name__)


def end_with_children(pid: int) -> None:
    """Ask Windows to end a program and what it has started. It can take some seconds."""
    with suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )


@functools.cache
def ends_with_app() -> tuple[str, ...]:
    """What to write before a command on Linux, so that the system ends it when this app dies. Empty where that is not possible.

    The number of the process stays the same. Linux watches the thread that started the program, not the whole app, so
    this is for programs that the main thread starts.
    """
    guard = shutil.which("setpriv") if sys.platform == "linux" else None
    if guard is None:
        return ()
    words = (guard, "--pdeathsig", "KILL", "--")
    with suppress(OSError, subprocess.SubprocessError):  # an old one, or the one of BusyBox, does not know the option
        tried = subprocess.run([*words, guard, "--version"], stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=False)
        if tried.returncode == 0:
            return words
    return ()


# ---------------------------------------------------------------- Windows


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32), ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32), ("SchedulingClass", ctypes.c_uint32),
    ]  # fmt: skip


class _Limits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION in winnt.h."""

    _fields_ = [
        ("Basic", _BasicLimits), ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]  # fmt: skip


_EXTENDED_LIMITS = 9  # JobObjectExtendedLimitInformation
_KILL_ON_JOB_CLOSE = 0x2000
_MAY_BE_PUT_IN_A_JOB = 0x0101  # PROCESS_TERMINATE and PROCESS_SET_QUOTA


@functools.cache
def _kernel() -> Any:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    handle, number, pointer = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p
    for name, answer, takes in (
        ("CreateJobObjectW", handle, [pointer, ctypes.c_wchar_p]),
        ("SetInformationJobObject", ctypes.c_int, [handle, ctypes.c_int, pointer, number]),
        ("AssignProcessToJobObject", ctypes.c_int, [handle, handle]),
        ("TerminateJobObject", ctypes.c_int, [handle, number]),
        ("OpenProcess", handle, [number, ctypes.c_int, number]),
        ("CloseHandle", ctypes.c_int, [handle]),
    ):
        function = getattr(kernel, name)
        function.restype, function.argtypes = answer, takes
    return kernel


class WindowsJob:
    """Programs that Windows ends with all they have started as soon as this app is gone, however it ended.

    Only this app holds the job, and nothing that it starts inherits that. What a program starts is in the job too, if
    the program was put in before, so `take` comes right after its start. On other systems, and where Windows refuses,
    nothing happens here.
    """

    def __init__(self) -> None:
        self._handle = self._make() if sys.platform == "win32" else None

    def _make(self) -> int | None:
        kernel = _kernel()
        handle = kernel.CreateJobObjectW(None, None)
        limits = _Limits()
        limits.Basic.LimitFlags = _KILL_ON_JOB_CLOSE
        if handle and not kernel.SetInformationJobObject(handle, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits)):
            kernel.CloseHandle(handle)
            handle = None
        if not handle:
            _log.warning("Windows gave no job object (%s)", ctypes.get_last_error())  # type: ignore[attr-defined]
        return handle or None

    def take(self, pid: int) -> bool:
        """Put a program in that was just started. Returns whether that worked."""
        if self._handle is None:
            return False
        kernel = _kernel()
        process = kernel.OpenProcess(_MAY_BE_PUT_IN_A_JOB, False, pid)
        try:
            taken = bool(process and kernel.AssignProcessToJobObject(self._handle, process))
            if not taken:
                _log.warning("Windows did not put %s in the job (%s)", pid, ctypes.get_last_error())  # type: ignore[attr-defined]
            return taken
        finally:
            if process:
                kernel.CloseHandle(process)

    def end(self) -> None:
        """End all programs in it, those too whose starter is gone already."""
        handle, self._handle = self._handle, None
        if handle is not None:
            _kernel().TerminateJobObject(handle, 1)
            _kernel().CloseHandle(handle)
