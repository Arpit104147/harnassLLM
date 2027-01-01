"""The processes of a browser under trial: which there are, what they take, where they listen, and whether they are walled in.

Each system tells this in its own way, and none of it needs a package. A browser is known by the folder that its program
lies in, so nothing else on the computer is ever counted or ended.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_LINUX = sys.platform.startswith("linux")


@dataclass(frozen=True)
class Process:
    """One running program. The numbers of its memory are in bytes, as far as the list of the system has them."""

    pid: int
    command: str
    resident: int = 0
    private: int = 0

    @property
    def kind(self) -> str:
        """What a part of Chromium is for. The one without a name is the browser itself."""
        found = re.search(r"--type=([\w-]+)", self.command)
        special = re.search(r"--utility-sub-type=([\w.]+)", self.command)
        if "crashpad" in self.command.partition(" --")[0]:
            return "crash reporter"
        return f"{found[1]} {special[1].rsplit('.', 1)[-1]}" if found and special else found[1] if found else "browser"


def run(command: list[str], *, seconds: float = 30.0, text: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run a program of the system and keep what it says. Never asks for a password."""
    return subprocess.run(
        command, input=text, capture_output=True, encoding="utf-8", errors="replace", timeout=seconds, check=False,
        stdin=None if text is not None else subprocess.DEVNULL,
    )  # fmt: skip


def _ours(command: str, folder: str) -> bool:
    """Whether the program itself, or the script that an interpreter runs, lies in the folder."""
    folder = folder.rstrip("/\\")
    return any(part.lstrip('"').startswith(folder) for part in (command, command.partition(" ")[2]))


def of_folder(folder: Path) -> list[Process]:
    """Every running process whose program lies in this folder."""
    found = _linux() if _LINUX else _windows() if sys.platform == "win32" else _mac()
    return [process for process in found if process.pid != os.getpid() and _ours(process.command, str(folder))]


def _linux() -> list[Process]:
    found = []
    for place in Path("/proc").iterdir():
        if place.name.isdigit():
            with suppress(OSError):
                words = (place / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
                if words and "\nState:\tZ" not in (place / "status").read_text("utf-8", "replace"):
                    found.append(Process(int(place.name), words))
    return found


def _mac() -> list[Process]:
    found = []
    wanted = [word for name in ("pid", "rss", "stat", "command") for word in ("-o", f"{name}=")]  # one by one: macOS takes `=` only at the end
    for line in run(["ps", "-axww", *wanted]).stdout.splitlines():
        pid, resident, state, command = (line.split(None, 3) + ["", "", ""])[:4]
        if pid.isdigit() and not state.startswith("Z"):
            found.append(Process(int(pid), command, int(resident) * 1024))
    return found


def _windows() -> list[Process]:
    asked = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-CimInstance Win32_Process | "
        "Select-Object ProcessId,ExecutablePath,CommandLine,WorkingSetSize,PrivatePageCount | ConvertTo-Json -Compress"
    )
    said = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", asked], seconds=60).stdout
    found = []
    for item in json.loads(said.lstrip("\ufeff") or "[]"):
        program, command = item.get("ExecutablePath") or "", item.get("CommandLine") or ""
        # The path first: a command line may name its program without the folder
        words = command if command.lstrip('"').startswith(program) else f"{program} {command}"
        found.append(Process(int(item["ProcessId"]), words, int(item["WorkingSetSize"] or 0), int(item["PrivatePageCount"] or 0)))
    return found


# ---------------------------------------------------------------------------------------- memory


def _read(path: Path) -> str:
    """A file about a process. What a walled-in process shows only to the administrator is asked for with sudo, if that is free."""
    try:
        return path.read_text("utf-8", "replace")
    except OSError:
        with suppress(OSError, subprocess.TimeoutExpired):
            said = run(["sudo", "-n", "cat", str(path)], seconds=5)
            if said.returncode == 0:
                return said.stdout
    return ""


def memory(processes: Iterable[Process]) -> dict[str, Any]:
    """What these processes take together, in MB, and what kind of number that is."""
    listed = list(processes)
    parts: dict[str, float] = {}
    unread = 0
    if _LINUX:
        kind, others = "PSS: memory that several processes share is counted once", {"private": 0.0, "resident": 0.0}
        for process in listed:
            said = {key: int(value) for key, value in re.findall(r"^(\w+):\s+(\d+) kB", _read(Path(f"/proc/{process.pid}/smaps_rollup")), re.M)}
            if "Pss" not in said:
                unread += 1
                continue
            parts[process.kind] = parts.get(process.kind, 0.0) + said["Pss"] / 1024
            others["private"] += (said.get("Private_Clean", 0) + said.get("Private_Dirty", 0)) / 1024
            others["resident"] += said.get("Rss", 0) / 1024
    elif sys.platform == "win32":
        kind, others = "private bytes: what the processes asked for and share with nobody", {"working set": 0.0}
        for process in listed:
            parts[process.kind] = parts.get(process.kind, 0.0) + process.private / 2**20
            others["working set"] += process.resident / 2**20
    else:
        prints = _footprints(listed)
        kind = "footprint: what Activity Monitor shows as memory" if prints else "RSS: shared memory is counted in every process again"
        others = {"resident": sum(process.resident for process in listed) / 2**20}
        for process in listed:
            unread += bool(prints) and process.pid not in prints
            size = prints.get(process.pid, 0.0) if prints else process.resident / 2**20
            parts[process.kind] = parts.get(process.kind, 0.0) + size
    return {
        "mb": round(sum(parts.values()), 1), "kind": kind, "processes": len(listed), "not_readable": unread,
        "parts": {name: round(size, 1) for name, size in sorted(parts.items(), key=lambda part: -part[1])},
        "others": {name: round(size, 1) for name, size in others.items()},
    }  # fmt: skip


