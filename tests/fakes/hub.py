"""A stand-in for Hugging Face that runs on this computer: search, details, descriptions and files.

It answers like the real one where the app looks. Its attributes make things go wrong on purpose.
"""

import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, Self
from urllib.parse import parse_qs, unquote, urlsplit


class FakeHub:
    """Use it with `with`, or call `start()`. Models are found in the order they were added."""

    def __init__(self) -> None:
        self.models: dict[str, dict[str, Any]] = {}
        self.cards: dict[str, str] = {}
        self.files: dict[str, bytes] = {}  # by checksum
        # Path and headers of every request, to see what the app gives away
        self.asked: list[tuple[str, dict[str, str]]] = []
        self.offline = False
        self.refuse_with = 0  # answer everything with this error
        self.drops: list[int] = []  # after how many bytes the next connections break off
        self.damaged: set[str] = set()  # files that arrive with other content than promised
        self.can_continue = True
        self.bytes_per_second = 0
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def add(
        self,
        repo: str,
        files: dict[str, bytes | int],
        *,
        card: str | None = None,
        gguf: dict[str, Any] | None = None,
        **facts: Any,
    ) -> str:
        """Offer a model. A number instead of content is a file that only looks its size."""
        siblings: list[dict[str, Any]] = [{"rfilename": "README.md", "size": 10}]
        for path, content in files.items():
            raw = content if isinstance(content, bytes) else f"{repo}{path}{content}".encode()
            sha256 = hashlib.sha256(raw).hexdigest()
            size = len(content) if isinstance(content, bytes) else content
            if isinstance(content, bytes):
                self.files[sha256] = content
            siblings.append({"rfilename": path, "size": size, "lfs": {"sha256": sha256, "size": size}})
        revision = hashlib.sha1(json.dumps(siblings).encode()).hexdigest()
        template = "{{ tools }}{{ messages[-1].content }}{{ enable_thinking }}"
        self.models[repo] = {
            "id": repo,
            "sha": revision,
            "gated": False,
            "downloads": 10,
            "likes": 1,
            "lastModified": "2026-12-20T10:00:00.000Z",
            "pipeline_tag": "text-generation",
            "tags": ["gguf", "license:apache-2.0"],
            "gguf": {"total": 3e9, "architecture": "llama", "chat_template": template, "context_length": 32768}
            | (gguf or {}),
            "siblings": siblings,
            **facts,
        }
        if card is not None:
            self.cards[repo] = card
        return revision

    def fetched(self) -> list[str | None]:
        """Return the wanted part of every file request, `None` for a whole file."""
        return [headers.get("range") for path, headers in self.asked if path.startswith("/cdn/")]

    def start(self) -> Self:
        """Begin to answer."""
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()
        return self

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, _kind: type[BaseException] | None, _exc: BaseException | None, _tb: TracebackType | None) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _search(self, query: dict[str, list[str]]) -> tuple[list[dict[str, Any]], int]:
        words = query.get("search", [""])[0].lower().split()
        found = [m for m in self.models.values() if all(w in m["id"].lower() for w in words)]
        if sort := query.get("sort"):
            found.sort(key=lambda m: m[sort[0]], reverse=True)
        start, limit = int(query.get("cursor", ["0"])[0]), int(query["limit"][0])
        page = [{**m, "siblings": [{"rfilename": s["rfilename"]} for s in m["siblings"]]} for m in found]
        following = start + limit if start + limit < len(found) else 0
        return [{k: v for k, v in m.items() if k != "sha"} for m in page[start : start + limit]], following

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        hub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: object) -> None:
                pass

            def _send(self, status: int, body: object = b"", **headers: str) -> None:
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name.replace("_", "-"), value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                address = urlsplit(self.path)
                path = unquote(address.path)
                hub.asked.append((path, {k.lower(): v for k, v in self.headers.items()}))
                if hub.offline:
                    self.close_connection = True
                elif hub.refuse_with:
                    self._send(hub.refuse_with, {"error": "no"})
                elif path == "/api/models":
                    found, following = hub._search(parse_qs(address.query))
                    link = {"Link": f'<{hub.url}/api/models?limit=2&cursor={following}>; rel="next"'} if following else {}
                    self._send(200, found, **link)
                elif path.startswith("/api/models/"):
                    model = hub.models.get(path.removeprefix("/api/models/"))
                    self._send(200 if model else 401, model or {"error": "Invalid username or password."})
                elif path.startswith("/cdn/"):
                    self._file(path.removeprefix("/cdn/"))
                else:
                    self._repo_file(path.strip("/"))

            def _repo_file(self, path: str) -> None:
                repo = "/".join(path.split("/")[:2])
                model = hub.models.get(repo)
                kind, _, rest = path.removeprefix(f"{repo}/").partition("/")
                revision, _, name = rest.partition("/")
                entry = next((s for s in model["siblings"] if s["rfilename"] == name), None) if model else None
                if model and model["gated"]:
                    self._send(401, x_error_code="GatedRepo")
                elif kind == "raw" and repo in hub.cards:
                    self._send(200, hub.cards[repo].encode(), Content_Type="text/plain; charset=utf-8")
                elif kind == "resolve" and model and entry and revision == model["sha"]:
                    sha256 = entry["lfs"]["sha256"]
                    self._send(302, Location=f"{hub.url}/cdn/{sha256}", x_linked_etag=f'"{sha256}"')
                else:
                    self._send(404, x_error_code="EntryNotFound")

            def _file(self, sha256: str) -> None:
                content = hub.files[sha256]
                if sha256 in hub.damaged:
                    content = content[:-1] + b"?"
                wanted = self.headers.get("Range")
                start = int(wanted.removeprefix("bytes=").rstrip("-")) if wanted and hub.can_continue else 0
                self.send_response(206 if start else 200)
                if start:
                    self.send_header("Content-Range", f"bytes {start}-{len(content) - 1}/{len(content)}")
                self.send_header("Content-Length", str(len(content) - start))
                self.end_headers()
                end = start + hub.drops.pop(0) if hub.drops else len(content)
                try:
                    for at in range(start, min(end, len(content)), 16_384):
                        self.wfile.write(content[at : min(at + 16_384, end)])
                        if hub.bytes_per_second:
                            time.sleep(16_384 / hub.bytes_per_second)
                except OSError:
                    pass  # the app hung up
                self.close_connection = end < len(content)

        return Handler
