"""Isolated Linux PTY terminal runner with 3-mode policy & scratch offloading."""

from __future__ import annotations

import asyncio
import errno
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path

if sys.platform != "win32":
    import pty
else:
    pty = None  # type: ignore[assignment]

from harnass.config import HarnessConfig, TerminalMode
from harnass.models import SessionInfo, ToolCall, ToolExecutionResult
from harnass.permissions.broker import PermissionManager
from harnass.permissions.policy import is_elevated_package_command, uses_only_system_programs
from harnass.permissions.shell_parse import parse_shell
from harnass.scrubber import SecretScrubber
from harnass.storage.layout import WorkspaceLayout


_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-?]*[ -/]*[@-~]"  # CSI sequences
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC sequences
    r"|[@-Z\\-_]"  # 2-byte ESC sequences
    r")"
)
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_SENSITIVE_ENV_KEY_RE = re.compile(
    r"(?i)(?:"
    r"API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_KEY|CREDENTIAL|AUTH"
    r"|^AWS_|^GCP_|^AZURE_|^OPENAI_|^ANTHROPIC_|^HF_|^GH_|^GITHUB_|^GITLAB_|^DOCKER_"
    r")"
)
_BASIC_ENV_KEYS = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "VIRTUAL_ENV",
        "PYTHONPATH",
        "TMPDIR",
        "TEMP",
        "TMP",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
    }
)

# Nobody can press a key here. Without this, `git log` would wait for one after the first screen
_NEVER_WAIT = {
    "PAGER": "cat",
    "MANPAGER": "cat",
    "GIT_PAGER": "cat",
    "GIT_EDITOR": "true",  # keeps the message git suggests
    "GIT_TERMINAL_PROMPT": "0",
}

_USUAL_TIMEOUT_S = 120
# A loop that prints forever would otherwise fill the computer's memory
_MAX_OUTPUT_BYTES = 10_000_000
# How much of it is shown while the command is still running
_MAX_LIVE_BYTES = 200_000
_CMD_LOG_RE = re.compile(r"^cmd_(\d+)\.log$")


def clean_terminal_output(raw_text: str) -> str:
    """Normalize PTY line endings, strip ANSI escapes/control chars, and scrub secrets."""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    no_ansi = _ANSI_ESCAPE_RE.sub("", normalized)
    cleaned = _CTRL_CHARS_RE.sub("", no_ansi)
    return SecretScrubber.scrub(cleaned)


def find_python_environment(*folders: Path) -> Path | None:
    """Return the first `.venv` or `venv` in these folders."""
    for folder in folders:
        for environment in (folder / ".venv", folder / "venv"):
            if os.access(environment / "bin" / "python", os.X_OK):
                return environment
            if (environment / "Scripts" / "python.exe").is_file():
                return environment
    return None


def build_command_env(
    cwd: Path, mode: TerminalMode, python_environment: Path | None = None
) -> dict[str, str]:
    """Construct scrubbed or full process environment according to TerminalMode.

    With `python_environment`, `python` and `pytest` are the ones installed there, as after
    `source .venv/bin/activate`.
    """
    if mode == TerminalMode.BYPASS:
        env = dict(os.environ)
    elif mode == TerminalMode.BASIC:
        env = {k: v for k, v in os.environ.items() if k in _BASIC_ENV_KEYS}
    else:
        env = {k: v for k, v in os.environ.items() if not _SENSITIVE_ENV_KEY_RE.search(k)}

    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    if python_environment is not None:
        env["VIRTUAL_ENV"] = str(python_environment)
        bin_dir = python_environment / ("Scripts" if sys.platform == "win32" else "bin")
        env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
        env.pop("PYTHONHOME", None)
    env["PWD"] = str(cwd)
    env |= _NEVER_WAIT
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if mode != TerminalMode.BYPASS:
        env["TERM"] = "xterm-256color"
        env["NO_COLOR"] = "1"
        env["CI"] = "1"
    return env


