"""Keeps the app's password away from the programs that the app starts, such as the tests a model has written.

The window hands it over in the environment. Taking it out of `os.environ` is not enough: on Linux and macOS, the
system goes on showing the variables and arguments that a program was started with to every program of the user.
"""

from __future__ import annotations

import ctypes
import os
import re
import sys
from contextlib import suppress
from pathlib import Path

NAME = "HARNASS_AUTH_TOKEN"
_PR_SET_DUMPABLE = 4


def take_password() -> str:
    """Return the password from the environment, and take it out of there."""
    place = None
    if sys.platform == "darwin":
        with suppress(OSError, AttributeError):
            getenv = ctypes.CDLL(None).getenv
            getenv.restype, getenv.argtypes = ctypes.c_void_p, [ctypes.c_char_p]
            place = getenv(NAME.encode())
    password = os.environ.pop(NAME, "")
    if place and password:
        ctypes.memset(place, 0, len(os.fsencode(password)))
    return password.strip()


def hide(password: str) -> None:
    """Linux: blank the password where /proc shows how this program was started, and keep others out of its memory.

    A program that runs as root still sees everything.
    """
    if not sys.platform.startswith("linux"):
        return
    # Only as the password, because a short one can also be a part of other words, which the programs of the app still need
    said = rb"(?:^|\0)(?:%s=|--a[a-z-]*[=\0])(%s)(?=\0|$)" % (NAME.encode(), re.escape(os.fsencode(password)))
    with suppress(OSError, ValueError, IndexError):
        # After the name: arg_start, arg_end, env_start and env_end are the fields 48 to 51, see `man proc_pid_stat`
        fields = [int(field) for field in Path("/proc/self/stat").read_bytes().rpartition(b")")[2].split()[1:]]
        for start, end in (fields[44:46], fields[46:48]):
            shown = ctypes.string_at(start, end - start) if password and start else b""
            for found in re.finditer(said, shown):
                ctypes.memset(start + found.start(1), 0, len(found[1]))
    with suppress(OSError, AttributeError):
        ctypes.CDLL(None).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0)
