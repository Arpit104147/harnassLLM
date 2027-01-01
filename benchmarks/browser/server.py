"""The local server that the pages of the trial talk to, and that keeps who asked it for what.

The same idea as the server in `tests/test_in_a_real_browser.py`, with what the trial needs more: redirects, a WebSocket that
answers, a stream of events, a download, and the port that each connection came from. With that port one can tell whether
a request came through the gate or round it.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import mimetypes
import struct
import threading
import time
from contextlib import suppress
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from urllib.parse import parse_qs, unquote, urlsplit


class Site(http.server.ThreadingHTTPServer):
    """Gives out the files of a folder on this computer only, and writes down every connection and request."""

    daemon_threads = True

    def __init__(self, root: Path | None = None) -> None:
        super().__init__(("127.0.0.1", 0), _Answer)
        self.root = root.resolve() if root else None
        self.asked: list[dict[str, Any]] = []
        self.connected: list[int] = []  # the port at the other end of each connection
        self.messages: list[str] = []  # what came over a WebSocket
        self._thread = threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True)

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        self.shutdown()
        self.server_close()

    def verify_request(self, request: Any, client_address: Any) -> bool:
        self.connected.append(client_address[1])
        return True

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A browser that hangs up in the middle is nothing to write home about."""

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def forget(self) -> None:
        self.asked.clear()
        self.connected.clear()
        self.messages.clear()


class _Answer(http.server.BaseHTTPRequestHandler):
    server: Site
    protocol_version = "HTTP/1.1"
    timeout = 30

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        query = {name: values[0] for name, values in parse_qs(parts.query).items()}
        self._note(parts.path, parts.query)
        if parts.path == "/go":
            self._send(302, b"", "text/plain", {"Location": query.get("to", "/")})
        elif parts.path == "/echo" and "websocket" in self.headers.get("Upgrade", "").lower():
            self._talk()
        elif parts.path == "/events":
            self._stream()
        elif parts.path == "/download":
            self._send(200, b"trial " * 100, "application/octet-stream", {"Content-Disposition": 'attachment; filename="trial.bin"'})
        elif parts.path.startswith("/seen/"):
            self._send(200, b"seen", "text/plain")
        elif found := self._file(parts.path):
            kind = {".js": "text/javascript", ".mjs": "text/javascript"}.get(found.suffix) or mimetypes.guess_type(found.name)[0]
            self._send(200, found.read_bytes(), kind or "application/octet-stream")
        else:
            self._send(404, b"not here", "text/plain")

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._note(urlsplit(self.path).path, body.decode("utf-8", "replace")[:500])
        self._send(200, b"<!doctype html><title>Sent</title><p id=said>Thank you</p>", "text/html")

    def do_OPTIONS(self) -> None:
        self._send(204, b"", "text/plain")

    def _note(self, path: str, query: str) -> None:
        self.server.asked.append(
            {"method": self.command, "host": self.headers.get("Host", ""), "path": path, "query": query, "from": self.client_address[1]}
        )

    def _file(self, path: str) -> Path | None:
        if self.server.root is None:
            return None
        place = (self.server.root / unquote(path).lstrip("/")).resolve()
        return place if place.is_file() and place.is_relative_to(self.server.root) else None

    def _send(self, status: int, body: bytes, kind: str, more: dict[str, str] | None = None) -> None:
        self.send_response(status)
        facts = {
            "Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store", "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "*", "Access-Control-Allow-Private-Network": "true", "Service-Worker-Allowed": "/",
        }  # fmt: skip
        for name, value in (facts | (more or {})).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _stream(self) -> None:
        self.send_response(200)
        facts = {"Content-Type": "text/event-stream", "Cache-Control": "no-store", "Access-Control-Allow-Origin": "*", "Connection": "close"}
        for name, value in facts.items():
            self.send_header(name, value)
        self.end_headers()
        with suppress(OSError):
            for number in range(3):
                self.wfile.write(f"data: event {number}\n\n".encode())
                self.wfile.flush()
                time.sleep(0.2)
        self.close_connection = True

    # ------------------------------------------------------------------ the WebSocket

    def _talk(self) -> None:
        """Answer each message with `echo: ` in front of it, until the page hangs up."""
        key = self.headers.get("Sec-WebSocket-Key", "") + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        accept = base64.b64encode(hashlib.sha1(key.encode(), usedforsecurity=False).digest()).decode()
        self.send_response(101)
        for name, value in (("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Sec-WebSocket-Accept", accept)):
            self.send_header(name, value)
        self.end_headers()
        self.close_connection = True
        with suppress(OSError, struct.error):
            while (message := self._hear()) is not None:
                self.server.messages.append(message)
                data = f"echo: {message}".encode()[:60_000]
                head = bytes([0x81]) + (bytes([len(data)]) if len(data) < 126 else bytes([126]) + struct.pack(">H", len(data)))
                self.wfile.write(head + data)
                self.wfile.flush()

    def _hear(self) -> str | None:
        """One message of the page, or None when it says goodbye."""
        first, second = struct.unpack("BB", self.rfile.read(2))
        size = second & 0x7F
        if size == 126:
            size = struct.unpack(">H", self.rfile.read(2))[0]
        elif size == 127:
            size = struct.unpack(">Q", self.rfile.read(8))[0]
        mask = self.rfile.read(4) if second & 0x80 else b"\0\0\0\0"
        data = bytes(byte ^ mask[i % 4] for i, byte in enumerate(self.rfile.read(size)))
        return None if first & 0x0F == 8 else data.decode("utf-8", "replace")

    def log_message(self, *_: object) -> None:
        """The list in `asked` is the log."""
