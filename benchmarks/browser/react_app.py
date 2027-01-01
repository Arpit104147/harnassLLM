"""Starts the page `app`: a small React app on the dev server that the app's own interface is built with (vite).

Both come from `frontend/node_modules`, which `npm ci` fills. Nothing is installed here. Where the folder is missing, or the
server does not start, the same small app without React is given out by the trial's own server, and the result says so.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

REPO = Path(__file__).parent.parent.parent
_PACKAGES = REPO / "frontend" / "node_modules"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _version(package: str) -> str:
    return str(json.loads((_PACKAGES / package / "package.json").read_text("utf-8"))["version"])


def _prepare(folder: Path, port: int) -> None:
    """A copy of the page beside a link to the packages, so that nothing is written into the repository."""
    shutil.copytree(Path(__file__).parent / "pages" / "app", folder, dirs_exist_ok=True)
    link = folder / "node_modules"
    if sys.platform == "win32":  # a link of this kind needs no administrator
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(_PACKAGES)], check=True, capture_output=True)
    else:
        link.symlink_to(_PACKAGES, target_is_directory=True)
    settings = {
        "server": {"host": "127.0.0.1", "port": port, "strictPort": True, "fs": {"strict": False}},
        "optimizeDeps": {"include": ["react", "react-dom/client"]},
        "cacheDir": (folder / "kept").as_posix(),
    }
    (folder / "vite.config.mjs").write_text(f"export default {json.dumps(settings)};\n", "utf-8")


@asynccontextmanager
async def react_app(spare: str) -> AsyncIterator[tuple[str, str]]:
    """Yields the address of the page and what it is made of. `spare` is the address of the one without React."""
    node = shutil.which("node")
    program = _PACKAGES / "vite" / "bin" / "vite.js"
    if node is None or not program.is_file() or not (_PACKAGES / "react").is_dir():
        yield spare, "the same page by hand without React, because frontend/node_modules is not there"
        return
    with tempfile.TemporaryDirectory(prefix="et-", ignore_cleanup_errors=True) as place:
        folder, port = Path(place).resolve() / "app", _free_port()
        log = Path(place) / "log"
        process: asyncio.subprocess.Process | None = None
        try:
            await asyncio.to_thread(_prepare, folder, port)
            with log.open("wb") as said:
                process = await asyncio.create_subprocess_exec(
                    node, str(program), cwd=folder, stdin=asyncio.subprocess.DEVNULL, stdout=said, stderr=said,
                    env={**os.environ, "NO_COLOR": "1", "CI": "1"},
                )  # fmt: skip
            why = await _until_it_answers(process, port)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            why = str(exc)
        try:
            if why:
                last = log.read_text("utf-8", "replace")[-500:] if log.exists() else ""
                yield spare, f"the same page by hand without React, because vite did not start: {why}. It wrote: {last}"
            else:
                yield f"http://127.0.0.1:{port}/", f"React {_version('react')} on vite {_version('vite')}"
        finally:
            if process is not None and process.returncode is None:
                process.kill()
                with suppress(TimeoutError):
                    await asyncio.wait_for(process.wait(), 5.0)
            link = folder / "node_modules"  # only the link goes, never what it leads to
            with suppress(OSError):
                link.rmdir() if sys.platform == "win32" else link.unlink()


async def _until_it_answers(process: asyncio.subprocess.Process, port: int) -> str:
    """Wait for the page and its packed packages. Returns why there is none."""
    end = time.monotonic() + 60
    while time.monotonic() < end:
        if process.returncode is not None:
            return f"it ended with code {process.returncode}"
        with suppress(OSError):
            text = await asyncio.to_thread(_get, f"http://127.0.0.1:{port}/main.js")
            if "react" in text:
                return ""
        await asyncio.sleep(0.3)
    return "no answer in 60 s"


def _get(url: str) -> str:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # a proxy of this computer has no business here
    with opener.open(url, timeout=20) as answer:
        return answer.read().decode("utf-8", "replace")
