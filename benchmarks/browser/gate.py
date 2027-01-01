"""A small proxy for the trial: the only way out that a browser is given, which writes down everything that comes to it.

It is not the app's gate of step 5.1 but the measuring tool for it. It leads to this computer only: a name that is not
this computer gets an answer that says so, and nothing ever goes to the internet.
"""

from __future__ import annotations

import base64
import socket
import socketserver
import threading
from contextlib import suppress
from types import TracebackType
from typing import Any, Self
from urllib.parse import urlsplit

_HERE = {"127.0.0.1": "127.0.0.1", "localhost": "127.0.0.1", "::1": "::1"}
_BAD = b"HTTP/1.1 502 Not here\r\nContent-Length: 9\r\nConnection: close\r\nAccess-Control-Allow-Origin: *\r\n\r\nnot here\n"
_WHO = b'HTTP/1.1 407 Who are you\r\nProxy-Authenticate: Basic realm="gate"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n'


class Gate(socketserver.ThreadingTCPServer):
    """One proxy on a free port of this computer. With a `secret` it asks for a name and a password."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, secret: str = "") -> None:
        super().__init__(("127.0.0.1", 0), _Visit)
        self.secret = f"Basic {base64.b64encode(secret.encode()).decode()}" if secret else ""
        self.came: list[dict[str, Any]] = []
        self.ports: set[int] = set()  # from which it went on itself, to know its own visits at the other end
        self._thread = threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        self.shutdown()
        self.server_close()

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A browser that hangs up in the middle is no error."""

    @property
    def address(self) -> str:
        return f"127.0.0.1:{self.server_address[1]}"

    def forget(self) -> None:
        self.came.clear()
        self.ports.clear()


class _Visit(socketserver.BaseRequestHandler):
    server: Gate
    request: socket.socket

    def handle(self) -> None:
        self.request.settimeout(30)
        visit: dict[str, Any] = {"way": "nothing said", "host": "", "port": 0, "path": "", "query": "", "known": True}
        self.server.came.append(visit)  # at once, because a browser also opens connections ahead and says nothing
        head, rest = self._head()
        if not head:
            return
        first, *lines = head.decode("latin-1").split("\r\n")
        method, target = (first.split(" ") + ["", ""])[:2]
        known = not self.server.secret or any(
            line.lower().startswith("proxy-authorization:") and line.split(":", 1)[1].strip() == self.server.secret for line in lines
        )
        through = method == "CONNECT"
        try:
            parts = urlsplit(f"//{target}" if through else target)
            host, port = parts.hostname or "", parts.port or (443 if parts.scheme in ("https", "wss") else 80)
        except ValueError:
            host, port, parts = target, 0, urlsplit("")
        visit |= {"way": "tunnel" if through else method, "host": host, "port": port, "path": parts.path, "query": parts.query, "known": known}
        if not known:
            self.request.sendall(_WHO)
            return
        other = self._go_on(host, port)
        if other is None:
            self.request.sendall(_BAD)
            return
        with other:
            if through:
                self.request.sendall(b"HTTP/1.1 200 Here you are\r\n\r\n")
            else:
                place = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                other.sendall(self._rewritten(method, place, lines) + rest)
                rest = b""
            if rest:
                other.sendall(rest)
            self._both_ways(other)

    def _head(self) -> tuple[bytes, bytes]:
        """The head of the request, and what already came behind it."""
        said = b""
        with suppress(OSError):
            while b"\r\n\r\n" not in said and len(said) < 65_536:
                more = self.request.recv(8192)
                if not more:
                    return b"", b""
                said += more
        head, end, rest = said.partition(b"\r\n\r\n")
        return (head, rest) if end else (b"", b"")

    def _go_on(self, host: str, port: int) -> socket.socket | None:
        """A connection to this computer, or None for any other place. Names are never looked up."""
        place = _HERE.get(host.lower())
        if place is None or not port:
            return None
        other = socket.socket(socket.AF_INET6 if ":" in place else socket.AF_INET, socket.SOCK_STREAM)
        try:
            other.settimeout(5)
            other.bind((place, 0))  # the port is known before the visit begins, so that the other end never sees a stranger
            self.server.ports.add(other.getsockname()[1])
            other.connect((place, port))
        except OSError:
            other.close()
            return None
        return other

    @staticmethod
    def _rewritten(method: str, place: str, lines: list[str]) -> bytes:
        """The request as a server wants it: without the address, and with one request for each connection."""
        kept = [line for line in lines if not line.lower().startswith("proxy-")]
        if not any(line.lower().startswith("upgrade:") for line in kept):
            kept = [*(line for line in kept if not line.lower().startswith("connection:")), "Connection: close"]
        return "\r\n".join([f"{method} {place} HTTP/1.1", *kept, "", ""]).encode("latin-1")

    def _both_ways(self, other: socket.socket) -> None:
        """Carry what one side says to the other, until one of them hangs up."""
        back = threading.Thread(target=_carry, args=(other, self.request), daemon=True)
        back.start()
        _carry(self.request, other)
        back.join(30)


def _carry(source: socket.socket, target: socket.socket) -> None:
    with suppress(OSError):
        while data := source.recv(65_536):
            target.sendall(data)
    with suppress(OSError):
        target.shutdown(socket.SHUT_WR)
