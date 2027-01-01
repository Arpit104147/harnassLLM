"""The browsers of the trial: where they come from, how they are fetched and unpacked, and what their files hold.

Nothing here is used by the app. Its own list of fixed versions comes from what `look_at_all` finds.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

CHROMIUM = "159.0.8154.112"
LIGHTPANDA = "1.0.11"
#: In this order they are fetched and named
ENGINES = ("full", "shell", "lightpanda")
NAMES = {"full": "full Chrome for Testing", "shell": "Chromium headless shell", "lightpanda": "Lightpanda"}

_GOOGLE = "https://storage.googleapis.com/chrome-for-testing-public"
_LIGHTPANDA = "https://github.com/lightpanda-io/browser/releases/download"
_LIGHTPANDA_LIST = "https://api.github.com/repos/lightpanda-io/browser/releases/tags"
# Our name of each system, and Google's
_GOOGLE_NAMES = {
    "linux-x64": "linux64", "linux-arm64": "linux-arm64", "windows-x64": "win64", "macos-arm64": "mac-arm64", "macos-x64": "mac-x64",
}  # fmt: skip
_LIGHTPANDA_NAMES = {
    "linux-x64": "lightpanda-x86_64-linux", "linux-arm64": "lightpanda-aarch64-linux",
    "macos-arm64": "lightpanda-aarch64-macos", "macos-x64": "lightpanda-x86_64-macos",
}  # fmt: skip
# The same program for Linux systems with another C library, such as Alpine. Only its checksum is of interest
_MORE_LIGHTPANDA = ("lightpanda-x86_64-linux-musl", "lightpanda-aarch64-linux-musl")
PLATFORMS = tuple(_GOOGLE_NAMES)
_MAC_PROGRAM = "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"


@dataclass(frozen=True)
class Build:
    """One browser for one system."""

    engine: str
    platform: str
    url: str
    program: str  # where the program lies in its unpacked folder, with / on every system

    @property
    def packed(self) -> bool:
        return self.url.endswith(".zip")


def this_platform() -> str:
    """The name of this system, as the list of fixed versions will use it."""
    system = {"linux": "linux", "win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform)
    machine = platform.machine().lower()
    return f"{system}-{'arm64' if machine in ('arm64', 'aarch64') else 'x64' if machine in ('x86_64', 'amd64') else machine}"


def build_of(engine: str, system: str) -> Build | None:
    """Where the program of this engine for this system comes from. None when its makers offer none."""
    if engine == "lightpanda":
        name = _LIGHTPANDA_NAMES.get(system)
        return Build(engine, system, f"{_LIGHTPANDA}/{LIGHTPANDA}/{name}", name) if name else None
    folder = _GOOGLE_NAMES.get(system)
    if folder is None:
        return None
    pack = f"{'chrome' if engine == 'full' else 'chrome-headless-shell'}-{folder}"
    if engine == "full":
        program = {"windows": "chrome.exe", "macos": _MAC_PROGRAM}.get(system.split("-")[0], "chrome")
    else:
        program = "chrome-headless-shell.exe" if system.startswith("windows") else "chrome-headless-shell"
    return Build(engine, system, f"{_GOOGLE}/{CHROMIUM}/{folder}/{pack}.zip", f"{pack}/{program}")


def all_builds() -> list[Build]:
    """Every browser for every system that the app's list of fixed versions can name."""
    return [build for engine in ENGINES for system in PLATFORMS if (build := build_of(engine, system))]


# ---------------------------------------------------------------------------------------- fetching


@dataclass(frozen=True)
class Fetched:
    """What came down, and whether the server's own checksum agrees with it."""

    size: int
    sha256: str
    md5: str
    server_md5: str  # empty where the server names none

    @property
    def whole(self) -> bool | None:
        return self.md5 == self.server_md5 if self.server_md5 else None


def fetch(url: str, target: Path, *, tries: int = 3, on_progress: Callable[[int, int], None] | None = None) -> Fetched:
    """Download one file. A broken connection is tried again from the beginning."""
    for turn in range(1, tries + 1):
        try:
            return _fetch(url, target, on_progress)
        except (OSError, urllib.error.URLError, ValueError) as exc:
            if turn == tries:
                raise OSError(f"{url} did not come down after {tries} tries: {exc}") from exc
            time.sleep(3.0 * turn)
    raise AssertionError("not reached")


def _fetch(url: str, target: Path, on_progress: Callable[[int, int], None] | None) -> Fetched:
    sha, md5, size = hashlib.sha256(), hashlib.md5(usedforsecurity=False), 0
    request = urllib.request.Request(url, headers={"User-Agent": "engine-trial"})
    with urllib.request.urlopen(request, timeout=60) as answer, target.open("wb") as file:
        named = [part.strip() for line in answer.headers.get_all("x-goog-hash") or [] for part in line.split(",")]
        expected = int(answer.headers.get("Content-Length") or 0)
        while block := answer.read(1 << 20):
            sha.update(block)
            md5.update(block)
            size += len(block)
            file.write(block)
            if on_progress:
                on_progress(size, expected)
    if expected and size != expected:
        raise ValueError(f"{size} of {expected} bytes")
    theirs = next((base64.b64decode(part[4:]).hex() for part in named if part.startswith("md5=")), "")
    return Fetched(size, sha.hexdigest(), md5.hexdigest(), theirs)


