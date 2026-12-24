"""A small stand-in for GitHub: releases of llama.cpp that run the stand-in engine, and of the app itself."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import tarfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from tests.fakes import llama_server


def program(version: str) -> str:
    """A `llama-server` that behaves like the stand-in and gives itself this version."""
    return (
        f"#!/bin/sh\n[ \"$1\" = --version ] && echo 'version: {version} (fake)' && exit 0\n"
        f"exec '{sys.executable}' '{llama_server.__file__}' \"$@\"\n"
    )


def archive(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def build_files(build: str, machine: str = "x64", cuda: str = "13.5") -> dict[str, bytes]:
    """The files of one build, with some that the app has to leave out."""
    stem = f"llama-{build}-bin-ubuntu"
    files = {}
    for part in ("", "vulkan-", f"cuda-{cuda}-", "rocm-10.0-", "sycl-fp16-", "openvino-2026.4-"):
        name = f"{stem}-{part}{machine}.tar.gz"
        files[name] = archive({f"llama-{build}/llama-server": program(build), f"llama-{build}/libggml-cpu.so": ""})
    files[f"cudart-{stem}-cuda-{cuda}-{machine}.tar.gz"] = archive({"cuda/libcudart.so.13": "cuda"})
    for odd in ("ubuntu-26.04-s390x", "ubuntu-zdnn-s390x"):
        files[f"llama-{build}-bin-{odd}.tar.gz"] = b"other"
    return files


class FakeGitHub:
    """Releases to change at will: `publish` builds, then set `stable` and look what was asked."""

    def __init__(self) -> None:
        self.builds: dict[str, dict[str, bytes]] = {}
        self.stable = ("v1.0.0", "")
        self.asked: list[str] = []
        self.down = False
        self.damaged: set[str] = set()  # files that arrive with wrong content
        self.cut: set[str] = set()  # files whose download breaks off
        self.delay = 0.0  # seconds between the pieces of a file
        self.app: dict[str, object] | None = None  # the newest release of the app itself
        self.app_files: dict[str, bytes] = {}
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()  # ends sooner
        self.address = f"http://127.0.0.1:{self._server.server_port}"
        self.url = f"{self.address}/releases"

    def publish(self, build: str, *, stable: str = "", **options: str) -> None:
        self.builds[build] = build_files(build, **options)
        if stable:
            self.stable = (stable, build)

    def publish_app(self, version: str, files: dict[str, bytes]) -> None:
        """Make this the newest version of the app."""
        page = f"https://github.com/Arpit104147/harnassLLM/releases/tag/v{version}"
        self.app_files = files
        self.app = {"tag_name": f"v{version}", "html_url": page, "assets": self._assets(files)}

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _assets(self, files: dict[str, bytes]) -> list[dict[str, object]]:
        return [
            {
                "name": name,
                "size": len(data),
                "digest": f"sha256:{hashlib.sha256(data).hexdigest()}",
                "browser_download_url": f"{self.address}/files/{name}",
            }
            for name, data in files.items()
        ]

    def _release(self, build: str) -> dict[str, object]:
        assets = self._assets(self.builds[build])
        return {"tag_name": build, "published_at": "2026-12-20T10:00:00Z", "assets": assets}

    def _answer(self, path: str) -> bytes | None:
        name = path.rpartition("/")[2]
        if path == "/app/latest":
            return None if self.app is None else json.dumps(self.app).encode()
        if path == "/releases":
            return json.dumps([self._release(b) for b in self.builds]).encode()
        if path == "/releases/latest":
            pointer = {"name": "nightly-tag.txt", "browser_download_url": f"{self.address}/tag.txt"}
            version, _ = self.stable
            return json.dumps({"tag_name": version, "published_at": "2026-12-19T10:00:00Z", "assets": [pointer]}).encode()
        if path == "/tag.txt":
            return f"{self.stable[1]}\n".encode()
        if path.startswith("/releases/tags/") and name in self.builds:
            return json.dumps(self._release(name)).encode()
        if path.startswith("/files/"):
            data = next((files[name] for files in (*self.builds.values(), self.app_files) if name in files), None)
            return data[::-1] if data and name in self.damaged else data
        return None

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        github = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                path = urlparse(self.path).path
                github.asked.append(path)
                data = None if github.down else github._answer(path)
                if data is None:
                    self.send_error(503 if github.down else 404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if Path(path).name in github.cut:
                    self.wfile.write(data[: len(data) // 2])
                    self.close_connection = True
                    return
                step = max(1, len(data) // 8)
                for at in range(0, len(data), step):
                    self.wfile.write(data[at : at + step])
                    time.sleep(github.delay if path.startswith("/files/") else 0)

        return Handler
