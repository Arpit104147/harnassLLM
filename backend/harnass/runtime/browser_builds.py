"""The browsers that the app has of its own: getting one, trying it, and going back to the one before.

Which version belongs to this version of the app says `browser_pins.json`, with the address, the size and the checksum
for each kind of computer. A build without a checksum is not ready yet and is never downloaded.

Each version has a folder of its own, `browsers/<engine>/<version>/`. It is used from the moment it has started once,
which a note in its folder says. Until then the version before it goes on, and that one stays to go back to.
"""

from __future__ import annotations

import asyncio
import errno
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, TypeAdapter

from harnass.in_place import put_in_place
from harnass.runtime.cdp import BrowserError, StartError
from harnass.runtime.downloads import DownloadError
from harnass.runtime.engines import EngineError
from harnass.runtime.hardware import machine_name
from harnass.runtime.official import unpack
from harnass.runtime.release_files import Asset, fetch


_PINS = Path(__file__).with_name("browser_pins.json")
_ROOM = 4  # the download and the unpacked build together take about this many times the download
_NOTE = ".works"
_VERSION_RE = re.compile(r"\d+(?:\.\d+)+")
_SYSTEMS = {"win32": "windows", "darwin": "macos"}
# The libraries that a hidden Chromium takes from the system: their packages for apt and for pacman
_PACKAGES = {
    "libnss3.so": ("libnss3", "nss"),
    "libnssutil3.so": ("libnss3", "nss"),
    "libsmime3.so": ("libnss3", "nss"),
    "libnspr4.so": ("libnspr4", "nspr"),
    "libplc4.so": ("libnspr4", "nspr"),
    "libplds4.so": ("libnspr4", "nspr"),
    "libasound.so.2": ("libasound2", "alsa-lib"),
    "libatk-1.0.so.0": ("libatk1.0-0", "at-spi2-core"),
    "libatk-bridge-2.0.so.0": ("libatk-bridge2.0-0", "at-spi2-core"),
    "libatspi.so.0": ("libatspi2.0-0", "at-spi2-core"),
    "libcairo.so.2": ("libcairo2", "cairo"),
    "libcups.so.2": ("libcups2", "libcups"),
    "libdbus-1.so.3": ("libdbus-1-3", "dbus"),
    "libdrm.so.2": ("libdrm2", "libdrm"),
    "libexpat.so.1": ("libexpat1", "expat"),
    "libgbm.so.1": ("libgbm1", "mesa"),
    "libgio-2.0.so.0": ("libglib2.0-0", "glib2"),
    "libglib-2.0.so.0": ("libglib2.0-0", "glib2"),
    "libgobject-2.0.so.0": ("libglib2.0-0", "glib2"),
    "libpango-1.0.so.0": ("libpango-1.0-0", "pango"),
    "libudev.so.1": ("libudev1", "systemd-libs"),
    "libX11.so.6": ("libx11-6", "libx11"),
    "libxcb.so.1": ("libxcb1", "libxcb"),
    "libXcomposite.so.1": ("libxcomposite1", "libxcomposite"),
    "libXdamage.so.1": ("libxdamage1", "libxdamage"),
    "libXext.so.6": ("libxext6", "libxext"),
    "libXfixes.so.3": ("libxfixes3", "libxfixes"),
    "libxkbcommon.so.0": ("libxkbcommon0", "libxkbcommon"),
    "libXrandr.so.2": ("libxrandr2", "libxrandr"),
}
# Ubuntu since 24.04 and Debian since 13 call these "libasound2t64" and so on
_NEW_NAMES = {"libasound2", "libatk1.0-0", "libatk-bridge2.0-0", "libatspi2.0-0", "libcups2", "libglib2.0-0"}
_DPKG = Path("/var/lib/dpkg/info")

# Starts a program once and returns what it calls itself, such as HeadlessChrome/159.0.8154.112
Starter = Callable[[Path], Awaitable[str]]


class Build(BaseModel):
    """The download for one kind of computer."""

    url: str
    size: int
    sha256: str  # empty while nobody has taken it
    program: str  # where the program is in the archive


class Pin(BaseModel):
    """The version of an engine that belongs to this version of the app."""

    version: str
    builds: dict[str, Build]


