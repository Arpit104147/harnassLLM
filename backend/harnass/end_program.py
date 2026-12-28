"""Ends a program on Windows with everything it has started. Elsewhere, a signal to its group does that."""

from __future__ import annotations

import subprocess
from contextlib import suppress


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