def _spawn_argv(command: str, mode: TerminalMode) -> tuple[list[str], str | None]:
    """Return executable argv for `mode`, enforcing zero-shell execution in BASIC mode."""
    if mode == TerminalMode.BASIC:
        try:
            parsed = parse_shell(command)
        except ValueError as exc:
            return [], f"Malformed command syntax: {exc}"
        if len(parsed) != 1 or parsed[0].nested or parsed[0].redirects or parsed[0].joined_by:
            return [], "Basic mode allows only a single plain command."
        argv = parsed[0].argv
        if not argv:
            return [], "Empty command."
        return argv, None

    if sys.platform == "win32":
        pwsh = shutil.which("pwsh") or shutil.which("powershell")
        if pwsh:
            return [pwsh, "-NoProfile", "-NonInteractive", "-Command", command], None
        return [os.environ.get("COMSPEC", "cmd.exe"), "/C", command], None
    shell_bin = "/bin/bash" if Path("/bin/bash").exists() else "/bin/sh"
    return [shell_bin, "-c", command], None


async def _terminate_process_group(pid: int) -> None:
    """Terminate an entire child session/process group safely (SIGTERM then SIGKILL, or taskkill)."""
    if sys.platform == "win32":
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        return
    pgid: int | None = None
    with suppress(ProcessLookupError, PermissionError):
        pgid = os.getpgid(pid)
        os.killpg(pgid, signal.SIGTERM)
    await asyncio.sleep(0.25)
    if pgid is not None:
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)


def _drain_fd_nonblocking(fd: int, chunks: list[bytes]) -> bool:
    """Read what is available from the non-blocking PTY, at most 64 pieces so that others get a turn.

    Returns True if EOF/EIO was reached.
    """
    for _ in range(64):
        try:
            data = os.read(fd, 8192)
        except BlockingIOError:
            return False
        except OSError as exc:
            if exc.errno == errno.EIO:
                return True
            return True
        if not data:
            return True
        chunks.append(data)
    return False