class BuildError(RuntimeError):
    """The browser cannot be had or does not start, with a reason for the user and the command that helps, if any."""

    def __init__(self, reason: str, command: str = "") -> None:
        super().__init__(reason)
        self.command = command


class BuildState(BaseModel):
    """One of the app's own browsers as the settings show it."""

    engine: str
    version: str = ""  # the one in use
    previous: str = ""  # an older one that can be gone back to
    newest: str = ""  # the one that belongs to this version of the app
    size: int = 0  # of its download in bytes
    update: bool = False
    why_not: str = ""  # why it cannot be downloaded here
    problem: str = ""  # why the newest copy here is not used
    command: str = ""  # what helps against that, in a terminal
    step: Literal["", "downloading", "unpacking", "trying"] = ""
    received: int = 0
    error: str = ""  # why the last download failed


class _Works(BaseModel):
    """The note in the folder of a version that has started."""

    program: str
    said: str = ""


class _Busy(BaseModel):
    """How far a download is, and how the last one ended."""

    step: Literal["", "downloading", "unpacking", "trying"] = ""
    received: int = 0
    error: str = ""
    problem: str = ""
    command: str = ""


def read_pins(path: Path = _PINS) -> dict[str, Pin]:
    return TypeAdapter(dict[str, Pin]).validate_json(path.read_bytes())


def this_system() -> str:
    """This kind of computer as the pins call it, such as linux-x64."""
    return f"{_SYSTEMS.get(sys.platform, sys.platform)}-{machine_name()}"


