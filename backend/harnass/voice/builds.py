"""The engines for speaking and listening: their official builds, updates, and a program of the user's own.

They work like the builds of llama.cpp on the Engine page: the app asks GitHub which there are, says
which one suits this computer, downloads it with its checksum, and keeps the version before.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import sys
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from harnass.config import HarnessConfig
from harnass.in_place import put_in_place
from harnass.runtime.engines import Engine, EngineError
from harnass.runtime.hardware import Hardware, machine_name
from harnass.runtime.official import Answers, Build, Channel, OfficialRow, Release, unpack, why_not
from harnass.runtime.release_files import fetch, read_assets
from harnass.voice.catalog import EngineName


_AT_MOST = 400 * 1024 * 1024
_ROOM = 4  # an unpacked build takes about this many times its download
_KINDS = ("vulkan", "metal", "cpu")
_TITLES = {"cpu": "Processor only", "metal": "Metal", "vulkan": "Vulkan"}
_FOLDER_RE = re.compile(r"(?P<kind>cpu|vulkan|metal)-(?P<version>[\w.-]+)")


class _About(BaseModel):
    """What is different between the two engines."""

    repo: str
    program: str
    does: str
    files: re.Pattern[str]
    about: dict[str, str]

    model_config = {"arbitrary_types_allowed": True}


_AUDIO_RE = re.compile(
    r"audio-(?P<version>v[\d.]+(?:-[a-z]+)?)-bin-(?P<system>ubuntu|macos|windows)-(?P<machine>x64|arm64)"
    r"-(?P<kind>cpu|vulkan|metal)(?P<portable>-portable)?\.(?:tar\.gz|zip)"
)
_WHISPER_RE = re.compile(r"whisper-bin-(?:(?P<system>ubuntu|win-cpu)-)?(?P<machine>x64|arm64)\.(?:tar\.gz|zip)")
ENGINES: dict[EngineName, _About] = {
    "audio.cpp": _About(
        repo="0xShug0/audio.cpp",
        program="audiocpp_server",
        does="Speaks and listens",
        files=_AUDIO_RE,
        about={
            "vulkan": "Uses the graphics chip. About twice as fast as the processor on a laptop.",
            "metal": "Uses Apple's Metal graphics chip.",
            "cpu": "Runs on the processor alone. Works on every computer.",
        },
    ),
    "whisper.cpp": _About(
        repo="ggml-org/whisper.cpp",
        program="whisper-server",
        does="Listens, in 99 languages",
        files=_WHISPER_RE,
        about={"cpu": "Runs on the processor alone. Its makers offer no build that uses the graphics chip."},
    ),
}


class VoiceEngine(BaseModel):
    """One engine as the page shows it."""

    name: EngineName
    does: str
    page: str
    version: str = ""  # the newest there is
    problem: str = ""  # why GitHub could not be asked
    checked: float = 0
    own: str = ""  # a program that the user chose
    own_problem: str = ""
    ready: bool = False
    update: bool = False
    builds: list[OfficialRow]


def numbers(version: str) -> tuple[int, ...]:
    """Order versions: v0.9.10 is newer than v0.9.9, and newer than its own preview."""
    return (*(int(n) for n in re.findall(r"\d+", version)), 0 if "-" in version else 1)


def read_builds(name: EngineName, assets: list[dict[str, Any]], tag: str, *, machine: str, platform: str) -> list[Build]:
    """Pick the builds for this kind of computer out of the files of a release."""
    system = {"win32": "windows", "darwin": "macos"}.get(platform, "ubuntu")
    found: dict[str, tuple[bool, Build]] = {}
    for file, asset in read_assets(assets).items():
        match = ENGINES[name].files.fullmatch(file)
        if match is None or match["machine"] != machine:
            continue
        if name == "whisper.cpp":  # its files for Windows on Intel name no system
            here, kind, portable = {None: "windows", "win-cpu": "windows"}.get(match["system"], "ubuntu"), "cpu", False
        else:
            here, kind, portable = match["system"], match["kind"], bool(match["portable"])
        if here != system or (kind in found and found[kind][0]):
            continue  # a portable one runs on more computers, so it wins
        found[kind] = (portable, Build(id=kind, kind=kind, version=tag, files=[asset]))
    return [found[kind][1] for kind in _KINDS if kind in found]


class VoiceEngines:
    """The programs for speaking and listening that the app downloads into its own folder."""

    def __init__(self, config: HarnessConfig, hardware: Callable[[], Awaitable[Hardware]]) -> None:
        self._config = config
        self._hardware = hardware
        self._folder = config.voice_dir / "engines"
        self._answers: dict[EngineName, Answers] = {}
        for name in ENGINES:
            url = f"{config.voice_releases_url}/{ENGINES[name].repo}/releases"
            self._answers[name] = Answers(self._folder / name, url, find=self._finder(name))

    def _finder(self, name: EngineName) -> Callable[[httpx.AsyncClient, str, Channel], Awaitable[Release]]:
        async def find(client: httpx.AsyncClient, url: str, channel: Channel) -> Release:
            """The newest release that has a build for this computer. Previews only count as "newest build"."""
            try:
                response = await client.get(f"{url}?per_page=12", headers={"Accept": "application/vnd.github+json"})
                if response.status_code == 403:
                    raise EngineError("GitHub allows only a few requests per hour. Try again later.")
                releases = response.raise_for_status().json()
                for one in sorted(releases, key=lambda r: numbers(r["tag_name"]), reverse=True):
                    tag = one["tag_name"]
                    # whisper.cpp publishes its programs as "b5907" beside the version they belong to
                    preview = "-" in tag or (one.get("prerelease") and not re.fullmatch(r"b\d+", tag))
                    if channel == "stable" and preview:
                        continue
                    builds = read_builds(name, one["assets"], tag, machine=machine_name(), platform=sys.platform)
                    if builds:
                        return Release(build=tag, date=str(one.get("published_at") or "")[:10], builds=builds)
            except httpx.HTTPError as exc:
                raise EngineError("GitHub cannot be reached. Check the internet connection.") from exc
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise EngineError("GitHub sent an unexpected answer.") from exc
            raise EngineError("There is no official build for this computer.")

        return find

    # ------------------------------------------------------------ what is here

    def installed(self, name: EngineName) -> dict[str, list[tuple[str, Path]]]:
        """Return the downloaded versions of each kind with their program, the newest first."""
        rows: dict[str, list[tuple[str, Path]]] = {}
        for folder in (self._folder / name).glob("*-*"):
            match = _FOLDER_RE.fullmatch(folder.name)
            program = folder / _file(ENGINES[name].program)
            if match and program.is_file():
                rows.setdefault(match["kind"], []).append((match["version"], program))
        for versions in rows.values():
            versions.sort(key=lambda v: numbers(v[0]), reverse=True)
        return rows

    def program(self, name: EngineName) -> Engine | None:
        """The program to start: the user's own one, else the best of those that are here."""
        if own := self._config.voice_programs.get(name):
            return None if _wrong(name, own) else Engine(path=own, name=name, source="custom", kind="")
        here = self.installed(name)
        kind = next((k for k in _KINDS if k in here), "")
        if not kind:
            return None
        version, path = here[kind][0]
        return Engine(path=str(path), name=name, source="official", kind=kind, release=version, gpu=kind != "cpu")

    async def overview(self, client: httpx.AsyncClient, *, refresh: bool = False) -> list[VoiceEngine]:
        hardware = await self._hardware()
        answers = await asyncio.gather(
            *(a.get(client, self._config.engine_channel, refresh=refresh) for a in self._answers.values())
        )
        out = []
        for name, answer in zip(self._answers, answers, strict=True):
            release, here, about = answer.release, self.installed(name), ENGINES[name]
            builds = {b.kind: b for b in release.builds} if release else {}
            best = next((k for k in _KINDS if k in builds and not why_not(hardware, k, "")), "")
            rows = []
            for kind in (k for k in _KINDS if k in builds or k in here):
                build, versions = builds.get(kind), [v for v, _ in here.get(kind, [])]
                rows.append(
                    OfficialRow(
                        id=kind,
                        name=_TITLES[kind],
                        about=about.about.get(kind, ""),
                        size_bytes=build.size_bytes if build else 0,
                        why_not=why_not(hardware, kind, ""),
                        recommended=kind == best,
                        installed=versions[0] if versions else "",
                        previous=versions[1] if len(versions) > 1 else "",
                        update=bool(build and versions) and numbers(build.version) > numbers(versions[0]),
                    )
                )
            own = self._config.voice_programs.get(name, "")
            out.append(
                VoiceEngine(
                    name=name, does=about.does, page=f"https://github.com/{about.repo}",
                    version=release.build if release else "", problem=answer.problem, checked=answer.checked,
                    own=own, own_problem=_wrong(name, own) if own else "", ready=self.program(name) is not None,
                    update=any(r.update for r in rows), builds=rows,
                )
            )  # fmt: skip
        return out

    # ------------------------------------------------------------ getting and changing them

    async def pick(self, client: httpx.AsyncClient, name: EngineName, kind: str = "") -> Build:
        """Return the build to download: the wanted one, else the one that suits this computer best."""
        hardware = await self._hardware()
        answer = await self._answers[name].get(client, self._config.engine_channel)
        if answer.release is None:  # asked for by the user, so try again right away
            answer = await self._answers[name].get(client, self._config.engine_channel, refresh=True)
        if answer.release is None:
            raise EngineError(answer.problem)
        fitting = [b for b in answer.release.builds if not why_not(hardware, b.kind, "")]
        build = next((b for b in fitting if b.kind == kind or not kind), None)
        if build is None:
            raise EngineError("This build does not run on this computer." if kind else "There is no build for this computer.")
        return build

    async def install(self, client: httpx.AsyncClient, name: EngineName, build: Build, progress: Callable[[int], None]) -> None:
        """Download, check, unpack and try a build. The version before stays, older ones go."""
        target = self._folder / name / f"{build.kind}-{build.version}"
        asset = build.files[0]
        await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
        for left_over in target.parent.glob(".download-*"):  # of a download the computer was switched off in
            shutil.rmtree(left_over, ignore_errors=True)
        if shutil.disk_usage(target.parent).free < asset.size_bytes * _ROOM:
            raise EngineError(f"There is not enough free disk space. It needs about {asset.size_bytes * _ROOM / 1e6:.0f} MB.")
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".download-") as temporary:
            archive = Path(temporary) / ("a.zip" if asset.file.endswith(".zip") else "a.tar.gz")
            async for received in fetch(client, asset, archive, at_most=_AT_MOST):
                progress(received)
            await asyncio.to_thread(unpack, archive, Path(temporary) / "new")
            program = next((Path(temporary) / "new").rglob(_file(ENGINES[name].program)), None)
            if program is None:
                raise EngineError(f"The download does not contain {ENGINES[name].program}.")
            if reason := await _does_not_run(program):
                raise EngineError(f"It was downloaded, but it does not run on this computer: {reason}")
            shutil.rmtree(target, ignore_errors=True)
            put_in_place(program.parent, target)
        for _, old in self.installed(name).get(build.kind, [])[2:]:
            shutil.rmtree(old.parent, ignore_errors=True)

    def go_back(self, name: EngineName, kind: str) -> None:
        """Delete the newest version of a kind, so that the one before is used again."""
        versions = self.installed(name).get(kind, [])
        if len(versions) < 2:
            raise EngineError("There is no earlier version to go back to.")
        _delete(versions[:1])

    def remove(self, name: EngineName, kind: str) -> None:
        """Delete all downloaded versions of a kind."""
        versions = self.installed(name).get(kind, [])
        if not versions:
            raise EngineError("It is not on this computer.")
        _delete(versions)


def _delete(versions: list[tuple[str, Path]]) -> None:
    for _, program in versions:
        shutil.rmtree(program.parent, ignore_errors=True)


def _file(program: str) -> str:
    return f"{program}.exe" if sys.platform == "win32" else program


def _wrong(name: EngineName, path: str) -> str:
    """Say why a program of the user cannot be the engine. Empty when it can."""
    file = Path(path)
    if not file.is_file():
        return "This file does not exist."
    if ENGINES[name].program not in file.name:
        return f"This is not {ENGINES[name].program}."
    return ""


async def _does_not_run(program: Path) -> str:
    """Start the program once, only for its help, and return what is wrong with it."""
    engine = Engine(path=str(program), name=program.name, source="official")
    try:
        process = await asyncio.create_subprocess_exec(
            str(program), "--help", stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, env=engine.environment(),
        )  # fmt: skip
    except OSError as exc:
        return exc.strerror or str(exc)
    try:
        said, _ = await asyncio.wait_for(process.communicate(), 20)
    except TimeoutError:
        process.kill()
        return "it did not answer"
    text = said.decode("utf-8", "replace")
    return "" if "--port" in text else (text.strip().splitlines() or ["it gave no answer"])[-1][:200]
