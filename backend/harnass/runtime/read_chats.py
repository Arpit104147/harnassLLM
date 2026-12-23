"""Keep what the engine has read on the disk, so that a chat is not read anew after a new load.

llama.cpp does the work itself. It writes when it ends or goes to sleep, and reads what fits
when it starts. The files hold the text of the chats, and the app cannot see which file belongs
to which chat, so deleting empties the whole folder.
"""

from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path


FLAGS = ("--cache-disk", "--cache-disk-max-size")
_MIB = 1024**2  # what the engine counts in
_GB = 10**9  # what the app shows sizes in
_KEEP_FREE = 5 * _GB  # of the disk, whatever the user chose
_LEAST = _GB // 2  # less than this is not worth it
NO_ROOM = "There is not enough free space on the disk. 5 GB always stay free."


def folder(data_dir: Path) -> Path:
    """The one folder for all models. The engine tells their files apart."""
    return data_dir / "read_chats"


def make_folder(data_dir: Path) -> Path:
    """Create the folder, which only the user may open."""
    path = folder(data_dir)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def used_bytes(data_dir: Path) -> int:
    total = 0
    with contextlib.suppress(OSError), os.scandir(folder(data_dir)) as entries:
        for entry in entries:
            with contextlib.suppress(OSError):  # the engine may remove one right now
                total += entry.stat(follow_symlinks=False).st_size
    return total


def limit_bytes(data_dir: Path, chosen_gb: int) -> int:
    """How much the engine may use: what was chosen, or less if the disk is full. 0 is too little."""
    there = next(path for path in (data_dir, *data_dir.parents) if path.exists())
    # What the folder uses already is the engine's to use again
    room = shutil.disk_usage(there).free + used_bytes(data_dir) - _KEEP_FREE
    allowed = min(chosen_gb * _GB, room)
    return allowed // _MIB * _MIB if allowed >= _LEAST else 0


def empty(data_dir: Path) -> None:
    """Delete everything in the folder. The folder stays, because a running engine writes there."""
    with contextlib.suppress(OSError), os.scandir(folder(data_dir)) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path, ignore_errors=True)
            else:
                with contextlib.suppress(OSError):
                    os.unlink(entry.path)


# An engine that runs while something is deleted still has that text, and writes it when it ends.
# The note is a file, so that it counts even if the app is ended before the engine is.
def _note(data_dir: Path) -> Path:
    return data_dir / "read_chats.delete"


def empty_again_later(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    _note(data_dir).touch()


def waits_to_be_emptied(data_dir: Path) -> bool:
    return _note(data_dir).exists()


def empty_if_noted(data_dir: Path) -> None:
    """Delete again what an engine has written since. Call it once that engine has ended."""
    if waits_to_be_emptied(data_dir):
        empty(data_dir)
        _note(data_dir).unlink(missing_ok=True)
