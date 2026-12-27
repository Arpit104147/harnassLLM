"""Memory and processor use, read from the system's own files or OS tools."""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path


_PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
_TICKS = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
_VM_PAGE_SIZE_RE = re.compile(r"page size of (\d+) bytes")
_VM_STAT_KEY_RE = re.compile(r"^Pages (free|inactive|speculative|purgeable):\s+(\d+)\.")


@dataclass(frozen=True)
class Memory:
    """Memory of the whole computer, in bytes."""

    total: int
    available: int


def _run_text(*args: str) -> str:
    try:
        done = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=2.0, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout if done.returncode == 0 else ""


def parse_macos_memory(total_text: str, vm_stat_text: str) -> Memory:
    """Parse `sysctl -n hw.memsize` and `vm_stat` outputs into total/available bytes."""
    try:
        total = int(total_text.strip())
    except ValueError:
        return Memory(0, 0)
    size_match = _VM_PAGE_SIZE_RE.search(vm_stat_text)
    page_size = int(size_match[1]) if size_match else _PAGE
    free_pages = 0
    for line in vm_stat_text.splitlines():
        if match := _VM_STAT_KEY_RE.match(line.strip()):
            free_pages += int(match[2])
    available = min(total, free_pages * page_size)
    return Memory(total, available)


def _parse_ps_seconds(text: str) -> float:
    """Parse `ps -o cputime=` output (`[DD-]HH:MM:SS` or `MM:SS.cc`) into seconds."""
    raw = text.strip()
    if not raw:
        return 0.0
    days = 0
    if "-" in raw:
        day_part, _, raw = raw.partition("-")
        days = int(day_part)
    parts = [float(p) for p in raw.split(":")]
    if len(parts) == 2:
        return days * 86400 + parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return days * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]
    return 0.0


def _read_windows_memory() -> Memory:
    class _MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    try:
        ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))  # type: ignore[attr-defined]
        if not ok:
            return Memory(0, 0)
        return Memory(int(status.ullTotalPhys), int(status.ullAvailPhys))
    except (AttributeError, OSError):
        return Memory(0, 0)


def _read_windows_process_memory(pid: int) -> int:
    class _ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_ulong),
            ("PageFaultCount", ctypes.c_ulong),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _PROCESS_VM_READ = 0x0010
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_VM_READ, False, int(pid))
        if not handle:
            return 0
        try:
            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
            if kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return int(counters.WorkingSetSize)
            return 0
        finally:
            kernel32.CloseHandle(handle)
    except (AttributeError, OSError):
        return 0


def _read_windows_process_cpu(pid: int) -> float:
    class _FileTime(ctypes.Structure):
        _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return 0.0
        try:
            creation, exit_t, kernel_t, user_t = _FileTime(), _FileTime(), _FileTime(), _FileTime()
            if not kernel32.GetProcessTimes(
                handle, ctypes.byref(creation), ctypes.byref(exit_t), ctypes.byref(kernel_t), ctypes.byref(user_t)
            ):
                return 0.0
            total_100ns = (
                ((kernel_t.dwHighDateTime << 32) | kernel_t.dwLowDateTime)
                + ((user_t.dwHighDateTime << 32) | user_t.dwLowDateTime)
            )
            return total_100ns / 10_000_000.0
        finally:
            kernel32.CloseHandle(handle)
    except (AttributeError, OSError):
        return 0.0


