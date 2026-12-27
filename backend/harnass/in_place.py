"""Gives a finished file its real name, on every system.

Linux and macOS rename a file that somebody still has open. Windows refuses that, and there a virus
scanner or the search also opens every new file for a moment.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

_PAUSES = (0.05, 0.1, 0.2, 0.4, 0.8, 1.5, 3.0)  # seconds, about six in all


def put_in_place(draft: Path, target: Path) -> None:
    """Rename a file or a folder in one step. The app itself must have closed it before."""
    for pause in _PAUSES if sys.platform == "win32" else ():
        try:
            os.replace(draft, target)
            return
        except PermissionError:
            time.sleep(pause)
    os.replace(draft, target)


def delete(path: Path) -> None:
    """Delete a file that may be gone already."""
    for pause in _PAUSES if sys.platform == "win32" else ():
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(pause)
    path.unlink(missing_ok=True)


def delete_folder(folder: Path) -> None:
    """Delete a folder with all that is in it. Git makes its files read-only, and Windows keeps those."""

    def once_more(work: Callable[..., Any], path: str, _error: BaseException) -> None:
        os.chmod(path, stat.S_IWRITE)
        work(path)

    if sys.platform == "win32":
        shutil.rmtree(folder, onexc=once_more)
    else:
        shutil.rmtree(folder)