class BrowserBuilds:
    """The browsers in the app's own folder. `start` is how one is tried."""

    def __init__(self, config_dir: Path, *, start: Starter, pins: dict[str, Pin] | None = None) -> None:
        self._folder = config_dir.expanduser().resolve() / "browsers"
        self._start = start
        self._pins = read_pins() if pins is None else pins
        self._system = this_system()
        self._busy: dict[str, _Busy] = {}

    def program(self, engine: str = "chromium") -> Path | None:
        """The program to start: the newest one that has started before."""
        return used[1] if (used := self.used(engine)) else None

    def used(self, engine: str = "chromium") -> tuple[str, Path] | None:
        """The same with its version."""
        return next(iter(self._working(engine)), None)

    def state(self, engine: str = "chromium") -> BuildState:
        now, pin, working, here = self._now(engine), self._pins.get(engine), self._working(engine), self._versions(engine)
        build = pin.builds.get(self._system) if pin else None
        version = working[0][0] if working else ""
        problem = now.problem
        if not problem and here and here[0].name != version:  # the app was closed in between
            problem = "It is here, but it has not started yet."
        return BuildState(
            engine=engine,
            version=version,
            previous=working[1][0] if len(working) > 1 else "",
            newest=pin.version if pin else "",
            size=build.size if build else 0,
            update=bool(pin and version) and _numbers(pin.version) > _numbers(version) and not self._why_not(engine),
            why_not=self._why_not(engine),
            problem=problem,
            command=now.command,
            step=now.step,
            received=now.received,
            error=now.error,
        )

    # ------------------------------------------------------------ changing them

    async def fetch(self, engine: str = "chromium", on_progress: Callable[[int], None] | None = None) -> Path:
        """Get the version that belongs to this app, try it, and use it from now on. Returns its program.

        One that is here already is only tried again. `on_progress` hears the bytes received so far.
        """
        now = self._free(engine)
        if reason := self._why_not(engine):
            raise BuildError(reason)
        pin = self._pins[engine]
        now.step, now.received, now.error = "trying", 0, ""
        try:
            folder = self._folder / engine / pin.version
            problem = await self._try(engine, folder) if folder.is_dir() else BuildError("It is not here yet.")
            if problem and not problem.command:  # else the copy is good, and something else has to be done first
                await self._get(engine, pin, now, on_progress)
                now.step = "trying"
                problem = await self._try(engine, folder)
            if problem:
                raise problem
            await asyncio.to_thread(self._tidy, engine)
            return folder / pin.builds[self._system].program
        except BuildError as exc:
            now.error = str(exc)
            raise
        except (EngineError, DownloadError, OSError) as exc:
            now.error = _reason(exc)
            raise BuildError(now.error) from exc
        finally:
            now.step = ""

    async def try_out(self, engine: str = "chromium") -> str:
        """Start the newest copy that is here once more. Returns why it does not, which is empty when it does.

        One that does not start is not used any longer. The version before takes over, if there is one.
        """
        now = self._free(engine)
        here = self._versions(engine)
        if not here:
            return "It is not on this computer."
        now.step = "trying"
        try:
            return str(await self._try(engine, here[0]) or "")
        finally:
            now.step = ""

    def go_back(self, engine: str = "chromium") -> None:
        """Delete what is newer than the version before, so that this one is used again."""
        now, working = self._free(engine), self._working(engine)
        if len(working) < 2:
            raise BuildError("There is no earlier version to go back to.")
        for folder in self._versions(engine):
            if folder.name == working[1][0]:
                break
            self._delete(folder)
        now.problem = now.command = now.error = ""

    def remove(self, engine: str = "chromium") -> None:
        """Delete all versions."""
        now = self._free(engine)
        for folder in self._versions(engine):
            self._delete(folder)
        now.problem = now.command = now.error = ""

    # ------------------------------------------------------------ what is here

    def _now(self, engine: str) -> _Busy:
        return self._busy.setdefault(engine, _Busy())

    def _free(self, engine: str) -> _Busy:
        now = self._now(engine)
        if now.step:
            raise BuildError("It is being downloaded or tried at the moment.")
        return now

    def _why_not(self, engine: str) -> str:
        if engine not in self._pins:
            return "This version of the app has no such browser."
        build = self._pins[engine].builds.get(self._system)
        if build is None:
            return f"There is no build of this browser for this kind of computer ({self._system})."
        if not build.sha256:
            return "This build is not ready yet: the app does not know its checksum, so it could not check the download."
        return ""

    def _versions(self, engine: str) -> list[Path]:
        """The folders of all versions, the newest first."""
        folders = [f for f in (self._folder / engine).glob("*") if _VERSION_RE.fullmatch(f.name) and f.is_dir()]
        return sorted(folders, key=lambda f: _numbers(f.name), reverse=True)

    def _working(self, engine: str) -> list[tuple[str, Path]]:
        """The versions that have started before, with their program, the newest first."""
        found = []
        for folder in self._versions(engine):
            with suppress(OSError, ValueError):
                program = folder / _Works.model_validate_json((folder / _NOTE).read_bytes()).program
                if program.is_file():
                    found.append((folder.name, program))
        return found

    async def _try(self, engine: str, folder: Path) -> BuildError | None:
        """Start this copy once. What comes of it is noted in its folder, and returned if it is a problem."""
        now, note, problem = self._now(engine), folder / _NOTE, None
        program = self._program_in(engine, folder)
        try:
            if not program or not (folder / program).is_file():
                raise StartError("its program is missing")
            said = await self._start(folder / program)
            note.write_text(_Works(program=program, said=said).model_dump_json(), "utf-8")
        except (BrowserError, OSError) as exc:
            note.unlink(missing_ok=True)
            problem = await asyncio.to_thread(_explain, folder / program, exc)
            if before := self._working(engine):
                problem = BuildError(f"{problem} Version {before[0][0]} is used as before.", problem.command)
        now.problem, now.command = str(problem or ""), problem.command if problem else ""
        return problem

    def _program_in(self, engine: str, folder: Path) -> str:
        """Where the program is, also in a folder that was copied here from another computer."""
        with suppress(OSError, ValueError):
            return _Works.model_validate_json((folder / _NOTE).read_bytes()).program
        pin = self._pins.get(engine)
        build = pin.builds.get(self._system) if pin else None
        return build.program if build else ""

    # ------------------------------------------------------------ files

    async def _get(self, engine: str, pin: Pin, now: _Busy, on_progress: Callable[[int], None] | None) -> None:
        """Download, check and unpack a build. Its folder is there when all of it is good, and else not at all."""
        build, place = pin.builds[self._system], self._folder / engine
        await asyncio.to_thread(place.mkdir, parents=True, exist_ok=True)
        for left_over in place.glob(".*-*"):  # of a download or a removal the computer was switched off in
            shutil.rmtree(left_over, ignore_errors=True)
        if shutil.disk_usage(place).free < build.size * _ROOM:
            raise BuildError(f"There is not enough free disk space. It needs about {build.size * _ROOM / 1e6:.0f} MB for a moment.")
        with tempfile.TemporaryDirectory(dir=place, prefix=".download-", ignore_cleanup_errors=True) as temporary:
            now.step, archive, new = "downloading", Path(temporary) / "build.zip", Path(temporary) / "new"
            asset = Asset(file=archive.name, url=build.url, size_bytes=build.size, sha256=build.sha256)
            async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=15)) as client:
                async for received in fetch(client, asset, archive, at_most=build.size):
                    now.received = received
                    if on_progress:
                        on_progress(received)
            now.step = "unpacking"
            await asyncio.to_thread(unpack, archive, new, links=self._system.startswith("macos"))
            if (folder := place / pin.version).exists():
                await asyncio.to_thread(self._delete, folder)
            await asyncio.to_thread(put_in_place, new, folder)

    def _tidy(self, engine: str) -> None:
        """Keep the version in use and the one before it."""
        kept = {version for version, _ in self._working(engine)[:2]}
        for folder in self._versions(engine):
            if folder.name not in kept:
                with suppress(BuildError):
                    self._delete(folder)

    def _delete(self, folder: Path) -> None:
        """Delete a version. It loses its name first, so that half of one is never taken for a browser."""
        aside = folder.with_name(f".old-{folder.name}")
        shutil.rmtree(aside, ignore_errors=True)
        try:
            put_in_place(folder, aside)
        except OSError as exc:  # Windows holds on to the files of a program that runs
            raise BuildError("The browser is running. Close it first.") from exc
        shutil.rmtree(aside, ignore_errors=True)


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def _reason(exc: BaseException) -> str:
    """Say why a download failed. A full disk can hide behind another error."""
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, OSError) and cause.errno in (errno.ENOSPC, errno.EDQUOT):
            return "The disk is full. Make some room and try again."
        cause = cause.__cause__
    return str(exc)


