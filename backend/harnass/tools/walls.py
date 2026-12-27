"""Walls around code that a model wrote. Linux itself keeps it away from files, programs and the network.

Python cannot do this alone: what is switched off in Python is still there in another module. So the process
that runs the code locks itself in before it reads the first line of it, with Landlock for files and seccomp
for system calls. Neither can be taken off again. Only Linux 6.2 or newer on Intel and AMD has all that is
needed; everywhere else `available` says no, and the user has to be asked before the code runs.
"""

from __future__ import annotations

from collections.abc import Iterable
import ctypes
import os
from pathlib import Path
import platform
import struct
import sys

# From linux/landlock.h
_CREATE_RULESET, _ADD_RULE, _RESTRICT_SELF = 444, 445, 446
_ASK_VERSION = 1
_PATH_BENEATH = 1
_WRITE_FILE, _READ_FILE, _READ_DIR = 1 << 1, 1 << 2, 1 << 3
_REMOVE_FILE, _MAKE_REG, _TRUNCATE = 1 << 5, 1 << 8, 1 << 14
_ALL_FILE_RIGHTS = (1 << 15) - 1  # everything up to version 3
_READ = _READ_FILE | _READ_DIR
_CHANGE = _READ | _WRITE_FILE | _REMOVE_FILE | _MAKE_REG | _TRUNCATE
_ONLY_FOR_FILES = _WRITE_FILE | _READ_FILE | _TRUNCATE
_OLDEST_VERSION = 3  # the first that also guards against emptying a file

# From linux/prctl.h, linux/seccomp.h and linux/audit.h
_NO_NEW_PRIVS, _SET_SECCOMP, _FILTER_MODE = 38, 22, 2
_ALLOW, _KILL, _FAIL = 0x7FFF0000, 0x80000000, 0x00050000
_EPERM, _ENOSYS = 1, 38
_X86_64 = 0xC000003E
_OTHER_NUMBERS_FROM = 0x40000000
_CLONE, _CLONE3, _THREAD = 56, 435, 0x10000
_LIMITS = 302

# System calls that Landlock says nothing about. The numbers are those of Intel and AMD processors
_FORBIDDEN = (
    # the network, also through io_uring
    *(41, 42, 43, 44, 45, 46, 47, 49, 50, 53, 288, 299, 307, 425, 426, 427),
    # other programs: start them, stop them, look into them
    *(57, 58, 59, 322, 62, 129, 200, 234, 297, 424, 434, 438, 101, 310, 311),
    # memory and messages that programs share, and how much of the computer another one gets
    *(29, 30, 31, 64, 65, 66, 67, 68, 69, 70, 71, 220, 240, 141, 142, 144, 203, 251, 314),
    # who owns a file and who may open it, its times and attributes
    *(90, 91, 92, 93, 94, 132, 188, 189, 190, 197, 198, 199, 235, 260, 261, 268, 280, 452),
    # the system itself
    *(155, 165, 166, 248, 249, 250, 272, 298, 308, 321),
)

# What Python needs from the system while it runs: libraries, time zones and random numbers
_SYSTEM_FILES = (
    "/usr/lib", "/usr/lib64", "/usr/local/lib", "/lib", "/lib64", "/usr/share/zoneinfo",
    "/etc/ld.so.cache", "/etc/localtime", "/dev/null", "/dev/urandom",
)  # fmt: skip


def _system_call(number: int, *arguments: object) -> int:
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    result = libc.syscall(ctypes.c_long(number), *arguments)
    if result < 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    return int(result)


def available() -> bool:
    """Tell whether this computer can wall a process in. It costs one system call."""
    if sys.platform != "linux" or platform.machine() != "x86_64" or sys.maxsize < 2**32:
        return False
    try:
        version = _system_call(_CREATE_RULESET, None, ctypes.c_size_t(0), ctypes.c_uint32(_ASK_VERSION))
    except (OSError, AttributeError):
        return False
    return version >= _OLDEST_VERSION