_SIZES = {"B": 1 / 2**20, "KB": 1 / 1024, "MB": 1.0, "GB": 1024.0}


def _footprints(processes: list[Process]) -> dict[int, float]:
    """The footprint of each process in MB, which macOS tells with a program of its own. Empty if it does not."""
    found = {}
    for process in processes:
        with suppress(OSError, subprocess.TimeoutExpired):
            said = run(["/usr/bin/footprint", str(process.pid)], seconds=15).stdout
            if size := re.search(r"[Ff]ootprint:\s*([\d.]+)\s*([KMG]?B)\b", said):
                found[process.pid] = float(size[1]) * _SIZES[size[2]]
    return found


def free_memory() -> int:
    """How much memory a new program could take now, in MB. 0 if the system does not say."""
    with suppress(OSError, ValueError, subprocess.TimeoutExpired):
        if _LINUX:
            return int(re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())[1]) // 1024  # type: ignore[index]
        if sys.platform == "win32":
            asked = "(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory"
            return int(run(["powershell", "-NoProfile", "-NonInteractive", "-Command", asked]).stdout) // 1024
        said = run(["vm_stat"]).stdout
        size = int((re.search(r"page size of (\d+)", said) or [0, "4096"])[1])
        pages = {name.strip(): int(count) for name, count in re.findall(r"^Pages ([\w -]+):\s+(\d+)", said, re.M)}
        return sum(pages.get(name, 0) for name in ("free", "inactive", "speculative", "purgeable")) * size // 2**20
    return 0


# ---------------------------------------------------------------------------------------- where they listen and connect


def listening(processes: Iterable[Process]) -> list[str]:
    """The addresses at which these processes wait for somebody to connect over the network."""
    return sorted({line for line in _sockets(processes) if line.endswith(" LISTEN")})


def connections(processes: Iterable[Process]) -> list[str]:
    """Every network address that these processes have open now, each with its state."""
    return sorted(set(_sockets(processes)))


def _sockets(processes: Iterable[Process]) -> list[str]:
    pids = {process.pid for process in processes}
    if not pids:
        return []
    if _LINUX:
        return _linux_sockets(pids)
    if sys.platform == "win32":
        found = []
        for version in ("TCP", "TCPv6"):
            for line in run(["netstat", "-ano", "-p", version]).stdout.splitlines():
                words = line.split()
                if len(words) == 5 and words[4].isdigit() and int(words[4]) in pids:
                    found.append(f"{words[1]} -> {words[2]} {'LISTEN' if words[3] == 'LISTENING' else words[3]}")
        return found
    said = run(["lsof", "-nP", "-a", "-i", "-p", ",".join(map(str, pids))]).stdout.splitlines()[1:]
    return [" ".join(line.split()[7:]).replace("(", "").replace(")", "") for line in said]


def _linux_sockets(pids: set[int]) -> list[str]:
    own = set()
    for pid in pids:
        with suppress(OSError):
            for handle in Path(f"/proc/{pid}/fd").iterdir():
                with suppress(OSError):
                    if found := re.match(r"socket:\[(\d+)\]", os.readlink(handle)):
                        own.add(found[1])
    states, found_all = {"01": "ESTABLISHED", "02": "SYN_SENT", "0A": "LISTEN"}, []
    for name in ("tcp", "tcp6", "udp", "udp6"):
        with suppress(OSError):
            for line in Path(f"/proc/net/{name}").read_text().splitlines()[1:]:
                words = line.split()
                if words[9] in own:
                    state = "UDP" if name.startswith("udp") else states.get(words[3], words[3])
                    found_all.append(f"{_address(words[1])} -> {_address(words[2])} {state}")
    return found_all


def _address(raw: str) -> str:
    host, _, port = raw.partition(":")
    parts = bytes.fromhex(host)
    if len(parts) == 4:
        return f"{'.'.join(str(part) for part in reversed(parts))}:{int(port, 16)}"
    return f"[{host.lower()}]:{int(port, 16)}"


# ---------------------------------------------------------------------------------------- the walls of a page


def walls(process: Process) -> dict[str, Any]:
    """What Linux says about the walls around one process. Chromium's own are a filter for system calls and rooms of its own."""
    if not _LINUX:
        return {"said": "this system has no such list"}
    status = dict(line.split(":\t", 1) for line in _read(Path(f"/proc/{process.pid}/status")).splitlines() if ":\t" in line)
    rooms = {}
    for name in ("user", "pid", "net"):
        theirs, ours = _room(process.pid, name), _room(os.getpid(), name)
        rooms[name] = None if not theirs or not ours else theirs != ours
    return {
        "seccomp": int(status.get("Seccomp", "-1")), "no_new_rights": status.get("NoNewPrivs", "").strip() == "1",
        "own_rooms": rooms, "apparmor": _read(Path(f"/proc/{process.pid}/attr/current")).strip("\0\n "),
    }  # fmt: skip


def _room(pid: int, name: str) -> str:
    place = f"/proc/{pid}/ns/{name}"
    try:
        return os.readlink(place)
    except OSError:
        with suppress(OSError, subprocess.TimeoutExpired):
            return run(["sudo", "-n", "readlink", place], seconds=5).stdout.strip()
    return ""


# ---------------------------------------------------------------------------------------- the end


def end_all(folder: Path) -> list[str]:
    """End whatever is left of a browser, so that one check cannot disturb the next. Returns what was there."""
    try:
        left = of_folder(folder)
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:  # a list that did not come stops nothing
        return [f"nobody could look: {exc}"]
    for process in left:
        with suppress(OSError):
            os.kill(process.pid, signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)
    if left:
        time.sleep(0.3)
    return [process.kind for process in left]
