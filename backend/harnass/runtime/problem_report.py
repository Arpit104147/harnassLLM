"""What helps to find out why something went wrong: the system, the engine and the last errors.

Nothing here is sent anywhere. The user sees the text, can change it, and decides where it goes.
"""

from __future__ import annotations

import logging
import os
import platform
import re
import subprocess
import sys
from collections import deque
from pathlib import Path

from pydantic import BaseModel

from harnass import __version__
from harnass.config import HarnessConfig
from harnass.runtime.downloads import free_bytes
from harnass.runtime.manager import EngineManager
from harnass.runtime.system import read_memory


_KEPT_ERRORS = 8
_KEPT_ENGINE_LINES = 25
_LONGEST_LINE = 300
_LOGGERS = ("", "uvicorn")  # uvicorn keeps its own to itself
# With these, the engine also writes down what people ask it
_TALKATIVE = frozenset({"-v", "--verbose", "--log-verbose", "-lv", "--verbosity", "--log-verbosity"})


class ProblemReport(BaseModel):
    """The text for a report, and one line about the computer for the form on GitHub."""

    text: str
    system: str


class LastErrors(logging.Handler):
    """Keeps the last errors of the app. Nobody sees the terminal of an installed one."""

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
        self.kept: deque[str] = deque(maxlen=_KEPT_ERRORS)

    def emit(self, record: logging.LogRecord) -> None:
        lines = self.format(record).splitlines()
        # Of a long list of calls, the last ones tell where it happened
        self.kept.append("\n".join(lines if len(lines) < 16 else [lines[0], "  ...", *lines[-14:]]))

    def listen(self) -> None:
        for name in _LOGGERS:
            logging.getLogger(name).addHandler(self)

    def close(self) -> None:
        for name in _LOGGERS:
            logging.getLogger(name).removeHandler(self)
        super().close()


def _processor() -> str:
    if sys.platform == "win32":
        name = platform.processor() or platform.machine()
        return f"{name}, {os.cpu_count()} threads"
    if sys.platform == "darwin":
        try:
            done = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            name = done.stdout.strip() if done.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            name = ""
        return f"{name or platform.machine()}, {os.cpu_count()} threads"
    try:
        names = re.findall(r"^model name\s*: (.+)$", Path("/proc/cpuinfo").read_text(), re.MULTILINE)
    except OSError:
        names = []
    return f"{names[0] if names else platform.machine()}, {os.cpu_count()} threads"


def _system() -> str:
    if sys.platform == "win32":
        return f"Windows {platform.release()}"
    if sys.platform == "darwin":
        ver = platform.mac_ver()[0]
        return f"macOS {ver}" if ver else "macOS"
    try:
        name = platform.freedesktop_os_release()["PRETTY_NAME"]
    except (OSError, KeyError):
        name = platform.system()
    return name


def _without_private(text: str, config: HarnessConfig) -> str:
    """Take out the name of the user, where it is part of a path, and every key."""
    for name in ("lmstudio_api_key", "unsloth_api_key", "custom_api_key"):
        secret = getattr(config, name)
        if secret != type(config).model_fields[name].default:
            text = text.replace(secret, "(key)")
    for secret in filter(None, config.cloud_keys.values()):
        text = text.replace(secret, "(key)")
    text = re.sub(r"(?i)\b(bearer|api[-_ ]?key|token|password)(\W{1,3})[\w.+/=-]{8,}", r"\1\2(key)", text)
    home = Path.home()
    return re.sub(rf"(?<=/){re.escape(home.name)}(?=/|\W|$)", "(you)", text.replace(str(home), "~"))


def _engine_lines(manager: EngineManager) -> list[str]:
    process = manager.process
    if process is not None and _TALKATIVE & set(process.arguments):
        return ["(left out, because the engine was told to write down everything)"]
    try:
        lines = (manager.data_dir / "engine.log").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return lines[-_KEPT_ENGINE_LINES:]


async def describe(
    manager: EngineManager, config: HarnessConfig, installed: str, errors: list[str], in_window: list[str]
) -> ProblemReport:
    """Put everything together. `in_window` are the mistakes that the interface noticed."""
    await manager.scanned()
    memory, status = read_memory(), manager.status()
    hardware = await manager.official.hardware()
    engine = manager.official.in_use()
    system = f"{_system()}, {memory.total / 1e9:.0f} GB memory, {hardware.summary()}"
    model = f"{status.model_name or 'none'} ({status.state})"
    desktop = os.environ.get("XDG_CURRENT_DESKTOP")
    session_type = os.environ.get("XDG_SESSION_TYPE")
    system_line = (
        f"System: {_system()}, {platform.release()}, {desktop or '?'} on {session_type or '?'}"
        if desktop or session_type
        else f"System: {_system()}, {platform.release()}"
    )
    lines = [
        f"harnassLLM {__version__}, {installed}",
        system_line,
        f"Processor: {_processor()}",
        f"Memory: {memory.available / 1e9:.1f} of {memory.total / 1e9:.1f} GB free",
        f"Disk: {free_bytes(manager.data_dir) / 1e9:.0f} GB free",
        f"Graphics: {hardware.summary()}",
        f"Engine: {f'{engine.name} {engine.release}' if engine else 'none'}",
        f"Models from: {config.default_provider}",
        f"Loaded model: {model}",
    ]
    if status.error:
        lines.append(f"Problem with it: {status.error}")
    for title, part in (
        ("Errors of the app", errors),
        ("Errors in the window", in_window),
        ("Last lines of the engine", _engine_lines(manager)),
    ):
        if part:
            lines += ["", f"{title}:", *(line[:_LONGEST_LINE] for entry in part for line in entry.splitlines())]
    return ProblemReport(text=_without_private("\n".join(lines), config), system=system)
