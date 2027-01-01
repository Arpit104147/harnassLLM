"""What tests ask the system about other programs. Linux shows it in `/proc`, macOS with `ps`."""

from __future__ import annotations

import subprocess
from pathlib import Path


def is_alive(pid: int) -> bool:
    """Whether a program runs. One that has ended and that nobody has picked up yet does not."""
    return _state_and_parent(pid)[0] not in ("", "Z")


def parent_of(pid: int) -> int:
    return _state_and_parent(pid)[1]


def children_of(parent: int, word: str) -> list[int]:
    """The programs that were started by this one and have the word in their command line."""
    if Path("/proc/self/stat").exists():
        rows = [(pid, _line_of(pid)) for pid in (int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit())]
    else:
        rows = [(int(line.split(None, 1)[0]), line) for line in _ps("-axww", "-o", "pid=", "-o", "command=").splitlines()]
    return [pid for pid, line in rows if word in line and parent_of(pid) == parent]


def _state_and_parent(pid: int) -> tuple[str, int]:
    try:
        words = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    except OSError:  # it is gone, or this system has no /proc
        words = [] if Path("/proc/self/stat").exists() else _ps("-o", "stat=", "-o", "ppid=", "-p", str(pid)).split()
    return (words[0][:1], int(words[1])) if words else ("", 0)


def _line_of(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
    except OSError:
        return ""


def _ps(*options: str) -> str:
    """On a Mac each column needs an `-o` of its own: what follows the first `=` is a title there."""
    return subprocess.run(["ps", *options], capture_output=True, text=True, check=False).stdout
