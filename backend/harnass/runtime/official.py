"""The official builds of llama.cpp: which there are, which fits, and getting them."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ValidationError

from harnass.config import HarnessConfig
from harnass.in_place import put_in_place
from harnass.runtime.engines import (
    BUILD_RE,
    PROGRAM,
    Engine,
    EngineError,
    EngineRegistry,
    build_kind,
    build_runs,
)
from harnass.runtime.hardware import Hardware, detect, machine_name
from harnass.runtime.release_files import Asset, fetch, read_assets


Channel = Literal["stable", "nightly"]
# The largest file of an official build is the CUDA libraries, well under this
_MAX_DOWNLOAD_BYTES = 900 * 1024 * 1024
# A build takes about this many times its download while it is unpacked
_ROOM_FOR_UNPACKING = 4
_SPARE_BYTES = 500 * 1024 * 1024
_LONGEST_LINK = 1024
_KEEP_ANSWER_S = 24 * 3600
_ASK_AGAIN_AFTER_FAILURE_S = 3600
_BUILD_TAG_RE = re.compile(r"b\d+")
_ORDER = ("cpu", "metal", "vulkan", "cuda", "rocm")
_ABOUT = {
    "cpu": "Runs on the processor alone. Works on every computer.",
    "metal": "Uses Apple's Metal graphics chip and unified memory.",
    "vulkan": "Uses the graphics chip: Intel, AMD or NVIDIA.",
    "cuda": "For NVIDIA graphics chips.",
    "rocm": "For AMD graphics chips, with AMD's compute driver.",
}
_TITLES = {"cpu": "Processor only", "metal": "Metal", "vulkan": "Vulkan", "cuda": "CUDA", "rocm": "ROCm"}


# ---------------------------------------------------------------- what GitHub offers


class Build(BaseModel):
    """One official build: usually one file, two for CUDA."""

    id: str  # cpu, vulkan, rocm, or cuda with its main version, such as cuda-13
    kind: str
    runs: str = ""  # the CUDA or ROCm version it was made for
    version: str  # the build, such as b13368
    files: list[Asset]

    @property
    def size_bytes(self) -> int:
        return sum(asset.size_bytes for asset in self.files)


class Release(BaseModel):
    """The newest builds of one channel."""

    version: str = ""  # of a stable release, such as 1.2.0
    build: str
    date: str = ""
    builds: list[Build]


def row_of(kind: str, runs: str) -> str:
    """Return which row of the list a build belongs to: updates stay within a row."""
    return f"{kind}-{runs.split('.')[0]}" if kind == "cuda" and runs else kind


def _strip_archive_ext(name: str) -> str:
    return name.removesuffix(".tar.gz").removesuffix(".zip")


def read_builds(assets: list[dict[str, Any]], machine: str, *, platform: str | None = None) -> list[Build]:
    """Pick the builds for this kind of computer out of the files of a release."""
    active = sys.platform if platform is None else platform
    is_mac = active == "darwin"
    is_win = active == "win32"
    ext = ".zip" if is_win else ".tar.gz"
    files = read_assets(assets)
    builds = []
    for name, asset in files.items():
        if not name.endswith(ext):
            continue
        match = BUILD_RE.fullmatch(name.removesuffix(ext))
        if not match or match["machine"] != machine:
            continue
        if bool(match["macos"]) != is_mac or bool(match["win"]) != is_win:
            continue
        kind = build_kind(match)
        runs = build_runs(match)
        parts = [asset]
        if kind == "cuda":
            # Windows upstream omits the build tag in cudart-llama-bin-win-cuda-<ver>-<arch>.zip
            libraries = files.get(f"cudart-{name}") or (
                files.get(f"cudart-llama-bin-win-cuda-{runs}-{machine}.zip") if is_win else None
            )
            if libraries is None:
                continue  # it would not start without them
            parts.append(libraries)
        builds.append(
            Build(id=row_of(kind, runs), kind=kind, runs=runs, version=match["build"], files=parts)
        )
    builds.sort(key=lambda b: (_ORDER.index(b.kind), _version(b.runs)))
    return list({b.id: b for b in builds}.values())  # of one CUDA line the newest


async def find_release(client: httpx.AsyncClient, url: str, channel: Channel) -> Release:
    """Ask GitHub for the newest builds: of the stable release, or the newest there are."""
    machine = machine_name()
    if sys.platform == "darwin" and machine != "arm64":
        raise EngineError(
            "Official llama.cpp macOS builds are currently Apple Silicon (arm64) only. "
            "You can point to your own llama-server or connect LM Studio."
        )

    async def ask(address: str) -> Any:
        response = await client.get(address, headers={"Accept": "application/vnd.github+json"})
        if response.status_code == 403:
            raise EngineError("GitHub allows only a few requests per hour. Try again later.")
        response.raise_for_status()
        return response.json()

    try:
        if channel == "nightly":
            recent = [r for r in await ask(f"{url}?per_page=15") if _BUILD_TAG_RE.fullmatch(r["tag_name"])]
            for found in sorted(recent, key=lambda r: _number(r["tag_name"]), reverse=True):
                builds = read_builds(found["assets"], machine)
                if any(b.kind in ("cpu", "metal") for b in builds):  # its files are all there
                    return _release(found, "", builds)
        else:
            latest = found = await ask(f"{url}/latest")
            builds = read_builds(found["assets"], machine)
            pointer = next((a for a in found["assets"] if a["name"] == "nightly-tag.txt"), None)
            if pointer and not builds:
                # Stable releases only name the build that holds the programs
                answer = await client.get(pointer["browser_download_url"], follow_redirects=True)
                tag = answer.raise_for_status().text.strip()
                if not _BUILD_TAG_RE.fullmatch(tag):
                    raise EngineError("GitHub sent an unexpected answer.")
                found = await ask(f"{url}/tags/{tag}")
                builds = read_builds(found["assets"], machine)
            if builds:
                version = latest["tag_name"]
                named = "" if _BUILD_TAG_RE.fullmatch(version) else version.removeprefix("v")
                return _release(latest, named, builds)
    except httpx.HTTPError as exc:
        raise EngineError("GitHub cannot be reached. Check the internet connection.") from exc
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise EngineError("GitHub sent an unexpected answer.") from exc
    raise EngineError("There is no official build for this computer.")


def _release(found: dict[str, Any], version: str, builds: list[Build]) -> Release:
    date = str(found.get("published_at") or "")[:10]
    return Release(version=version, build=builds[0].version, date=date, builds=builds)


def _number(build: str) -> int:
    return int(build[1:]) if _BUILD_TAG_RE.fullmatch(build) else 0


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", text))


class Answer(BaseModel):
    """What GitHub said last about one channel."""

    checked: float = 0  # when it last answered
    tried: float = 0  # when it was last asked
    problem: str = ""
    release: Release | None = None


class Answers:
    """GitHub allows 60 questions an hour, so its answers are kept for a day."""

    def __init__(
        self,
        path: Path,
        url: str,
        *,
        find: Callable[[httpx.AsyncClient, str, Channel], Awaitable[Release]] | None = None,
    ) -> None:
        self._path = path
        self._url = url
        self._find = find or find_release

    def read(self, channel: Channel) -> Answer:
        try:
            return Answer.model_validate_json((self._path / f"releases-{channel}.json").read_bytes())
        except (OSError, ValidationError):
            return Answer()

    async def get(self, client: httpx.AsyncClient, channel: Channel, *, refresh: bool = False) -> Answer:
        answer = self.read(channel)
        keep = _ASK_AGAIN_AFTER_FAILURE_S if answer.problem else _KEEP_ANSWER_S
        if not refresh and answer.tried and 0 <= time.time() - answer.tried < keep:
            return answer
        answer.tried = time.time()
        try:
            answer.release = await self._find(client, self._url, channel)
            answer.checked, answer.problem = answer.tried, ""
        except EngineError as exc:
            answer.problem = str(exc)
        self._path.mkdir(parents=True, exist_ok=True)
        (self._path / f"releases-{channel}.json").write_text(answer.model_dump_json(), encoding="utf-8")
        return answer


# ---------------------------------------------------------------- what fits


def why_not(hardware: Hardware, kind: str, runs: str) -> str:
    """Say why a build cannot be used on this computer. Empty when it can."""
    if kind == "metal":
        return "" if hardware.metal else "Needs an Apple Silicon Mac with Metal."
    if kind == "vulkan":
        if not hardware.chips:
            return "Needs a graphics chip."
        return "" if hardware.vulkan else "Vulkan is not set up on this computer."
    if kind == "cuda":
        if not hardware.has("nvidia"):
            return "Needs an NVIDIA graphics chip."
        if not hardware.cuda:
            return "The NVIDIA driver was not found."
        if _version(hardware.cuda) < _version(runs):
            return f"Your NVIDIA driver runs up to CUDA {hardware.cuda}. Update it for this one."
    if kind == "rocm" and not hardware.rocm:
        return "Needs an AMD graphics chip with its compute driver."
    return ""


def recommend(hardware: Hardware, builds: list[Build]) -> tuple[str, str]:
    """Return which build suits this computer best, and why."""
    if not why_not(hardware, "metal", ""):
        return "metal", "Recommended: Metal, which uses your Apple Silicon graphics chip."
    fitting = [b for b in builds if b.kind == "cuda" and not why_not(hardware, "cuda", b.runs)]
    if fitting:
        best = max(fitting, key=lambda b: _version(b.runs))
        return best.id, f"Recommended: CUDA {best.runs}. Your NVIDIA driver can run it."
    if not why_not(hardware, "vulkan", ""):
        return "vulkan", "Recommended: Vulkan, which uses your graphics chip."
    if hardware.chips:
        return "cpu", "Recommended: processor only, until the graphics chip is set up."
    return "cpu", "Recommended: processor only, as there is no graphics chip to use."


def hint_for(hardware: Hardware) -> str:
    """Say what to install when a graphics chip cannot be used yet."""
    if hardware.metal or hardware.vulkan or not hardware.chips:
        return ""
    if hardware.has("intel") or hardware.has("amd"):
        if sys.platform == "darwin":
            return ""
        if sys.platform == "win32":
            return "To use the graphics chip, update your graphics driver."
        return "To use the graphics chip, install mesa-vulkan-drivers (on Ubuntu)."
    return "" if hardware.cuda else "To use the graphics chip, install NVIDIA's driver."


# ---------------------------------------------------------------- getting a build


async def download_build(client: httpx.AsyncClient, build: Build, app_dir: Path) -> AsyncIterator[int]:
    """Download, check and unpack a build. Yields the bytes received so far, over all its files."""
    app_dir.mkdir(parents=True, exist_ok=True)
    for left_over in app_dir.glob(".download-*"):  # of a download the computer was switched off in
        shutil.rmtree(left_over, ignore_errors=True)
    if any(asset.size_bytes > _MAX_DOWNLOAD_BYTES for asset in build.files):
        raise EngineError("The download is larger than expected.")
    needed = build.size_bytes * _ROOM_FOR_UNPACKING + _SPARE_BYTES
    if shutil.disk_usage(app_dir).free < needed:
        raise EngineError(f"There is not enough free disk space. It needs about {needed / 1e9:.1f} GB.")
    target = app_dir / _strip_archive_ext(build.files[0].file)
    with tempfile.TemporaryDirectory(dir=app_dir, prefix=".download-") as temporary:
        received = 0
        unpacked: list[Path] = []
        for index, asset in enumerate(build.files):
            suffix = ".zip" if asset.file.endswith(".zip") else ".tar.gz"
            archive = Path(temporary) / f"{index}{suffix}"
            async for size in fetch(client, asset, archive, at_most=_MAX_DOWNLOAD_BYTES):
                yield received + size
            received += archive.stat().st_size
            unpacked.append(Path(temporary) / f"unpacked-{index}")
            await asyncio.to_thread(unpack, archive, unpacked[-1])
            archive.unlink()
        program = next(unpacked[0].rglob(PROGRAM), None)
        if program is None:
            raise EngineError("The download does not contain llama-server.")
        for libraries in unpacked[1:]:  # they go beside the program
            for path in sorted(libraries.rglob("*")):
                if path.is_symlink() or path.is_file():
                    path.replace(program.parent / path.name)
        shutil.rmtree(target, ignore_errors=True)
        put_in_place(program.parent, target)


def unpack(archive: Path, target: Path, *, links: bool = False) -> None:
    """Unpack a downloaded .zip or .tar.gz, and refuse files that would land outside the folder.

    A .zip with links is refused too, unless the caller knows that they belong there, as in an app for macOS.
    """
    try:
        if archive.suffix == ".zip":
            target.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(archive, "r") as zf:
                _unpack_zip(zf, target.resolve(), links=links)
        else:
            with tarfile.open(archive, "r:gz") as tar:
                tar.extractall(target, filter="data")  # refuses files outside the folder
    except (tarfile.TarError, zipfile.BadZipFile, OSError, EOFError, ValueError) as exc:
        raise EngineError("The download cannot be unpacked.") from exc


def _unpack_zip(zf: zipfile.ZipFile, root: Path, *, links: bool) -> None:
    files, found = [], []
    for info in zf.infolist():
        is_link = stat.S_ISLNK(info.external_attr >> 16)
        if (is_link and not links) or not (root / info.filename).resolve().is_relative_to(root):
            raise EngineError("The download cannot be unpacked.")
        (found if is_link else files).append(info)
    for info in files:
        path = Path(zf.extract(info, root))
        # Python leaves out which files may run. That mark is all that is taken over from the archive
        if (may_run := info.external_attr >> 16 & 0o111) and path.is_file():
            path.chmod(stat.S_IMODE(path.stat().st_mode) | may_run)
    _make_links(zf, found, root)


def _make_links(zf: zipfile.ZipFile, found: list[zipfile.ZipInfo], root: Path) -> None:
    """Make the links of an archive when all its files are there, so that nothing is written through one."""
    made: list[Path] = []
    try:
        for info in found:
            place = root / info.filename
            goal = zf.read(info).decode() if info.file_size <= _LONGEST_LINK else ""
            # Where it is, seen through the links made before, and where it says that it leads
            inside = os.path.realpath(place.parent), os.path.normpath(place.parent / goal)
            if not goal or os.path.isabs(goal) or not all(Path(p).is_relative_to(root) for p in inside):
                raise EngineError("The download cannot be unpacked.")
            place.parent.mkdir(parents=True, exist_ok=True)
            place.symlink_to(goal)
            made.append(place)
        if not all(Path(os.path.realpath(place)).is_relative_to(root) for place in made):  # one link through another
            raise EngineError("The download cannot be unpacked.")
    except BaseException:
        for place in reversed(made):
            place.unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------- what the page shows


class OfficialRow(BaseModel):
    """One official build as the list shows it."""

    id: str
    name: str
    about: str
    size_bytes: int = 0  # of everything that would be downloaded, zero when not known
    why_not: str = ""  # empty when it fits this computer
    recommended: bool = False
    installed: str = ""  # the build that is here, such as b13368
    previous: str = ""  # an older one that can be gone back to
    update: bool = False


class OfficialOverview(BaseModel):
    """The official builds, and what this computer can run."""

    hardware: str
    reason: str
    hint: str = ""
    channel: Channel
    version: str = ""
    build: str = ""
    date: str = ""
    checked: float = 0  # seconds since 1970, zero when GitHub never answered
    problem: str = ""
    auto_problem: str = ""
    updates: bool = False
    builds: list[OfficialRow]


class OfficialEngines:
    """The builds of llama.cpp that the app downloads into its own folder."""

    def __init__(
        self,
        config: HarnessConfig,
        registry: EngineRegistry,
        data_dir: Path,
        *,
        running: Callable[[], str],
        chosen_by_models: Callable[[], dict[str, list[str]]],
    ) -> None:
        self._config = config
        self._registry = registry
        self._running = running
        self._chosen_by_models = chosen_by_models
        self._hardware: Hardware | None = None
        self.answers = Answers(data_dir, config.releases_url)
        self.auto_problem = ""

    async def hardware(self, *, again: bool = False) -> Hardware:
        if self._hardware is None or again:
            self._hardware = await asyncio.to_thread(detect)
        return self._hardware

    def installed(self) -> dict[str, list[Engine]]:
        """Return the downloaded engines of each row, the newest first."""
        rows: dict[str, list[Engine]] = {}
        for engine in self._registry.engines:
            path = Path(engine.path).parent
            match = BUILD_RE.fullmatch(path.name)
            if engine.source == "official" and match and path.parent == self._registry.app_dir:
                rows.setdefault(row_of(engine.kind, build_runs(match)), []).append(engine)
        return rows

    def in_use(self) -> Engine | None:
        """Return the engine that models without one of their own are loaded with."""
        try:
            return self._registry.choose(self._config.default_engine)
        except EngineError:
            return None

    async def overview(self, client: httpx.AsyncClient, *, refresh: bool = False) -> OfficialOverview:
        hardware = await self.hardware(again=refresh)
        answer = await self.answers.get(client, self._config.engine_channel, refresh=refresh)
        release = answer.release
        builds = {b.id: b for b in release.builds} if release else {}
        installed = self.installed()
        recommended, reason = recommend(hardware, list(builds.values()))
        fallback = {"metal"} if hardware.metal else {"cpu", "vulkan"}
        ids = sorted(
            {*builds, *installed} | (fallback if release is None else set()),
            key=lambda i: (_ORDER.index(i.split("-")[0]), _version(i)),
        )
        used = self.in_use()
        rows = []
        for row_id in ids:
            build = builds.get(row_id)
            here = installed.get(row_id, [])
            # The one in use speaks for its row, else the newest
            current = next((e for e in here if used and e.path == used.path), here[0] if here else None)
            older = [e for e in here if current and _number(e.release) < _number(current.release)]
            kind = row_id.split("-")[0]
            runs = build.runs if build else _runs(here[0]) if here else ""
            newest = build.version if build else ""
            rows.append(
                OfficialRow(
                    id=row_id,
                    name=f"{_TITLES[kind]} {runs}" if kind == "cuda" else _TITLES[kind],
                    about=_ABOUT[kind],
                    size_bytes=build.size_bytes if build else 0,
                    why_not=why_not(hardware, kind, runs),
                    recommended=row_id == recommended,
                    installed=current.release if current else "",
                    previous=older[0].release if older else "",
                    update=bool(current) and _number(newest) > _number(current.release),
                )
            )
        return OfficialOverview(
            hardware=hardware.summary(),
            reason=reason,
            hint=hint_for(hardware),
            channel=self._config.engine_channel,
            version=release.version if release else "",
            build=release.build if release else "",
            date=release.date if release else "",
            checked=answer.checked,
            problem=answer.problem,
            auto_problem=self.auto_problem,
            updates=any(row.update for row in rows),
            builds=rows,
        )

    async def pick(self, client: httpx.AsyncClient, row_id: str = "") -> Build:
        """Return the build to download: the wanted one, else the recommended one."""
        hardware = await self.hardware()
        answer = await self.answers.get(client, self._config.engine_channel)
        if answer.release is None:  # asked for by the user, so try again right away
            answer = await self.answers.get(client, self._config.engine_channel, refresh=True)
        if answer.release is None:
            raise EngineError(answer.problem)
        row_id = row_id or recommend(hardware, answer.release.builds)[0]
        build = next((b for b in answer.release.builds if b.id == row_id), None)
        if build is None:
            raise EngineError("There is no official build for this computer.")
        if reason := why_not(hardware, build.kind, build.runs):
            raise EngineError(reason)
        return build

    async def install(
        self,
        client: httpx.AsyncClient,
        build: Build,
        progress: Callable[[int], None],
        *,
        asked: bool,
    ) -> None:
        """Get a build and use it. `asked` is false when the app updates by itself."""
        before = self.in_use()
        here = self.installed().get(build.id, [])
        new = next((e for e in here if e.release == build.version and not e.problem), None)
        if new is None:
            async for received in download_build(client, build, self._registry.app_dir):
                progress(received)
            await self._rescan()
            folder = _strip_archive_ext(build.files[0].file)
            new = next(e for e in self.installed()[build.id] if Path(e.path).parent.name == folder)
            if new.problem:
                raise EngineError(f"It was downloaded, but it does not run: {new.problem}")
        replaced = before is not None and any(e.path == before.path for e in here)
        # A choice of "the best one" stays when the app updates by itself
        if asked or (replaced and self._config.default_engine):
            self._use(new.path)
        others = [e for e in here if _number(e.release) < _number(build.version)]
        if others:
            keep = before.path if replaced and before else others[0].path
            self._delete([e for e in others if e.path != keep], spare_chosen=True)
            await self._rescan()

    async def update_for_auto(self, client: httpx.AsyncClient) -> Build | None:
        """Return a newer build of the official engine in use, if it may be replaced now."""
        used = self.in_use()
        row = next((r for r, here in self.installed().items() if used and any(e.path == used.path for e in here)), "")
        if not used or not row or self._running() == used.path:
            return None
        answer = await self.answers.get(client, self._config.engine_channel)
        if answer.problem:
            self.auto_problem = f"Updating by itself did not work: {answer.problem}"
            return None
        self.auto_problem = ""
        build = next((b for b in answer.release.builds if b.id == row), None) if answer.release else None
        # One that is here already but not in use was left on purpose
        newest = _number(self.installed()[row][0].release)
        return build if build and _number(build.version) > newest else None

    async def go_back(self, row_id: str) -> None:
        """Use the version before the current one of this row."""
        here = self.installed().get(row_id, [])
        used = self.in_use()
        current = next((e for e in here if used and e.path == used.path), here[0] if here else None)
        older = [e for e in here if current and _number(e.release) < _number(current.release)]
        if not older:
            raise EngineError("There is no earlier version to go back to.")
        self._use(older[0].path)

    async def remove(self, row_id: str) -> None:
        """Delete all downloaded versions of a row."""
        here = self.installed().get(row_id, [])
        if not here:
            raise EngineError("It is not on this computer.")
        if any(e.path == self._running() for e in here):
            raise EngineError("It is running. Unload the model first.")
        chosen = self._chosen_by_models()
        if models := sorted({m for e in here for m in chosen.get(e.path, [])}):
            raise EngineError(f"{', '.join(models)} is set to use it. Change that in the model's settings first.")
        if any(e.path == self._config.default_engine for e in here):
            self._use("")
        self._delete(here)
        await self._rescan()

    def _delete(self, engines: list[Engine], *, spare_chosen: bool = False) -> None:
        kept = {self._running(), *(self._chosen_by_models() if spare_chosen else ())}
        for engine in engines:
            folder = Path(engine.path).parent
            # Only ever the app's own folder, never that of another program
            if engine.path not in kept and folder.parent == self._registry.app_dir and not folder.is_symlink():
                shutil.rmtree(folder, ignore_errors=True)

    def _use(self, path: str) -> None:
        self._config.default_engine = path
        self._config.save_user_settings()

    async def _rescan(self) -> None:
        await self._registry.scan(self._config.custom_engines)


def _runs(engine: Engine) -> str:
    match = BUILD_RE.fullmatch(Path(engine.path).parent.name)
    return build_runs(match) if match else ""