def python_files() -> list[Path]:
    """Return where this Python has its own files, which it may read when the code imports something."""
    found = [sys.prefix, sys.base_prefix, sys.exec_prefix, *sys.path]
    if getattr(sys, "frozen", False):  # an installed app has its modules in a file beside the program
        found += [str(Path(sys.executable).parent), getattr(sys, "_MEIPASS", "")]
    return [Path(p).resolve() for p in dict.fromkeys(found) if p and Path(p).exists()]


def _guard_files(readable: Iterable[Path], writable: Iterable[Path], listable: Iterable[Path]) -> None:
    rules = struct.pack("=Q", _ALL_FILE_RIGHTS)
    ruleset = _system_call(_CREATE_RULESET, rules, ctypes.c_size_t(len(rules)), ctypes.c_uint32(0))
    try:
        wanted = [
            *((path, _READ) for path in (*readable, *map(Path, _SYSTEM_FILES))),
            *((path, _CHANGE) for path in writable),
            *((path, _READ_DIR) for path in listable),
        ]
        for path, rights in wanted:
            try:
                folder = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except OSError:
                continue  # not every system has every folder
            try:
                if not path.is_dir():
                    rights &= _ONLY_FOR_FILES
                rule = struct.pack("=Qi", rights, folder)
                _system_call(
                    _ADD_RULE, ctypes.c_int(ruleset), ctypes.c_int(_PATH_BENEATH), rule, ctypes.c_uint32(0)
                )
            finally:
                os.close(folder)
        _system_call(_RESTRICT_SELF, ctypes.c_int(ruleset), ctypes.c_uint32(0))
    finally:
        os.close(ruleset)


def _filter_program() -> bytes:
    """Write the little program with which the kernel looks at each system call."""
    load, equal, at_least, has_bits, give_back = 0x20, 0x15, 0x35, 0x45, 0x06
    checks: list[tuple[int, str, str, int]] = [
        (load, "", "", 4),
        (equal, "", "kill", _X86_64),
        (load, "", "", 0),
        (at_least, "refuse", "", _OTHER_NUMBERS_FROM),
        *((equal, "refuse", "", number) for number in _FORBIDDEN),
        (equal, "unknown", "", _CLONE3),  # its flags cannot be read here, and the libraries then use the older one
        (equal, "limits", "", _LIMITS),
        (equal, "", "allow", _CLONE),
        (load, "", "", 16),
        (has_bits, "allow", "refuse", _THREAD),  # a thread, but no second process
        (load, "", "", 16),
        (equal, "allow", "refuse", 0),  # its own limits, but not those of another program
    ]
    ends = {"allow": _ALLOW, "refuse": _FAIL | _EPERM, "unknown": _FAIL | _ENOSYS, "kill": _KILL}
    places = {name: len(checks) + i for i, name in enumerate(ends)}
    places["limits"] = len(checks) - 2

    def far(name: str, here: int) -> int:
        return places[name] - here - 1 if name else 0

    program = [struct.pack("=HBBI", c, far(yes, i), far(no, i), k) for i, (c, yes, no, k) in enumerate(checks)]
    return b"".join([*program, *(struct.pack("=HBBI", give_back, 0, 0, k) for k in ends.values())])


def _guard_system_calls() -> None:
    program = _filter_program()
    held = ctypes.create_string_buffer(program, len(program))
    # A length, a gap up to the next 8 bytes, and the address of the program
    description = struct.pack("=H6xQ", len(program) // 8, ctypes.addressof(held))
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_SET_SECCOMP, ctypes.c_ulong(_FILTER_MODE), description, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "The system calls could not be limited.")


def raise_walls(readable: Iterable[Path], writable: Iterable[Path], listable: Iterable[Path] = ()) -> None:
    """Lock this process in for good: it only reads `readable`, only changes `writable`, and starts nothing.

    Of `listable` it sees the names in the folder, but not what is in the files. Raises OSError if any part
    of it fails, so that nobody runs code behind half a wall.
    """
    if not available():
        raise OSError("This system cannot wall a program in.")
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "The rights of this program could not be limited.")
    _guard_files(readable, writable, listable)
    _guard_system_calls()