def read_memory() -> Memory:
    """Return how much memory there is and how much could be used right now."""
    if sys.platform == "win32":
        return _read_windows_memory()
    if sys.platform == "darwin":
        return parse_macos_memory(_run_text("sysctl", "-n", "hw.memsize"), _run_text("vm_stat"))
    values: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            name, _, rest = line.partition(":")
            values[name] = int(rest.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        return Memory(0, 0)
    return Memory(values.get("MemTotal", 0), values.get("MemAvailable", 0))


def parse_gpu_memory(fdinfo: list[str]) -> int:
    """Return how much of the computer's own memory a program uses through the graphics chip, in bytes.

    The kernel lists it for each open connection to the chip, and the same connection can be open more
    than once. Memory on a graphics card is left out, because it is not the computer's own.
    """
    clients: dict[tuple[str, str], int] = {}
    for text in fdinfo:
        fields = dict(line.split(":", 1) for line in text.splitlines() if line.startswith("drm-") and ":" in line)
        if "drm-client-id" not in fields:
            continue
        total = 0
        for name, value in fields.items():
            region = name.removeprefix("drm-resident-")
            if region == name or region.startswith(("vram", "local", "stolen")):
                continue
            number, _, unit = value.strip().partition(" ")
            if number.isdigit():
                total += int(number) * {"KiB": 1024, "MiB": 1024**2}.get(unit.strip(), 1)
        clients[(fields.get("drm-pdev", "").strip(), fields["drm-client-id"].strip())] = total
    return sum(clients.values())


def _read_gpu_memory(pid: int) -> int:
    texts = []
    try:
        for entry in Path(f"/proc/{pid}/fdinfo").iterdir():
            try:
                text = entry.read_text(encoding="ascii", errors="ignore")
            except OSError:
                continue  # closed in the meantime
            if "drm-client-id" in text:
                texts.append(text)
    except OSError:
        return 0
    return parse_gpu_memory(texts)


def process_memory(pid: int) -> int:
    """Return the memory a program holds, in bytes. Zero when it is gone."""
    if sys.platform == "win32":
        return _read_windows_process_memory(pid)
    if sys.platform == "darwin":
        try:
            return int(_run_text("ps", "-o", "rss=", "-p", str(pid)).strip()) * 1024
        except ValueError:
            return 0
    try:
        own = int(Path(f"/proc/{pid}/statm").read_text(encoding="ascii").split()[1]) * _PAGE
    except (OSError, ValueError, IndexError):
        return 0
    return own + _read_gpu_memory(pid)


def mapped_memory(pid: int) -> int:
    """Return the part of `process_memory` that only mirrors files, such as the file of a model.

    The system can take it back at any time, so it counts as free memory in `read_memory`.
    """
    if sys.platform in ("win32", "darwin"):
        return 0
    try:
        for line in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("RssFile:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


class CpuMeter:
    """Measures processor use between two calls, as a share of the whole computer."""

    def __init__(self) -> None:
        self._last: dict[int | None, tuple[float, float]] = {}

    def percent(self, pid: int | None = None) -> float:
        """Return the use since the last call for one program, or for everything."""
        now = time.monotonic()
        busy = self._busy_seconds(pid)
        before = self._last.get(pid)
        if pid is not None:
            self._last = {k: v for k, v in self._last.items() if k in (None, pid)}  # forget ended programs
        self._last[pid] = (now, busy)
        if before is None or now - before[0] < 0.05:
            return 0.0
        share = (busy - before[1]) / (now - before[0]) / (os.cpu_count() or 1)
        return round(min(100.0, max(0.0, share * 100)), 1)

    @staticmethod
    def _busy_seconds(pid: int | None) -> float:
        if sys.platform == "win32":
            return 0.0 if pid is None else _read_windows_process_cpu(pid)
        if sys.platform == "darwin":
            if pid is None:
                return 0.0
            try:
                return _parse_ps_seconds(_run_text("ps", "-o", "cputime=", "-p", str(pid)))
            except ValueError:
                return 0.0
        try:
            if pid is None:
                fields = Path("/proc/stat").read_text(encoding="ascii").split("\n", 1)[0].split()[1:]
                idle = int(fields[3]) + int(fields[4])
                return (sum(int(f) for f in fields[:8]) - idle) / _TICKS
            # The program's name is in brackets and can contain spaces
            after_name = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rpartition(")")[2].split()
            return (int(after_name[11]) + int(after_name[12])) / _TICKS
        except (OSError, ValueError, IndexError):
            return 0.0
