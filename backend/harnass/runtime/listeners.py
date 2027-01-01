"""Who listens on a port of this computer. Quick enough to be asked for every request of a page, but only on Linux."""

from __future__ import annotations

import os
import sys
from contextlib import suppress
from pathlib import Path

# Where 127.0.0.1 and ::1 arrive, as the system writes addresses there: in its own order of bytes
_ALL_4, _OWN_4 = "00000000", "0100007F" if sys.byteorder == "little" else "7F000001"
_OWN_6 = "01000000" if sys.byteorder == "little" else "00000001"
_MAPPED = "FFFF0000" if sys.byteorder == "little" else "0000FFFF"
_HERE = frozenset({_ALL_4, _OWN_4, _ALL_4 * 4, _ALL_4 * 3 + _OWN_6, _ALL_4 * 2 + _MAPPED + _OWN_4})
_LISTENS = "0A"


def listeners() -> dict[int, frozenset[int]] | None:
    """The sockets that answer at this computer's own address, by port. None where the system does not say."""
    if sys.platform != "linux":
        return None
    found: dict[int, set[int]] = {}
    for name in ("tcp", "tcp6"):
        try:
            with open(f"/proc/net/{name}", encoding="ascii") as table:
                next(table, None)
                for line in table:
                    fields = line.split()
                    if fields[3] != _LISTENS:
                        break  # those that listen come first, and the connections behind them can be thousands
                    address, _, port = fields[1].rpartition(":")
                    if address in _HERE:
                        found.setdefault(int(port, 16), set()).add(int(fields[9]))
        except (OSError, ValueError, IndexError):
            if name == "tcp":
                return None
            # A computer without IPv6 has no second list
    return {port: frozenset(sockets) for port, sockets in found.items()}


def holders(sockets: frozenset[int]) -> dict[int, set[int]]:
    """The programs that hold these sockets. One of another user, such as Docker's, is not told and stays empty."""
    names = {f"socket:[{number}]": number for number in sockets}
    found: dict[int, set[int]] = {number: set() for number in sockets}
    for program in Path("/proc").iterdir():
        if not program.name.isdigit():
            continue
        with suppress(OSError):  # it ended just now, or belongs to somebody else
            for handle in os.scandir(program / "fd"):
                with suppress(OSError):
                    if (number := names.get(os.readlink(handle.path))) is not None:
                        found[number].add(int(program.name))
    return found


def started_by(pid: int, starter: int) -> bool:
    """Whether a program was started by another one, also over several steps or after one between them has ended."""
    with suppress(OSError):
        if os.getsid(pid) == starter:
            return True
    with suppress(OSError, ValueError, IndexError):
        while pid > 1:
            if pid == starter:
                return True
            # The program's name is in brackets and can contain spaces
            pid = int(Path(f"/proc/{pid}/stat").read_text("utf-8", "replace").rpartition(")")[2].split()[1])
    return False