class PtyTerminalRunner:
    """Executes workspace commands inside an isolated Linux PTY with bounded output."""

    def __init__(
        self,
        *,
        config: HarnessConfig,
        layout: WorkspaceLayout,
        permissions: PermissionManager,
    ) -> None:
        self.config = config
        self.layout = layout
        self.permissions = permissions
        self._scratch_seq = self._scan_existing_scratch_seq()

    def _scan_existing_scratch_seq(self) -> int:
        if not self.layout.scratch_dir.exists():
            return 0
        highest = 0
        for entry in self.layout.scratch_dir.iterdir():
            m = _CMD_LOG_RE.match(entry.name)
            if m:
                highest = max(highest, int(m.group(1)))
        return highest

    def _allocate_scratch_path(self) -> Path:
        self.layout.scratch_dir.mkdir(parents=True, exist_ok=True)
        while True:
            self._scratch_seq += 1
            cand = self.layout.scratch_dir / f"cmd_{self._scratch_seq:03d}.log"
            if not cand.exists():
                return cand

    def _format_or_offload(self, cleaned_text: str) -> tuple[str, str | None]:
        """Keep compact output inline; offload >scratch_line_cap or >scratch_char_cap to disk."""
        lines = cleaned_text.splitlines()
        if (
            len(lines) <= self.config.scratch_line_cap
            and len(cleaned_text) <= self.config.scratch_char_cap
        ):
            return cleaned_text, None

        log_path = self._allocate_scratch_path()
        log_path.write_text(cleaned_text, encoding="utf-8")

        if len(lines) > 20:
            head = lines[:10]
            tail = lines[-10:]
            omitted = len(lines) - 20
            preview = "\n".join(
                [
                    *head,
                    f"... ({omitted} lines omitted; full log: .harness/scratch/{log_path.name}) ...",
                    *tail,
                ]
            )
        else:
            preview = cleaned_text

        if len(preview) > self.config.scratch_char_cap:
            half = max(200, (self.config.scratch_char_cap - 140) // 2)
            preview = (
                f"{preview[:half]}\n"
                f"... (truncated; full log: .harness/scratch/{log_path.name}) ...\n"
                f"{preview[-half:]}"
            )
        return preview, str(log_path)

    async def exec_cmd(
        self,
        session: SessionInfo,
        tc: ToolCall,
        *,
        cancel_event: asyncio.Event | None = None,
        on_output: Callable[[str], Awaitable[None]] | None = None,
        typed_by_user: bool = False,
    ) -> ToolExecutionResult:
        """Authorize and execute `exec_cmd` inside a dedicated PTY process group."""
        command = str(tc.arguments.get("command", "")).strip()
        if not command:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error="Missing required `command` argument.",
                is_mutating=True,
            )

        raw_timeout = tc.argument("timeout", "timeout_s") or _USUAL_TIMEOUT_S
        try:
            timeout_s = max(1, min(600, int(raw_timeout)))
        except (TypeError, ValueError):
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"Invalid `timeout_s`: {raw_timeout!r}",
                is_mutating=True,
            )

        ws_root = Path(session.workspace_root).resolve()
        default_cwd = Path.home().resolve() if session.chat_only else ws_root
        raw_cwd = tc.arguments.get("cwd")
        if raw_cwd is not None and str(raw_cwd).strip():
            cand = Path(str(raw_cwd)).expanduser()
            cwd = cand.resolve() if cand.is_absolute() else (default_cwd / cand).resolve()
        else:
            cwd = default_cwd

        perm = await self.permissions.authorize_command(
            session.id,
            ws_root,
            cwd,
            command,
            session.terminal_mode,
            typed_by_user=typed_by_user,
            allow_elevated=session.chat_only,
            relax_cwd=session.chat_only,
        )
        if not perm.allowed:
            note = f" (User note: {perm.user_note})" if perm.user_note else ""
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"{perm.reason}{note}",
                is_mutating=True,
            )

        if not cwd.exists() or not cwd.is_dir():
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"Working directory does not exist: `{cwd}`.",
                is_mutating=True,
            )

        elevated_argv = is_elevated_package_command(command) if session.chat_only else None
        if elevated_argv is not None:
            if shutil.which("pkexec") is None:
                return ToolExecutionResult(
                    tool_call_id=tc.id,
                    tool_name=tc.name,
                    ok=False,
                    output="",
                    error=(
                        "This computer has no graphical password window (`pkexec`). "
                        f"Run this in a terminal instead: `{command}`"
                    ),
                    is_mutating=True,
                )
            argv, argv_err = elevated_argv, None
            timeout_s = max(timeout_s, 300)
        else:
            argv, argv_err = _spawn_argv(command, session.terminal_mode)
        if argv_err is not None:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=argv_err,
                is_mutating=True,
            )

        own = None if uses_only_system_programs(command) else find_python_environment(cwd, ws_root)
        env = build_command_env(cwd, session.terminal_mode, own)
        if sys.platform == "win32" or pty is None:
            return await self._exec_pipes(
                tc,
                argv,
                cwd,
                env,
                timeout_s,
                cancel_event=cancel_event,
                on_output=on_output,
            )
        loop = asyncio.get_running_loop()
        master_fd, slave_fd = pty.openpty()
        slave_open = True
        reader_registered = False
        chunks: list[bytes] = []
        pending_output_tasks: set[asyncio.Task[object]] = set()
        eof_event = asyncio.Event()
        too_much = asyncio.Event()
        received = 0
        timed_out = False
        cancelled = False
        exit_code: int | None = None

        def _emit_since(before_idx: int) -> None:
            nonlocal received
            new = b"".join(chunks[before_idx:])
            shown, received = received, received + len(new)
            if on_output is None or not new or shown > _MAX_LIVE_BYTES:
                return
            cleaned_delta = clean_terminal_output(new.decode("utf-8", errors="replace"))
            if received > _MAX_LIVE_BYTES:
                cleaned_delta += "\n... (there is more, but it is not shown here) ...\n"
            if cleaned_delta:
                task = loop.create_task(on_output(cleaned_delta))
                pending_output_tasks.add(task)
                task.add_done_callback(pending_output_tasks.discard)

        def _on_readable() -> None:
            before = len(chunks)
            eof = _drain_fd_nonblocking(master_fd, chunks)
            _emit_since(before)
            if eof:
                eof_event.set()
            elif received > _MAX_OUTPUT_BYTES:
                loop.remove_reader(master_fd)
                too_much.set()

        try:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=slave_fd,
                    stderr=slave_fd,
                    cwd=str(cwd),
                    env=env,
                    start_new_session=True,
                    close_fds=True,
                )
            finally:
                os.close(slave_fd)
                slave_open = False

            os.set_blocking(master_fd, False)
            loop.add_reader(master_fd, _on_readable)
            reader_registered = True

            wait_proc_task = asyncio.create_task(proc.wait())
            stop_events = [too_much] if cancel_event is None else [too_much, cancel_event]
            stop_tasks = [asyncio.create_task(event.wait()) for event in stop_events]

            try:
                done, _ = await asyncio.wait(
                    {wait_proc_task, *stop_tasks},
                    timeout=float(timeout_s),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if wait_proc_task not in done:
                    timed_out = not done
                    cancelled = cancel_event is not None and cancel_event.is_set()
                    await _terminate_process_group(proc.pid)
                    with suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(wait_proc_task, timeout=1.0)
            finally:
                for task in stop_tasks:
                    task.cancel()
                await asyncio.gather(*stop_tasks, return_exceptions=True)
                if not wait_proc_task.done():
                    await _terminate_process_group(proc.pid)
                    wait_proc_task.cancel()
                    await asyncio.gather(wait_proc_task, return_exceptions=True)

            if wait_proc_task.done() and not wait_proc_task.cancelled():
                exit_code = wait_proc_task.result()

            # Allow kernel PTY buffer to deliver any final bytes written right before exit
            if not eof_event.is_set():
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(eof_event.wait(), timeout=0.15)
            before_final = len(chunks)
            _drain_fd_nonblocking(master_fd, chunks)
            _emit_since(before_final)
        except OSError as exc:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"Failed to execute `{argv[0]}`: {exc}",
                is_mutating=True,
            )
        finally:
            if slave_open:
                with suppress(OSError):
                    os.close(slave_fd)
            if reader_registered:
                with suppress(Exception):
                    loop.remove_reader(master_fd)
            with suppress(OSError):
                os.close(master_fd)

        if pending_output_tasks:
            await asyncio.gather(*list(pending_output_tasks), return_exceptions=True)

        raw_output = b"".join(chunks).decode("utf-8", errors="replace")
        cleaned_output = clean_terminal_output(raw_output).strip("\n")
        preview, scratch_path = self._format_or_offload(cleaned_output)

        if cancelled:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output=preview,
                error="Command aborted due to user cancellation.",
                exit_code=exit_code,
                scratch_path=scratch_path,
                is_mutating=True,
            )

        if too_much.is_set():
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output=preview,
                error=(
                    f"Stopped, because the command printed more than {_MAX_OUTPUT_BYTES // 1_000_000} MB. "
                    "Does a loop never end? Otherwise show less, such as with `| head -50`."
                ),
                exit_code=exit_code,
                scratch_path=scratch_path,
                is_mutating=True,
            )

        if timed_out:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output=preview,
                error=(
                    f"Command timed out after {timeout_s}s and process group was terminated. "
                    "If it needs longer, add timeout, in seconds, up to 600."
                ),
                exit_code=exit_code,
                scratch_path=scratch_path,
                is_mutating=True,
            )

        code = 0 if exit_code is None else exit_code
        if code != 0:
            nonempty = [ln.strip() for ln in preview.splitlines() if ln.strip()]
            tail_hint = " | ".join(nonempty[-2:])[:240] if nonempty else "no output"
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output=preview,
                error=f"Command exited with code {code} ({tail_hint}).",
                exit_code=code,
                scratch_path=scratch_path,
                is_mutating=True,
            )

        display_output = preview if preview else "(command exited with code 0; no output)"
        return ToolExecutionResult(
            tool_call_id=tc.id,
            tool_name=tc.name,
            ok=True,
            output=display_output,
            exit_code=0,
            scratch_path=scratch_path,
            is_mutating=True,
        )

    async def _exec_pipes(
        self,
        tc: ToolCall,
        argv: list[str],
        cwd: Path,
        env: dict[str, str],
        timeout_s: int,
        *,
        cancel_event: asyncio.Event | None = None,
        on_output: Callable[[str], Awaitable[None]] | None = None,
    ) -> ToolExecutionResult:
        """Execute a command via piped stdout/stderr on Windows (no POSIX PTY)."""
        chunks: list[bytes] = []
        received = 0
        too_much = asyncio.Event()
        timed_out = False
        cancelled = False
        exit_code: int | None = None
        spawn_kwargs: dict[str, object] = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" else {}
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=str(cwd),
                env=env,
                **spawn_kwargs,  # type: ignore[arg-type]
            )
        except OSError as exc:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"Failed to execute `{argv[0]}`: {exc}",
                is_mutating=True,
            )

        async def _pump() -> None:
            nonlocal received
            assert proc.stdout is not None
            while True:
                data = await proc.stdout.read(8192)
                if not data:
                    return
                chunks.append(data)
                shown, received = received, received + len(data)
                if on_output is not None and shown <= _MAX_LIVE_BYTES:
                    delta = clean_terminal_output(data.decode("utf-8", errors="replace"))
                    if received > _MAX_LIVE_BYTES:
                        delta += "\n... (there is more, but it is not shown here) ...\n"
                    if delta:
                        await on_output(delta)
                if received > _MAX_OUTPUT_BYTES:
                    too_much.set()
                    return

        pump_task = asyncio.create_task(_pump())
        wait_task = asyncio.create_task(proc.wait())
        stop_events = [too_much] if cancel_event is None else [too_much, cancel_event]
        stop_tasks = [asyncio.create_task(ev.wait()) for ev in stop_events]
        try:
            done, _ = await asyncio.wait(
                {wait_task, *stop_tasks},
                timeout=float(timeout_s),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if wait_task not in done:
                timed_out = not done
                cancelled = cancel_event is not None and cancel_event.is_set()
                await _terminate_process_group(proc.pid)
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(wait_task, timeout=2.0)
        finally:
            for task in stop_tasks:
                task.cancel()
            await asyncio.gather(*stop_tasks, return_exceptions=True)
            if not wait_task.done():
                await _terminate_process_group(proc.pid)
                wait_task.cancel()
                await asyncio.gather(wait_task, return_exceptions=True)
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(pump_task, timeout=1.5)
            if not pump_task.done():
                pump_task.cancel()
                await asyncio.gather(pump_task, return_exceptions=True)

        if wait_task.done() and not wait_task.cancelled():
            exit_code = wait_task.result()
        raw_output = b"".join(chunks).decode("utf-8", errors="replace")
        cleaned_output = clean_terminal_output(raw_output).strip("\n")
        preview, scratch_path = self._format_or_offload(cleaned_output)
        if cancelled:
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name=tc.name, ok=False, output=preview,
                error="Command aborted due to user cancellation.", exit_code=exit_code,
                scratch_path=scratch_path, is_mutating=True,
            )
        if too_much.is_set():
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name=tc.name, ok=False, output=preview,
                error=f"Stopped, because the command printed more than {_MAX_OUTPUT_BYTES // 1_000_000} MB.",
                exit_code=exit_code, scratch_path=scratch_path, is_mutating=True,
            )
        if timed_out:
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name=tc.name, ok=False, output=preview,
                error=f"Command timed out after {timeout_s}s and process group was terminated.",
                exit_code=exit_code, scratch_path=scratch_path, is_mutating=True,
            )
        code = 0 if exit_code is None else exit_code
        if code != 0:
            nonempty = [ln.strip() for ln in preview.splitlines() if ln.strip()]
            tail_hint = " | ".join(nonempty[-2:])[:240] if nonempty else "no output"
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name=tc.name, ok=False, output=preview,
                error=f"Command exited with code {code} ({tail_hint}).", exit_code=code,
                scratch_path=scratch_path, is_mutating=True,
            )
        return ToolExecutionResult(
            tool_call_id=tc.id, tool_name=tc.name, ok=True,
            output=preview if preview else "(command exited with code 0; no output)",
            exit_code=0, scratch_path=scratch_path, is_mutating=True,
        )