def unpack(archive: Path, folder: Path) -> None:
    """Unpack a zip with its links and with the mark of files that may run. Python's own `extractall` drops both."""
    with zipfile.ZipFile(archive) as pack:
        for item in pack.infolist():
            name = PurePosixPath(item.filename)
            if name.is_absolute() or ".." in name.parts or "\\" in item.filename or ":" in item.filename:
                raise ValueError(f"{item.filename} wants to lie outside its folder")
            place, mode = folder.joinpath(*name.parts), item.external_attr >> 16
            if item.is_dir():
                place.mkdir(parents=True, exist_ok=True)
                continue
            place.parent.mkdir(parents=True, exist_ok=True)
            if stat.S_ISLNK(mode):
                os.symlink(pack.read(item).decode(), place)
                continue
            with pack.open(item) as source, place.open("wb") as file:
                while block := source.read(1 << 20):
                    file.write(block)
            if mode & 0o111 and sys.platform != "win32":
                place.chmod(0o755)


def get(build: Build, folder: Path) -> tuple[Path, dict[str, Any]]:
    """Fetch a browser into a folder of its own. Returns the program and what was found out on the way."""
    place = folder / build.engine
    place.mkdir(parents=True, exist_ok=True)
    began = time.monotonic()
    if build.packed:
        archive = folder / f"{build.engine}.zip"
        fetched = fetch(build.url, archive)
        down = time.monotonic() - began
        unpack(archive, place)
        archive.unlink()  # so that never more than one of them takes room
    else:
        fetched = fetch(build.url, place / build.program)
        down = time.monotonic() - began
        (place / build.program).chmod(0o755)
    program = place.joinpath(*build.program.split("/"))
    if not program.is_file():
        raise OSError(f"there is no {build.program} in {build.url}")
    size = sum(file.lstat().st_size for file in place.rglob("*") if file.is_file() and not file.is_symlink())
    return program, {
        "url": build.url, "download_mb": round(fetched.size / 1e6), "disk_mb": round(size / 1e6), "sha256": fetched.sha256,
        "same_as_the_servers_checksum": fetched.whole, "download_seconds": round(down, 1),
    }  # fmt: skip


# ---------------------------------------------------------------------------------------- question j: all files


def look_into(archive: Path) -> dict[str, Any]:
    """How a zip is built: its folders at the top, its links, and the files that may run."""
    with zipfile.ZipFile(archive) as pack:
        items = pack.infolist()
        links = {i.filename: pack.read(i).decode() for i in items if stat.S_ISLNK(i.external_attr >> 16)}
        runs = [i.filename for i in items if not i.is_dir() and i.filename not in links and i.external_attr >> 16 & 0o111]
        return {
            "files": sum(not i.is_dir() for i in items),
            "unpacked_bytes": sum(i.file_size for i in items),
            "top": sorted({i.filename.split("/")[0] for i in items}),
            "links": links,
            "may_run": runs,
            # 3 is a zip from Linux or macOS, which has those marks. One from Windows (0) has none
            "made_on": sorted({i.create_system for i in items}),
        }


def _digests() -> dict[str, str]:
    """The SHA-256 that GitHub itself names for each file of Lightpanda's release."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "engine-trial"}
    if token := os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"{_LIGHTPANDA_LIST}/{LIGHTPANDA}", headers=headers)
    with urllib.request.urlopen(request, timeout=30) as answer:
        assets = json.load(answer).get("assets", [])
    return {item["name"]: str(item.get("digest") or "").removeprefix("sha256:") for item in assets}


def look_at_all(builds: list[Build] | None = None, *, on_done: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Download every file once, one after the other, and keep only its checksum, size and build plan."""
    found: dict[str, Any] = {"files": {}, "errors": []}
    try:
        digests = _digests()
        found["lightpanda_release"] = digests
    except (OSError, ValueError) as exc:
        digests = {}
        found["errors"].append(f"GitHub named no checksums for Lightpanda: {exc}")
    todo = list(all_builds() if builds is None else builds)
    if builds is None:
        todo += [Build("lightpanda", name, f"{_LIGHTPANDA}/{LIGHTPANDA}/{name}", name) for name in _MORE_LIGHTPANDA]
    for build in todo:
        name = build.url.rsplit("/", 1)[1]
        try:
            with tempfile.TemporaryDirectory(prefix="engine-trial-") as folder:
                archive = Path(folder) / "file"
                fetched = fetch(build.url, archive)
                facts: dict[str, Any] = {
                    "engine": build.engine, "platform": build.platform, "url": build.url, "size": fetched.size, "sha256": fetched.sha256,
                    "program": build.program, "same_as_the_servers_checksum": fetched.whole,
                }  # fmt: skip
                if theirs := digests.get(name):
                    facts["same_as_the_servers_checksum"] = theirs == fetched.sha256
                if build.packed:
                    facts["zip"] = look_into(archive)
                    with zipfile.ZipFile(archive) as pack:
                        facts["program_is_there"] = build.program in pack.namelist()
            found["files"][name] = facts
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            found["errors"].append(f"{name}: {exc}")
        if on_done:
            on_done(found)
    found["pins"] = pins(found["files"])
    return found


def pins(files: dict[str, Any]) -> dict[str, Any]:
    """The list of fixed versions in the shape of the app's `runtime/browser_pins.json`. `chromium` is the headless shell."""
    shelves = {"shell": ("chromium", CHROMIUM), "full": ("chromium-full", CHROMIUM), "lightpanda": ("lightpanda", LIGHTPANDA)}
    made: dict[str, Any] = {name: {"version": version, "builds": {}} for name, version in shelves.values()}
    for facts in files.values():
        if facts["platform"] in PLATFORMS:
            builds = made[shelves[facts["engine"]][0]]["builds"]
            builds[facts["platform"]] = {key: facts[key] for key in ("url", "size", "sha256", "program")}
    return made
