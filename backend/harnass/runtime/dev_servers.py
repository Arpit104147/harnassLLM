"""Managed background dev servers and strictly localhost-only live page inspection."""

from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import signal
import sys
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from pydantic import BaseModel

from harnass.config import HarnessConfig
from harnass.end_program import end_with_children
from harnass.models import SessionInfo, ToolCall, ToolExecutionResult
from harnass.permissions.broker import PermissionManager
from harnass.runtime.listeners import holders, listeners, started_by
from harnass.scrubber import SecretScrubber


_log = logging.getLogger(__name__)

MAX_SERVERS = 3
LOG_RING_LINES = 500
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_URL_RE = re.compile(r"https?://(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\]):(\d{2,5})(?:/[^\s\"'<>]*)?", re.IGNORECASE)
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class DevServerInfo(BaseModel):
    id: str
    session_id: str
    command: str
    cwd: str
    pid: int
    running: bool
    exit_code: int | None = None
    url: str = ""
    port: int | None = None
    port_taken: bool = False  # another program answers there, so no page of the chat may reach it
    started_at: float = 0.0
    log_lines: int = 0


class InspectResult(BaseModel):
    ok: bool
    url: str
    tier: str  # "playwright" | "http"
    status_code: int | None = None
    title: str = ""
    summary: str = ""
    console_errors: list[str] = []
    console_warnings: list[str] = []
    failed_assets: list[str] = []
    screenshot_id: str = ""
    error: str = ""


@dataclass(frozen=True)
class ServerEnded:
    """A server of a chat is gone: it ended by itself, or somebody stopped it. What `on_ended` hears."""

    session_id: str
    server_id: str
    port: int | None
    exit_code: int | None


@dataclass
class _ManagedServer:
    id: str
    session_id: str
    project: str
    command: str
    cwd: str
    process: asyncio.subprocess.Process
    started_at: float
    logs: deque[str] = field(default_factory=lambda: deque(maxlen=LOG_RING_LINES))
    url: str = ""
    port: int | None = None
    reader_tasks: list[asyncio.Task[None]] = field(default_factory=list)
    told: bool = False  # `on_ended` has heard of its end
    # Who answers on its port, see `DevServerManager._has_port`
    before: frozenset[int] = frozenset()  # the sockets that were there before it began
    looked_at: frozenset[int] | None = None  # the sockets on its port at the last look
    programs: frozenset[int] | None = None  # those that were the right ones when they were there last
    surely_own: bool = False
    accepted: bool = False

    @property
    def running(self) -> bool:
        return self.process.returncode is None

    def info(self, *, port_taken: bool = False) -> DevServerInfo:
        return DevServerInfo(
            id=self.id,
            session_id=self.session_id,
            command=self.command,
            cwd=self.cwd,
            pid=self.process.pid or 0,
            running=self.running,
            exit_code=self.process.returncode,
            url=self.url,
            port=self.port,
            port_taken=port_taken,
            started_at=self.started_at,
            log_lines=len(self.logs),
        )


def _clean_line(raw: bytes) -> str:
    txt = _ANSI_RE.sub("", raw.decode("utf-8", "replace")).rstrip("\r\n")
    return SecretScrubber.scrub(txt)


def _extract_local_url(line: str) -> tuple[str, int] | None:
    match = _URL_RE.search(line)
    if not match:
        return None
    port = int(match.group(1))
    if not (1 <= port <= 65535):
        return None
    return f"http://127.0.0.1:{port}", port


async def _kill_process_group(proc: asyncio.subprocess.Process, grace_s: float = 3.0) -> None:
    if proc.returncode is not None:
        return
    pid = proc.pid
    if not pid:
        return
    if sys.platform == "win32":
        # The tree has to go first: `npm run dev` is a shell, and without it nobody finds the server below any more
        await asyncio.to_thread(end_with_children, pid)
        with suppress(ProcessLookupError, OSError):
            proc.terminate()
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(proc.wait(), timeout=grace_s)
        return
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.terminate()
        except ProcessLookupError:
            return
    try:
        await asyncio.wait_for(proc.wait(), timeout=grace_s)
    except asyncio.TimeoutError:
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        await proc.wait()


def _project_of(session: SessionInfo) -> str:
    """The project a chat works on. A chat in a copy of its own, a worktree, works on the same one."""
    return os.path.normcase(Path(session.worktree_base_root or session.workspace_root).resolve())