# ---------------------------------------------------------------- what the system lacks


def _explain(program: Path, exc: Exception) -> BuildError:
    """Say why a copy does not start, and what helps, if that is known."""
    missing, too_old = missing_libraries(program)
    if too_old:
        return BuildError(f"This system is too old for it: it needs {too_old} or newer.")
    if missing:
        names = ", ".join(missing[:4]) + (f" and {len(missing) - 4} more" if len(missing) > 4 else "")
        return BuildError(f"It needs libraries that this system does not have: {names}.", install_command(missing))
    said = exc.said.splitlines()[-1:] if isinstance(exc, StartError) else []
    return BuildError(f"It does not start: {exc}." + (f" It said: {said[0][:300]}" if said else ""))


def missing_libraries(program: Path) -> tuple[list[str], str]:
    """Ask Linux which libraries a program does not find, and which version of the C library it lacks."""
    if not sys.platform.startswith("linux") or not program.is_file():
        return [], ""
    try:
        done = subprocess.run(
            ["ldd", str(program)], capture_output=True, text=True, errors="replace", timeout=10, check=False,
            env={"PATH": os.environ.get("PATH", ""), "LC_ALL": "C"},  # not with the libraries of the app
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return [], ""
    said = done.stdout + done.stderr
    versions = re.findall(r"version [`'](GLIBC_[\d.]+)' not found", said)
    missing = dict.fromkeys(re.findall(r"^\s*(\S+) => not found", said, re.MULTILINE))
    return list(missing), max(versions, key=_numbers, default="").replace("_", " ")


def install_command(libraries: Iterable[str]) -> str:
    """The command that installs these libraries here. Empty where nobody knows it."""
    libraries = list(libraries)
    known = [_PACKAGES[name] for name in libraries if name in _PACKAGES]
    # Fedora and openSUSE find the package by what is in it
    holding = [f"{name}()(64bit)" for name in libraries]
    if shutil.which("apt-get"):
        is_new = any(True for _ in _DPKG.glob("*t64:*.list"))
        command, packages = "sudo apt install", [apt + "t64" * (is_new and apt in _NEW_NAMES) for apt, _ in known]
    elif shutil.which("dnf"):
        command, packages = "sudo dnf install", holding
    elif shutil.which("zypper"):
        command, packages = "sudo zypper install", holding
    elif shutil.which("pacman"):
        command, packages = "sudo pacman -S --needed", [arch for _, arch in known]
    else:
        return ""
    return shlex.join([*command.split(), *dict.fromkeys(packages)]) if packages else ""
