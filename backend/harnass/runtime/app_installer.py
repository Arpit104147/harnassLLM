"""Installs a new version of the app: gets it, checks it, and puts it in the place of this one."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel

from harnass import __version__
from harnass.config import HarnessConfig
from harnass.runtime.app_updates import AppUpdates, NoAnswer, is_newer
from harnass.runtime.downloads import DownloadError, free_bytes
from harnass.runtime.release_files import fetch

# A version has about 150 MB, and takes a few times that while it is unpacked
_MAX_DOWNLOAD_BYTES = 1_000_000_000
_SPARE_BYTES = 1_000_000_000
# How `pkexec` and the helper of the package end
_WINDOW_CLOSED = 126
_NOT_ALLOWED = 127
_NO_CHECKSUMS = 10
_WRONG_FILE = 11


class AppInstall(BaseModel):
    """How far getting a new version is."""

    state: Literal["", "downloading", "ready", "installing", "installed"] = ""
    version: str = ""
    received: int = 0
    size: int = 0
    asks_password: bool = False
    problem: str = ""  # why it stopped
    command: str = ""  # installs the version in a terminal, if the app cannot do it


class InstallError(RuntimeError):
    """The new version cannot be installed, with a reason for the user."""

    def __init__(self, reason: str, command: str = "") -> None:
        super().__init__(reason)
        self.command = command


def own_appimage() -> Path | None:
    """Return the AppImage that the app was started from. The app's window finds it out."""
    path = os.environ.pop("HARNASS_APPIMAGE", "")  # it is nothing for the programs that are started from here
    return Path(path) if path else None


def own_helper() -> Path | None:
    """Return the program that a package brought along to install the next one."""
    if not getattr(sys, "frozen", False):
        return None
    helper = Path(sys.executable).parents[1] / "install-update"
    return helper if helper.is_file() and shutil.which("apt-get") else None