class DevServerManager:
    """Starts, monitors, and reliably cleans up background dev server process groups.

    It also says which ports the pages of a chat may reach: `ports_for`.
    """

    def __init__(self, config: HarnessConfig, permissions: PermissionManager) -> None:
        self.config = config
        self.permissions = permissions
        self._servers: dict[str, _ManagedServer] = {}
        self._projects: dict[str, str] = {}  # of the chats, see `note_chat`
        # By project, only until the app closes: later, another program may have the port
        self._allowed: dict[str, set[int]] = {}
        #: Called once for each server that ended, in the loop of the app, right after its port was closed for pages
        self.on_ended: list[Callable[[ServerEnded], None]] = []

    # ------------------------------------------------------------------ what a page may reach

    def note_chat(self, session: SessionInfo) -> str:
        """Learn which project a chat belongs to, so that `ports_for` knows what the user allowed for it."""
        project = self._projects[session.id] = _project_of(session)
        return project

    def allow_port(self, session: SessionInfo, port: int) -> None:
        """The user lets the pages of this project reach a server that the app did not start, or that of another chat."""
        if not 1 <= port <= 65535:
            raise ValueError("A port is a number from 1 to 65535.")
        self._allowed.setdefault(self.note_chat(session), set()).add(port)

    def take_back_port(self, session: SessionInfo, port: int) -> None:
        self._allowed.get(self.note_chat(session), set()).discard(port)

    def allowed_ports(self, session: SessionInfo) -> list[int]:
        """What the user allowed by hand for the project of this chat."""
        return sorted(self._allowed.get(self.note_chat(session), ()))

    def ports_for(self, session_id: str) -> set[int]:
        """The ports a page of this chat may reach: those of its own running servers, and those the user allowed for its project.

        It is asked anew for every request of a page, so it is quick, and a port is closed once its server has ended or
        another program took it.
        """
        project = self._projects.get(session_id, "")
        by_hand = self._allowed.get(project, set())
        if not any(self._running()):
            return set(by_hand)
        now = listeners()
        own = {s.port for s in self._running(session_id) if s.port and self._has_port(s, now)}
        # What was allowed for one project does not open a server that the app runs for another one
        foreign = {s.port for s in self._running() if s.port in by_hand and s.project != project and self._has_port(s, now)}
        return own | (by_hand - foreign)

    def newest_port(self, session_id: str) -> int | None:
        """The port of the server that this session started last and that still runs."""
        now = listeners()
        own = [s for s in self._running(session_id) if s.port and self._has_port(s, now)]
        return max(own, key=lambda s: s.started_at).port if own else None

    def _running(self, session_id: str = "") -> Iterator[_ManagedServer]:
        return (s for s in self._servers.values() if s.running and session_id in ("", s.session_id))

    def _has_port(self, server: _ManagedServer, now: dict[int, frozenset[int]] | None) -> bool:
        """Whether the port that a running server named in its log is its own, and still is.

        The log alone proves nothing: it can name the address of another program. And `npm run dev` can go on while the
        server below it has crashed and somebody else took the port. `now` is what listens at the moment.
        """
        if now is not None:
            sockets = now.get(server.port or 0)
            if not sockets:
                return True  # nobody is there, so it leads nowhere. Whoever asks should hear that nothing answers
            if sockets != server.looked_at:
                self._look(server, sockets)
            if server.surely_own or not server.accepted:
                return server.accepted
        # Nobody can tell for sure. Where two chats name the same port, neither gets it
        return not any(s.port == server.port and s.session_id != server.session_id for s in self._running())

    @staticmethod
    def _look(server: _ManagedServer, sockets: frozenset[int]) -> None:
        """Find out who answers on a server's port. This takes a moment, so it is done once for each socket."""
        found = holders(sockets)
        programs = frozenset(pid for pids in found.values() for pid in pids)
        server.surely_own = all(any(started_by(pid, server.process.pid) for pid in pids) for pids in found.values())
        # Docker and Gradle let another program answer for them. It is the right one if it came after the command, and
        # has nothing to do with the app, which runs the servers of other chats and more
        came_after = not sockets & server.before and not any(started_by(pid, os.getpid()) for pid in programs)
        first = server.looked_at is None
        server.accepted = server.surely_own or (came_after and (first or programs == server.programs))
        if server.accepted:
            server.programs = programs
        server.looked_at = sockets

    def _ended(self, server: _ManagedServer) -> None:
        """Say once that a server is gone."""
        if server.told or server.running:
            return
        server.told = True
        news = ServerEnded(server.session_id, server.id, server.port, server.process.returncode)
        for listener in self.on_ended:
            try:
                listener(news)
            except Exception:  # whoever listens must not keep a server from being cleaned up
                _log.exception("The end of a server could not be told")

    # ------------------------------------------------------------------ the servers

    def _info(self, srv: _ManagedServer) -> DevServerInfo:
        return srv.info(port_taken=srv.running and srv.port is not None and not self._has_port(srv, listeners()))

    def list_servers(self, *, session_id: str | None = None) -> list[DevServerInfo]:
        return [self._info(srv) for srv in self._servers.values() if not session_id or srv.session_id == session_id]

    def get_logs(self, server_id: str, lines: int = 100) -> tuple[DevServerInfo, str]:
        srv = self._servers.get(server_id)
        if srv is None:
            raise KeyError(f"Unknown server: {server_id}")
        n = max(1, min(LOG_RING_LINES, int(lines)))
        return self._info(srv), "\n".join(list(srv.logs)[-n:])

    async def start(
        self,
        session: SessionInfo,
        command: str,
        *,
        cwd: str | None = None,
        wait_s: float = 5.0,
        typed_by_user: bool = False,
    ) -> tuple[DevServerInfo, str]:
        cmd = command.strip()
        if not cmd:
            raise ValueError("Server command cannot be empty.")
        # Reap exited slots before enforcing the limit
        running = [s for s in self._servers.values() if s.process.returncode is None]
        if len(running) >= MAX_SERVERS:
            raise RuntimeError(f"Maximum of {MAX_SERVERS} background dev servers are already running. Stop one first.")

        ws_root = Path(session.workspace_root).resolve()
        target_cwd = (ws_root / cwd).resolve() if cwd else ws_root
        if not target_cwd.is_relative_to(ws_root) or not target_cwd.is_dir():
            raise ValueError("Server working directory must be inside the workspace.")

        if not typed_by_user:
            decision = await self.permissions.authorize_command(
                session_id=session.id,
                command=cmd,
                cwd=target_cwd,
                workspace_root=ws_root,
                mode=session.terminal_mode,
            )
            if not decision.allowed:
                raise PermissionError(decision.reason)

        import subprocess

        project = self.note_chat(session)
        before = frozenset(number for sockets in (listeners() or {}).values() for number in sockets)
        spawn_kwargs: dict[str, object] = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            if sys.platform == "win32"
            else {"start_new_session": True}
        )
        proc = await asyncio.create_subprocess_shell(
            cmd,
            cwd=str(target_cwd),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **spawn_kwargs,  # type: ignore[arg-type]
        )
        server_id = f"srv_{uuid.uuid4().hex[:8]}"
        managed = _ManagedServer(
            id=server_id,
            session_id=session.id,
            project=project,
            command=cmd,
            cwd=str(target_cwd),
            process=proc,
            started_at=time.time(),
            before=before,
        )
        self._servers[server_id] = managed

        async def _pump(stream: asyncio.StreamReader | None) -> None:
            if stream is None:
                return
            while True:
                line = await stream.readline()
                if not line:
                    break
                cleaned = _clean_line(line)
                if cleaned:
                    managed.logs.append(cleaned)
                    if not managed.url and (found := _extract_local_url(cleaned)):
                        managed.url, managed.port = found
                        self._has_port(managed, listeners())  # the first look, before anybody else can be there

        async def _wait_for_the_end() -> None:
            await proc.wait()
            self._ended(managed)

        managed.reader_tasks = [
            asyncio.create_task(_pump(proc.stdout)),
            asyncio.create_task(_pump(proc.stderr)),
            asyncio.create_task(_wait_for_the_end()),
        ]
        # Wait briefly for a port announcement or immediate failure
        deadline = time.monotonic() + max(0.2, min(15.0, wait_s))
        while time.monotonic() < deadline:
            if managed.url or proc.returncode is not None:
                break
            await asyncio.sleep(0.15)
        return self._info(managed), "\n".join(list(managed.logs)[-80:])

    async def stop(self, server_id: str) -> DevServerInfo:
        srv = self._servers.get(server_id)
        if srv is None:
            raise KeyError(f"Unknown server: {server_id}")
        await _kill_process_group(srv.process)
        self._ended(srv)
        for task in srv.reader_tasks:
            task.cancel()
        await asyncio.gather(*srv.reader_tasks, return_exceptions=True)
        return srv.info()

    async def restart(self, session: SessionInfo, server_id: str) -> tuple[DevServerInfo, str]:
        srv = self._servers.get(server_id)
        if srv is None:
            raise KeyError(f"Unknown server: {server_id}")
        cmd, cwd = srv.command, srv.cwd
        await self.stop(server_id)
        self._servers.pop(server_id, None)
        rel = Path(cwd).relative_to(Path(session.workspace_root).resolve()).as_posix()
        return await self.start(session, cmd, cwd=None if rel == "." else rel, typed_by_user=True)

    async def stop_for_session(self, session_id: str) -> None:
        for sid, srv in list(self._servers.items()):
            if srv.session_id == session_id:
                await self.stop(sid)
                self._servers.pop(sid, None)
        self._projects.pop(session_id, None)

    async def close_all(self) -> None:
        for sid in list(self._servers):
            try:
                await self.stop(sid)
            except Exception:
                pass
            self._servers.pop(sid, None)

    def validate_local_url(self, raw_url: str, ports: set[int]) -> tuple[str, int]:
        """Strictly allow only loopback URLs of these ports, see `ports_for`."""
        parsed = urlparse((raw_url or "").strip())
        if parsed.scheme not in ("http", "https"):
            raise ValueError("inspect_page only accepts http://127.0.0.1:<port> or http://localhost:<port> URLs.")
        host = (parsed.hostname or "").lower()
        if host not in _LOCAL_HOSTS:
            raise ValueError("inspect_page is restricted to localhost only; use `web` for public websites.")
        if parsed.port is None:
            raise ValueError("inspect_page requires an explicit localhost port.")
        if parsed.port not in ports:
            raise ValueError(f"Port {parsed.port} is not a dev server of this session. Start it with server_start first.")
        return raw_url.strip(), parsed.port

    async def inspect_page(
        self,
        session: SessionInfo,
        raw_url: str,
        *,
        screenshot: bool = False,
        save_dir: Path | None = None,
    ) -> InspectResult:
        """Inspect a page of a dev server of this chat via Playwright (if installed) or httpx fallback."""
        self.note_chat(session)
        try:
            url, _ = self.validate_local_url(raw_url, self.ports_for(session.id))
        except ValueError as exc:
            return InspectResult(ok=False, url=raw_url, tier="http", error=str(exc))

        # Tier 1: headless Chromium / Playwright when available locally
        try:
            from playwright.async_api import async_playwright  # type: ignore[import-not-found]
        except Exception:
            async_playwright = None

        if async_playwright is not None:
            try:
                console_errors: list[str] = []
                console_warnings: list[str] = []
                failed_assets: list[str] = []
                async with async_playwright() as p:
                    browser = await p.chromium.launch(headless=True)
                    try:
                        page = await browser.new_page(viewport={"width": 1280, "height": 720})
                        page.on(
                            "console",
                            lambda msg: (
                                console_errors.append(msg.text[:300])
                                if msg.type == "error"
                                else console_warnings.append(msg.text[:300])
                                if msg.type == "warning"
                                else None
                            ),
                        )
                        page.on("pageerror", lambda err: console_errors.append(str(err)[:300]))
                        page.on(
                            "response",
                            lambda resp: failed_assets.append(f"{resp.status} {resp.url}")
                            if resp.status >= 400
                            else None,
                        )
                        resp = await page.goto(url, wait_until="networkidle", timeout=10_000)
                        status_code = resp.status if resp else None
                        title = await page.title()
                        body_text = (await page.inner_text("body"))[:2000]
                        screenshot_id = ""
                        if screenshot and save_dir is not None:
                            save_dir.mkdir(parents=True, exist_ok=True)
                            att_id = uuid.uuid4().hex[:12]
                            shot_path = save_dir / att_id
                            await page.screenshot(path=str(shot_path), full_page=False)
                            screenshot_id = att_id
                        return InspectResult(
                            ok=True,
                            url=url,
                            tier="playwright",
                            status_code=status_code,
                            title=title,
                            summary=" ".join(body_text.split())[:1000],
                            console_errors=console_errors[:20],
                            console_warnings=console_warnings[:20],
                            failed_assets=failed_assets[:20],
                            screenshot_id=screenshot_id,
                        )
                    finally:
                        await browser.close()
            except Exception:
                pass  # fall back cleanly to httpx

        # Tier 2: zero-dependency httpx HTML summary + broken local asset check
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
                resp = await client.get(url)
                text = resp.text[:60_000]
                m_title = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
                title = html.unescape(" ".join(m_title.group(1).split())) if m_title else ""
                headings = [
                    html.unescape(" ".join(re.sub(r"<[^>]+>", "", h).split()))
                    for h in re.findall(r"<h[1-3][^>]*>(.*?)</h[1-3]>", text, re.IGNORECASE | re.DOTALL)
                ][:10]
                body_plain = html.unescape(" ".join(re.sub(r"(?s)<(script|style).*?</\1>|<[^>]+>", " ", text).split()))
                failed_assets: list[str] = []
                for ref in re.findall(r"""(?:src|href)=["'](/[^"']+)["']""", text)[:12]:
                    asset_url = urljoin(url, ref)
                    try:
                        self.validate_local_url(asset_url, self.ports_for(session.id))
                    except ValueError:  # elsewhere, or another port of this computer
                        continue
                    try:
                        ar = await client.head(asset_url)
                        if ar.status_code >= 400:
                            failed_assets.append(f"{ar.status_code} {ref}")
                    except httpx.HTTPError:
                        continue
                summary = (
                    ("Headings: " + " | ".join(headings) + "\n") if headings else ""
                ) + body_plain[:900]
                return InspectResult(
                    ok=resp.status_code < 400,
                    url=url,
                    tier="http",
                    status_code=resp.status_code,
                    title=title,
                    summary=summary.strip(),
                    failed_assets=failed_assets,
                )
        except httpx.HTTPError as exc:
            return InspectResult(ok=False, url=url, tier="http", error=f"Could not reach {url}: {exc}")

    # ---------------------------------------------------------------- tool wrappers

    async def tool_start(self, session: SessionInfo, tc: ToolCall) -> ToolExecutionResult:
        cmd = str(tc.argument("command") or "")
        cwd = tc.argument("cwd")
        try:
            info, logs = await self.start(session, cmd, cwd=str(cwd) if cwd else None)
            lines = [f"Server `{info.id}` {'running' if info.running else 'exited'} (pid {info.pid})."]
            if info.url:
                lines.append(f"URL: {info.url}")
            if info.port_taken:
                lines.append(f"Another program answers at port {info.port}, so its pages cannot be opened. Use another port.")
            if logs:
                lines.append("Startup logs:\n" + logs)
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=info.running or bool(info.url),
                output="\n".join(lines),
                is_mutating=True,
            )
        except Exception as exc:
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name=tc.name, ok=False, output="", error=str(exc), is_mutating=True
            )

    async def tool_logs(self, tc: ToolCall) -> ToolExecutionResult:
        sid = str(tc.argument("server_id") or "")
        lines = int(tc.argument("lines") or 80)
        try:
            info, log_text = self.get_logs(sid, lines=lines)
            state = "running" if info.running else f"exited ({info.exit_code})"
            out = f"Server `{info.id}` ({state})" + (f" · {info.url}" if info.url else "") + "\n" + (log_text or "(no logs yet)")
            return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=True, output=out)
        except KeyError as exc:
            return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=False, output="", error=str(exc))

    async def tool_stop(self, tc: ToolCall) -> ToolExecutionResult:
        sid = str(tc.argument("server_id") or "")
        try:
            info = await self.stop(sid)
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=True,
                output=f"Stopped server `{info.id}`.",
                is_mutating=True,
            )
        except KeyError as exc:
            return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=False, output="", error=str(exc), is_mutating=True)

    async def tool_inspect(self, session: SessionInfo, tc: ToolCall, save_dir: Path | None = None) -> ToolExecutionResult:
        url = str(tc.argument("url") or "")
        shot = bool(tc.argument("screenshot"))
        res = await self.inspect_page(session, url, screenshot=shot, save_dir=save_dir)
        if res.error:
            return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=False, output="", error=res.error)
        parts = [f"Inspected {res.url} ({res.tier}, HTTP {res.status_code})"]
        if res.title:
            parts.append(f"Title: {res.title}")
        if res.summary:
            parts.append(res.summary)
        if res.console_errors:
            parts.append("Console errors:\n- " + "\n- ".join(res.console_errors))
        if res.console_warnings:
            parts.append("Console warnings:\n- " + "\n- ".join(res.console_warnings))
        if res.failed_assets:
            parts.append("Failed assets:\n- " + "\n- ".join(res.failed_assets))
        if res.screenshot_id:
            parts.append(f"![page](attachment:{res.screenshot_id})")
        return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=res.ok, output="\n\n".join(parts))
