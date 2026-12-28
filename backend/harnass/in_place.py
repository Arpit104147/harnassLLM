"""Gives a finished file its real name, on every system, and changes a file so that it is never half written.

Linux and macOS rename a file that somebody still has open. Windows refuses that, and there a virus
scanner or the search also opens every new file for a moment.
"""

from __future__ import annotations

import errno
import os
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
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


def write_whole(path: Path, data: bytes) -> None:
    """Replace the content of a file in one step and keep its rights. When that fails, it is as it was before.

    A full disk or a crash in the middle would otherwise leave half a file.
    """
    if not path.exists():
        try:
            path.write_bytes(data)
        except OSError:
            with suppress(OSError):
                path.unlink()
            raise
        return
    if not os.access(path, os.W_OK):  # it could be replaced nevertheless, but somebody protected it
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(path))
    try:
        _replace(path, data)
    except OSError as problem:
        if problem.errno not in (errno.EACCES, errno.EPERM, errno.EBUSY, errno.EXDEV):
            raise
        # Its folder cannot be changed, or the file itself is a place where something is mounted
        before = path.read_bytes()
        try:
            path.write_bytes(data)
        except OSError:
            with suppress(OSError):
                path.write_bytes(before)
            raise


def _replace(path: Path, data: bytes) -> None:
    info = path.stat()
    handle, draft = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".harnass-save")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            if hasattr(os, "fchown"):  # not on Windows, where a file takes the rights of its folder
                with suppress(OSError):
                    os.fchown(out.fileno(), info.st_uid, info.st_gid)
                os.fchmod(out.fileno(), stat.S_IMODE(info.st_mode))
            if hasattr(os, "listxattr"):  # only on Linux
                with suppress(OSError):
                    for name in os.listxattr(path):
                        os.setxattr(out.fileno(), name, os.getxattr(path, name))
            os.fsync(out.fileno())
        put_in_place(Path(draft), path)
    finally:
        with suppress(OSError):
            os.unlink(draft)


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
