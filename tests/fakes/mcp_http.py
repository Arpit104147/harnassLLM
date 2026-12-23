"""The stand-in for MCP servers at an address of this computer. More words change what it does:
  "streams"    answers as an event stream
  "says-400"   says 400 when it does not know a connection, not 404 as it should
"""

import contextlib
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.fakes.mcp_server import NEWEST, Server


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: "HttpServer"

    def log_message(self, *_: object) -> None:
        pass

    def _send(self, status: int, body: object = None, kind: str = "application/json", **headers: str) -> None:
        raw = body.encode() if isinstance(body, str) else json.dumps(body).encode() if body is not None else b""
        self.send_response(status)
        for name, value in {"Content-Type": kind, "Content-Length": str(len(raw)), **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        talk, words = self.server.talk, self.server.talk.words
        headers = {k.lower(): v for k, v in self.headers.items()}
        talk.heard(message, headers)
        if self.path == "/moved":
            return self._send(307, Location="/mcp")
        if self.path == "/elsewhere":
            return self._send(307, Location="http://example.invalid/mcp")
        if self.path == "/page":
            return self._send(200, "<html>Hello</html>", "text/html")
        if self.path not in ("/mcp", "/"):
            return self._send(404, "Not found", "text/plain")
        if self.server.key and headers.get("authorization") != f"Bearer {self.server.key}":
            return self._send(401, {"error": "invalid_token"})
        extra = {}
        if "new" in words:
            is_call = message.get("method") == "tools/call"
            name = message["params"].get("name") if is_call else None
            if (headers.get("mcp-protocol-version"), headers.get("mcp-method"), headers.get("mcp-name")) != (
                NEWEST, message["method"], name,
            ):  # fmt: skip
                error = {"code": -32020, "message": "Header mismatch"}
                return self._send(400, {"jsonrpc": "2.0", "id": message["id"], "error": error})
        elif message.get("method") == "initialize":
            self.server.sessions += 1
            extra = {"Mcp_Session_Id": f"s{self.server.sessions}"}
        elif message.get("method") == "server/discover":
            return self._send(400, "Bad Request: no session", "text/plain")
        elif headers.get("mcp-session-id") != f"s{self.server.sessions}":
            return self._send(400 if "says-400" in words else 404, "No such session", "text/plain")
        answer = talk.answer(message)
        if answer is None:
            return self._send(202, **extra)
        if "streams" in words:
            first = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"data": "working"}}
            events = f": hello\n\nid: 1\ndata:\n\ndata: {json.dumps(first)}\n\ndata: {json.dumps(answer)}\n\n"
            return self._send(200, events, "text/event-stream", **extra)
        self._send(400 if "new" in words and "error" in answer else 200, answer, **extra)

    def do_DELETE(self) -> None:
        self.server.talk.heard({"method": "DELETE"}, {k.lower(): v for k, v in self.headers.items()})
        self._send(204)


class HttpServer(ThreadingHTTPServer):
    """The same server at an address of this computer. Runs in the background until it is closed."""

    def __init__(self, *words: str, key: str = "") -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.talk = Server(list(words))
        self.key = key
        self.sessions = 0
        self.connections: list = []
        self.url = f"http://127.0.0.1:{self.server_port}/mcp"
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()

    def process_request(self, request, client_address) -> None:
        self.connections.append(request)
        super().process_request(request, client_address)

    def __enter__(self) -> "HttpServer":
        return self

    def __exit__(self, *_: object) -> None:
        self.shutdown()
        self.server_close()
        for connection in self.connections:
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)