class AppInstaller:
    """Gets one version at a time. An app that runs from its source code cannot do this."""

    def __init__(
        self,
        config: HarnessConfig,
        updates: AppUpdates,
        *,
        current: str = __version__,
        appimage: Path | None = None,
        helper: Path | None = None,
    ) -> None:
        self._updates = updates
        self._current = current
        self._appimage = appimage
        self._helper = helper
        self._folder = config.global_config_dir.expanduser().resolve() / "runtime" / "update"
        self._file = self._folder
        self._task: asyncio.Task[None] | None = None
        self.possible = bool(appimage or helper)
        if appimage:
            self.kind = "AppImage"
        elif helper:
            self.kind = "installed as a package"
        elif sys.platform == "darwin" and getattr(sys, "frozen", False):
            self.kind = "macOS app"
        elif sys.platform == "win32" and getattr(sys, "frozen", False):
            self.kind = "Windows app"
        else:
            self.kind = "from its source code"
        self.status = AppInstall()

    def start(self) -> None:
        """Get the newest version in the background. A second click changes nothing."""
        if not self.possible:
            raise InstallError("This copy of the app cannot update itself.")
        if not self.status.state:
            self.status = AppInstall(state="downloading", asks_password=self._appimage is None)
            self._task = asyncio.create_task(self._download(self.status))

    def install(self) -> None:
        """Put the version that was downloaded in the place of this one, in the background."""
        if self.status.state != "ready":
            raise InstallError("There is no new version to install yet.")
        self.status.state, self.status.problem, self.status.command = "installing", "", ""
        self._task = asyncio.create_task(self._install(self.status))

    async def cancel(self) -> None:
        """Stop a download, and forget what was downloaded."""
        if self.status.state in ("downloading", "ready"):
            await self.close()
            self.status = AppInstall()
            shutil.rmtree(self._folder, ignore_errors=True)

    async def close(self) -> None:
        """Stop what can be stopped. The system finishes what it already began to install."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.wait({self._task})

    async def _download(self, status: AppInstall) -> None:
        try:
            await self._get(status)
        except (NoAnswer, DownloadError) as exc:
            status.state, status.problem = "", str(exc)
        except OSError as exc:
            status.state, status.problem = "", f"The download cannot be saved: {exc.strerror or exc}."
        else:
            status.state = "ready"

    async def _get(self, status: AppInstall) -> None:
        if self._appimage and not os.access(self._appimage.parent, os.W_OK):
            raise DownloadError(f"The app may not replace {self._appimage}. Download the new version by hand.")
        ending = "_amd64.AppImage" if self._appimage else "_amd64.deb"
        async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=15)) as client:
            release = await self._updates.newest(client)
            if not is_newer(release.version, self._current):
                raise DownloadError("You have the newest version.")
            asset = next((a for a in release.files.values() if a.file.endswith(ending)), None)
            if asset is None:
                raise DownloadError("The new version has no file for this computer yet.")
            status.version, status.size = release.version, asset.size_bytes
            shutil.rmtree(self._folder, ignore_errors=True)
            self._folder.mkdir(parents=True, exist_ok=True)
            if free_bytes(self._folder) < asset.size_bytes + _SPARE_BYTES:
                raise DownloadError("There is not enough free disk space. It needs about 1 GB.")
            self._file = self._folder / f"harnassLLM_{release.version}{ending}"
            async for received in fetch(client, asset, self._file, at_most=_MAX_DOWNLOAD_BYTES):
                status.received = received

    async def _install(self, status: AppInstall) -> None:
        try:
            if self._appimage:
                await asyncio.to_thread(_replace, self._appimage, self._file)
            else:
                await self._ask_system(status.version)
        except InstallError as exc:
            status.state, status.problem, status.command = "ready", str(exc), exc.command
        except OSError as exc:
            status.state, status.problem = "ready", f"The new version cannot be saved: {exc.strerror or exc}."
        else:
            self._updates.note_installed(status.version)
            shutil.rmtree(self._folder, ignore_errors=True)
            status.state = "installed"

    async def _ask_system(self, version: str) -> None:
        """Let the helper of the package install the file. The system asks for the password first."""
        # Not a pipe: if the app ended while the system installs, that would fail half-way
        log = self._folder / "install.log"
        with log.open("wb") as output:
            try:
                process = await asyncio.create_subprocess_exec(
                    "pkexec", str(self._helper), str(self._file), version,
                    stdin=asyncio.subprocess.DEVNULL, stdout=output, stderr=output, start_new_session=True,
                )  # fmt: skip
                code = await process.wait()
            except FileNotFoundError:
                code = _NOT_ALLOWED
        if code:
            raise self._reason(code, log.read_text(encoding="utf-8", errors="replace"))

    def _reason(self, code: int, said: str) -> InstallError:
        if code == _WINDOW_CLOSED:
            return InstallError("The password window was closed, so nothing was changed.")
        if code == _NOT_ALLOWED and "Not authorized" in said:
            return InstallError("The password was not right, so nothing was changed.")
        if code == _NO_CHECKSUMS:
            return InstallError("The new version could not be checked on GitHub, so nothing was changed. Try again.")
        if code == _WRONG_FILE:
            return InstallError("This is not the file from GitHub, so it was not installed.")
        command = f"sudo apt install {shlex.quote(str(self._file))}"
        if code == _NOT_ALLOWED:
            return InstallError("This system has no window for the password. Type this in a terminal instead:", command)
        errors = re.findall(r"^E: (.+)", said, re.MULTILINE)
        reason = f": {errors[-1]}" if errors else "."
        return InstallError(f"The system could not install it{reason} You can try it in a terminal:", command)


def _replace(old: Path, new: Path) -> None:
    """Replace a file in one step, so there is always a whole one. The running app keeps the old one open."""
    fd, draft_str = tempfile.mkstemp(dir=old.parent, prefix=f".{old.name}.", suffix=".new")
    os.close(fd)
    draft = Path(draft_str)
    try:
        shutil.copyfile(new, draft)
        shutil.copymode(old, draft)
        draft.replace(old)
    finally:
        draft.unlink(missing_ok=True)
