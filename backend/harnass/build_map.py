"""Builds the code map of a project in a process of its own, because it keeps the processor busy."""

from __future__ import annotations

import os
import sys
from pathlib import Path


NAME = "build-map"


def command(folder: Path, *, incremental: bool, force: bool) -> list[str]:
    """Return the command line that builds the map of `folder`."""
    # An installed app has no separate Python, so its one program does this job too
    program = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "harnass"]
    options = [*(["--incremental"] if incremental else []), *(["--force"] if force else [])]
    return [*program, NAME, str(folder), *options]


def main(arguments: list[str]) -> int:
    """Build the map as `command` asks for it, and return the exit code."""
    if sys.platform == "win32":
        import faulthandler

        # Avoid Windows ProcessPoolExecutor spawn deadlocks under PyInstaller (graphify #2173)
        os.environ.setdefault("GRAPHIFY_MAX_WORKERS", "1")
        faulthandler.dump_traceback_later(15, repeat=False)
    from graphify.watch import _rebuild_code

    folder, *options = arguments
    done = _rebuild_code(
        Path(folder),
        incremental="--incremental" in options,
        force="--force" in options,
        block_on_lock=True,
    )
    if sys.platform == "win32":
        import faulthandler

        faulthandler.cancel_dump_traceback_later()
    return 0 if done else 1
