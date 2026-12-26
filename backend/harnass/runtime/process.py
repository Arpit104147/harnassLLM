"""Run one llama.cpp server: start it, watch it load, and make sure it always ends."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

import httpx

from harnass.runtime.engines import Engine, EngineError


_STOP_GRACE_S = 10.0
# An engine that keeps read chats on the disk writes them first, which can be gigabytes
_STOP_WRITE_S = 60.0
_POLL_S = 0.15
_KEPT_LINES = 400
_FAILURE_RE = re.compile(r"\b(?:error|failed|fail|unable|cannot|invalid|exception)\b", re.IGNORECASE)
# How the engine words its problems, and what they mean for the user
_REASONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"unknown (?:model )?architecture:? '?([\w.-]+)", re.IGNORECASE),
        "This engine does not know the model type \"{0}\" yet. A newer engine may.",
    ),
    (
        re.compile(r"error while handling argument \"?([\w-]+)\"?:\s*(.+)", re.IGNORECASE),
        "The engine does not accept the value of {0}: {1}",
    ),
    (re.compile(r"(?:invalid|unknown) argument:?\s*([\w-]+)", re.IGNORECASE), "The engine does not know {0}."),
    (
        re.compile(
            r"out ?of ?(?:device ?)?memory|failed to allocate|unable to allocate|cannot allocate|ErrorOutOf\w*Memory",
            re.IGNORECASE,
        ),
        "There is not enough memory. Choose a smaller context, fewer GPU layers or a smaller model.",
    ),
    (
        re.compile(r"tensor '?([\w.]+)'? data is not within the file bounds", re.IGNORECASE),
        "The model file is incomplete. Download it again.",
    ),
    (re.compile(r"ErrorDeviceLost", re.IGNORECASE), "The graphics chip stopped answering. Try fewer GPU layers."),
)


def explain_failure(lines: list[str], exit_code: int | None) -> str:
    """Turn the engine's last output into one sentence for the user."""
    text = "\n".join(lines)
    for pattern, sentence in _REASONS:
        if match := pattern.search(text):
            return sentence.format(*(g.strip().rstrip(".") for g in match.groups()))
    if exit_code is not None and exit_code < 0 and sys.platform != "win32":
        name = signal.Signals(-exit_code).name if -exit_code in iter(signal.Signals) else str(-exit_code)
        if name == "SIGKILL":
            return "The system ended the engine, most likely because memory ran out."
        return f"The engine crashed ({name})."
    hint = next((line for line in reversed(lines) if _FAILURE_RE.search(line)), "")
    return f"The engine stopped: {hint[-300:]}" if hint else "The engine stopped without saying why."


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class EngineProcess:
    """One running llama-server, reachable only with its own random key."""

    def __init__(self, engine: Engine, arguments: list[str], log_path: Path) -> None:
        self.engine = engine
        self.arguments = arguments
        self.key = secrets.token_urlsafe(24)
        self.url = ""
        self.lines: deque[str] = deque(maxlen=_KEPT_LINES)
        self._log_path = log_path
        self._process: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task[None] | None = None

    @property
    def pid(self) -> int | None:
        """Process ID while the engine runs."""
        return self._process.pid if self._process and self.running else None

    @property
    def running(self) -> bool:
        """Whether the engine is still there."""
        return self._process is not None and self._process.returncode is None

    @property
    def headers(self) -> dict[str, str]:
        """Headers that the engine asks for."""
        return {"Authorization": f"Bearer {self.key}"}

    async def start(self, *extra: str) -> None:
        """Start the program. It is not ready to answer yet."""
        port = _free_port()
        self.url = f"http://127.0.0.1:{port}"
        # The system itself ends the engine if this app dies, even when it is killed
        guard = shutil.which("setpriv")
        prefix = [guard, "--pdeathsig", "TERM", "--"] if guard else []
        environment = {**self.engine.environment(), "LLAMA_API_KEY": self.key}
        no_page = next((f for f in ("--no-ui", "--no-webui") if self.engine.knows(f)), None)
        command = [
            *prefix, self.engine.path, *self.arguments, "--host", "127.0.0.1", "--port", str(port),
            *([no_page] if no_page else []), *extra,
        ]  # fmt: skip
        spawn_kwargs: dict[str, object] = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            if sys.platform == "win32"
            else {"start_new_session": True}
        )
        try:
            self._process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=environment,
                limit=1024 * 1024,
                **spawn_kwargs,  # type: ignore[arg-type]
            )
        except OSError as exc:
            raise EngineError(f"The engine could not be started: {exc.strerror}.") from exc
        self._reader = asyncio.create_task(self._read_output())

    async def _read_output(self) -> None:
        """Keep the last lines and write everything to the log file."""
        assert self._process is not None and self._process.stdout is not None
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        with self._log_path.open("w", encoding="utf-8") as log:
            while True:
                try:
                    raw = await self._process.stdout.readline()
                except ValueError:
                    continue  # a line that is far too long
                if not raw:
                    return
                line = raw.decode("utf-8", "replace").rstrip()
                self.lines.append(line)
                log.write(line + "\n")
                log.flush()

    async def wait_until_ready(
        self, client: httpx.AsyncClient, on_progress: Callable[[float], None]
    ) -> None:
        """Wait until the model is loaded, reporting progress from 0 to 1."""
        watcher = asyncio.create_task(self._watch_progress(client, on_progress))
        try:
            while True:
                if not self.running:
                    raise EngineError(await self._reason())
                with contextlib.suppress(httpx.HTTPError):
                    response = await client.get(f"{self.url}/health", headers=self.headers, timeout=5)
                    if response.status_code == 200:
                        return
                await asyncio.sleep(_POLL_S)
        finally:
            watcher.cancel()
            await asyncio.wait({watcher})

    async def _watch_progress(
        self, client: httpx.AsyncClient, on_progress: Callable[[float], None]
    ) -> None:
        """Follow the engine's own loading progress. Older versions have none."""
        while self.running:
            try:
                async with client.stream(
                    "GET", f"{self.url}/models/sse", headers=self.headers, timeout=None
                ) as response:
                    if response.status_code == 404:
                        return
                    async for line in response.aiter_lines():
                        if line.startswith("data:") and '"progress"' in line:
                            with contextlib.suppress(ValueError, KeyError, TypeError):
                                on_progress(float(json.loads(line[5:])["data"]["progress"]["value"]))
            except httpx.HTTPError:
                pass  # not listening yet
            await asyncio.sleep(_POLL_S)

    async def _reason(self) -> str:
        """Say why the engine ended, once all of its output has arrived."""
        if self._reader is not None:
            await asyncio.wait({self._reader}, timeout=2)
        return explain_failure(list(self.lines), self._process.returncode if self._process else None)

    async def ended(self, within_s: float) -> bool:
        """Return whether the engine is gone, waiting a moment because crashes are noticed late."""
        if self._process is not None and self.running:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(within_s):
                    await self._process.wait()
        return not self.running

    async def failure(self) -> str:
        """Describe why an engine that was running is gone."""
        return await self._reason()

    async def wait_for_line(self, pattern: re.Pattern[str], timeout_s: float) -> re.Match[str] | None:
        """Wait for a line in the engine's output."""
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            for line in list(self.lines):
                if match := pattern.search(line):
                    return match
            if not self.running:
                return None
            await asyncio.sleep(0.05)
        return None

    async def stop(self, *, at_most_s: float | None = None) -> None:
        """End the engine. It saves its App Engram table and read chats first, so it gets some time."""
        if self._process is not None and self.running:
            with contextlib.suppress(ProcessLookupError, OSError):
                if sys.platform == "win32":
                    self._process.terminate()
                else:
                    self._process.send_signal(signal.SIGTERM)
            with contextlib.suppress(TimeoutError):
                grace = _STOP_WRITE_S if "--cache-disk" in self.arguments else _STOP_GRACE_S
                async with asyncio.timeout(grace if at_most_s is None else min(grace, at_most_s)):
                    await self._process.wait()
        await self.kill()

    async def kill(self) -> None:
        """End the engine at once, without letting it save anything."""
        if self._process is not None and self.running:
            with contextlib.suppress(ProcessLookupError):
                self._process.kill()
            await self._process.wait()
        if self._reader is not None:
            await asyncio.wait({self._reader}, timeout=2)
            self._reader.cancel()
