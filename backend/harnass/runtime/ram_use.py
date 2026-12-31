"""How much memory this process of the app takes, measured with what Python brings along.

Only the app's own process counts: a model server, the built-in engine and the project's test commands run in
processes of their own and are not part of it. Where the system has no cheap way to say it, the answer is None.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from pathlib import Path
import sys

from pydantic import BaseModel

_MB = 1024 * 1024


class RamUse(BaseModel):
    """The most and the average memory of the app's process during a run, in megabytes."""

    peak_mb: float | None = None
    average_mb: float | None = None
    samples: int = 0  # how often it was looked at, for the average
    note: str = ""


def _windows_counters() -> tuple[int, int] | None:
    """The working set now and at its largest, on Windows."""
    try:
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                *((name, ctypes.c_size_t) for name in (
                    "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                    "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
                )),
            ]  # fmt: skip

        counters = Counters()
        counters.cb = ctypes.sizeof(Counters)
        kernel = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
        kernel.GetCurrentProcess.restype = wintypes.HANDLE  # a handle is wider than an int on 64-bit Windows
        ask = kernel.K32GetProcessMemoryInfo
        ask.argtypes, ask.restype = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL
        if not ask(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            return None
        return int(counters.WorkingSetSize), int(counters.PeakWorkingSetSize)
    except Exception:  # an old Windows, or no Windows at all
        return None


def current_bytes() -> int | None:
    """How much memory the process takes now. None where that is not cheap to find out, as on macOS."""
    if sys.platform == "win32":
        counters = _windows_counters()
        return counters[0] if counters else None
    try:  # Linux: the second number is what is in memory, in pages
        pages = int(Path("/proc/self/statm").read_text(encoding="utf-8").split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError, AttributeError):
        return None


def peak_bytes() -> int | None:
    """The most memory the process took since it started."""
    if sys.platform == "win32":
        counters = _windows_counters()
        return counters[1] if counters else None
    if sys.platform == "linux":  # there, `getrusage` also counts the program that started this one, before it became this one
        with contextlib.suppress(OSError, ValueError, StopIteration, IndexError):
            status = Path("/proc/self/status").read_text(encoding="utf-8").splitlines()
            return int(next(line for line in status if line.startswith("VmHWM:")).split()[1]) * 1024
    try:
        import resource
    except ImportError:
        return None
    most = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(most) if sys.platform == "darwin" else int(most) * 1024  # macOS says bytes, Linux kilobytes


class RamSampler:
    """Looks at the memory of the process now and then while a run goes on. It costs one small read each time."""

    def __init__(self, every_s: float = 2.0) -> None:
        self.every_s = every_s
        self._seen: list[int] = []
        self._task: asyncio.Task[None] | None = None

    def look(self) -> None:
        if (now := current_bytes()) is not None:
            self._seen.append(now)

    async def _watch(self) -> None:
        while True:
            self.look()
            await asyncio.sleep(self.every_s)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._watch())

    async def stop(self) -> RamUse:
        """Stop looking, and say what was seen."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self.look()
        return self.result()

    def result(self) -> RamUse:
        peak = max([b for b in (peak_bytes(), *self._seen) if b is not None], default=None)  # two ways to count
        if peak is None:
            return RamUse(note="This system does not say how much memory the process takes.")
        use = RamUse(peak_mb=round(peak / _MB, 1), samples=len(self._seen))
        if self._seen:
            use.average_mb = round(sum(self._seen) / len(self._seen) / _MB, 1)
        use.note = "The app's own process only, not the model server or test commands. The peak is since the process started."
        if not self._seen:
            use.note += " The average is not known on this system."
        return use
