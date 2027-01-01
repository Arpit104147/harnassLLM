"""Runs one engine in a network of its own, which leads nowhere, and prints every name and address that it asked for.

Started by `system.unasked` with sudo and `unshare`, which give it a network of its own. `close_in` makes that network
usable and hands the rights back before anything else runs. In it every name leads to this computer: a small name server
writes down what is asked, and two listeners at the usual ports of the web write down who knocks. So an engine that wants
to report something to its makers believes that it can, and nothing leaves the computer.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from benchmarks.browser import start
from benchmarks.browser.gate import Gate
from benchmarks.browser.kit import show
from benchmarks.browser.server import Site
from harnass.runtime.devtools import BrowserError

_SECONDS = 12.0


class _Names(threading.Thread):
    """A name server that says 127.0.0.1 to every question and keeps the questions."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 53))
        self.asked: list[str] = []

    def run(self) -> None:
        while True:
            question, sender = self.socket.recvfrom(2048)
            name, kind, end = read_question(question)
            self.asked.append(f"{name} {({1: 'A', 28: 'AAAA', 65: 'HTTPS'}).get(kind, kind)}")
            answer = struct.pack(">HHHIH4s", 0xC00C, 1, 1, 30, 4, b"\x7f\0\0\x01") if kind == 1 else b""
            head = question[:2] + struct.pack(">HHHHH", 0x8180, 1, 1 if answer else 0, 0, 0)
            self.socket.sendto(head + question[12:end] + answer, sender)


def read_question(packet: bytes) -> tuple[str, int, int]:
    """The name and the kind of a question to a name server, and where the question ends in the packet."""
    at, parts = 12, []
    while size := packet[at]:
        parts.append(packet[at + 1 : at + 1 + size].decode("ascii", "replace"))
        at += size + 1
    return ".".join(parts), struct.unpack(">H", packet[at + 1 : at + 3])[0], at + 5


class _Door(threading.Thread):
    """Listens at a port of the web and keeps the first words of each visitor. In those of TLS the name stands in plain text."""

    def __init__(self, port: int) -> None:
        super().__init__(daemon=True)
        self.port = port
        self.socket = socket.create_server(("127.0.0.1", port))
        self.came: list[str] = []

    def run(self) -> None:
        while True:
            visitor, _ = self.socket.accept()
            with visitor, suppress(OSError):
                visitor.settimeout(1.0)
                words = visitor.recv(2048)
                names = re.findall(rb"(?:[a-z0-9-]+\.)+[a-z]{2,}", words)
                self.came.append(f"{self.port}: {names[0].decode() if names else words[:40]!r}")


async def watch(name: str, program: Path, *, telemetry: bool, gate: bool, flags: list[str], way: str) -> dict[str, Any]:
    names, doors = _Names(), [_Door(80), _Door(443)]
    for thread in (names, *doors):
        thread.start()
    here = Path(__file__).parent
    found: dict[str, Any] = {"method": "a closed network, in which every name leads to this computer"}
    with Site(here / "probes") as probes, Site() as other, Gate() as proxy:
        page = f"{probes.address}/gate.html?who=alone&other={other.port}&sockets={other.port}&warm={other.port}&only=fetch,missing_name,name_lookup"
        if name == "lightpanda":
            options = ("--http-proxy", f"http://{proxy.address}") if gate else ()
            started = start.lightpanda(program, flags=options, env={} if telemetry else None)
        else:  # without the app's rule against names, to see what would be looked up if only the gate stood in the way
            started = start.chromium(program, flags=flags, drop="--host-resolver-rules", way=way)
        async with started as engine:
            began = time.monotonic()
            await asyncio.sleep(2.0)
            found["before_any_page"] = {"names": sorted(set(names.asked)), "visits": [came for door in doors for came in door.came]}
            space = await engine.space(proxyServer=proxy.address, proxyBypassList="<-loopback>") if gate and name != "lightpanda" else ""
            tab = await engine.tab(space)
            try:
                await show(tab, page)
                found["page_saw"] = await tab.evaluate("window.finished", wait=15.0)
            except BrowserError as exc:
                found["page_saw"] = str(exc)
            await asyncio.sleep(max(0.0, _SECONDS - (time.monotonic() - began)))
    found |= {
        "names": sorted(set(names.asked)), "visits": [came for door in doors for came in door.came],
        "at_the_gate": sorted({f"{came['way']} {came['host']}:{came['port']}" for came in proxy.came}),
    }  # fmt: skip
    # The page itself asks for these two, so they say something about the page's ways and not about the engine
    found["names_by_itself"] = sorted({line.split()[0] for line in names.asked} - {"no-such-name.invalid", "looked-up.invalid"})
    return found


#: What `close_in` lays over the system's own files, in this closed room only: names come from our own name server alone
NAME_FILES = {
    "resolv.conf": "nameserver 127.0.0.1\noptions timeout:1 attempts:1\n",
    "nsswitch.conf": "passwd: files\ngroup: files\nhosts: files dns\n",
}


def close_in(user: int, group: int, home: str, names: str, rest: list[str]) -> None:
    """Switch on the one connection to this computer itself, let normal users take the low ports, ask only our own name
    server, and then begin again as the user who started the trial."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as any_socket:
        import fcntl  # both only on Linux
        import pwd

        up = struct.pack("16sH14s", b"lo", 0x1 | 0x40, b"")  # IFF_UP and IFF_RUNNING
        fcntl.ioctl(any_socket, 0x8914, up)  # SIOCSIFFLAGS
    Path("/proc/sys/net/ipv4/ip_unprivileged_port_start").write_text("0")
    groups = os.getgrouplist(pwd.getpwuid(user).pw_name, group)
    for name in NAME_FILES:
        subprocess.run(["mount", "--bind", f"{names}/{name}", f"/etc/{name}"], check=True)
    os.setgroups(groups)
    os.setgid(group)
    os.setuid(user)
    os.execve(sys.executable, [sys.executable, "-m", "benchmarks.browser.lonely", *rest], {**os.environ, "HOME": home})


def main() -> None:
    if sys.argv[1:2] == ["--close-in"]:
        user, group, home, names, *rest = sys.argv[2:]
        close_in(int(user), int(group), home, names, rest)
    asked = argparse.ArgumentParser()
    asked.add_argument("name")
    asked.add_argument("program", type=Path)
    asked.add_argument("--telemetry", action="store_true")
    asked.add_argument("--gate", action="store_true")
    asked.add_argument("--flag", action="append", default=[])
    asked.add_argument("--way", default="port")
    said = asked.parse_args()
    print("FOUND", json.dumps(asyncio.run(watch(said.name, said.program, telemetry=said.telemetry, gate=said.gate, flags=said.flag, way=said.way))))


if __name__ == "__main__":
    main()
