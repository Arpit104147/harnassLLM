"""Memory and processor use, read from the system's own files."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path


_PAGE = os.sysconf("SC_PAGE_SIZE")
_TICKS = os.sysconf("SC_CLK_TCK")


@dataclass(frozen=True)
class Memory:
    """Memory of the whole computer, in bytes."""

    total: int
    available: int


def read_memory() -> Memory:
    """Return how much memory there is and how much could be used right now."""
    values: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            name, _, rest = line.partition(":")
            values[name] = int(rest.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        return Memory(0, 0)
    return Memory(values.get("MemTotal", 0), values.get("MemAvailable", 0))


def process_memory(pid: int) -> int:
    """Return the memory a program holds, in bytes. Zero when it is gone."""
    try:
        return int(Path(f"/proc/{pid}/statm").read_text(encoding="ascii").split()[1]) * _PAGE
    except (OSError, ValueError, IndexError):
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
