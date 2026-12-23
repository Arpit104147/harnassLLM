"""Find llama.cpp on this computer, or download the official build."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import tarfile
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field


PROGRAM = "llama-server"
_RELEASES = "https://api.github.com/repos/ggml-org/llama.cpp/releases"
_FLAG_GROUP_RE = re.compile(r"^(-{1,2}[A-Za-z][\w-]*(?:,\s*-{1,2}[A-Za-z][\w-]*)*)")
_VERSION_RE = re.compile(r"version:\s*(\S+)")
_KINDS_RE = re.compile(r"^--spec-type\s+(\S+)", re.MULTILINE)
_GRAPHICS_RE = re.compile(r"\((\d+) MiB, \d+ MiB free\)")
_CHECK_TIMEOUT_S = 15.0
_MAX_DOWNLOAD_BYTES = 400 * 1024 * 1024


class EngineError(RuntimeError):
    """The engine cannot do what was asked, with a reason for the user."""


class Engine(BaseModel):
    """One copy of llama.cpp and what it understands."""

    path: str
    name: str
    source: Literal["official", "lmstudio", "unsloth", "custom"]
    version: str = ""
    gpu: bool = False
    # Every spelling of a flag, with the name the app uses for it
    flags: dict[str, str] = Field(default_factory=dict)
    speculation_kinds: list[str] = Field(default_factory=list)
    auto_cache_ram: bool = False
    problem: str = ""

    def knows(self, flag: str) -> bool:
        """Return whether this version has the flag."""
        return flag in self.flags

    def long_name(self, flag: str) -> str:
        """Return the full name of a flag that can also be written short."""
        return self.flags.get(flag, flag)

    def environment(self) -> dict[str, str]:
        """Return the environment to start this engine in."""
        folder = Path(self.path).parent
        libraries = [str(folder)]
        if self.source == "lmstudio":  # it keeps shared libraries beside its engines
            vendor = folder.parent / "vendor"
            libraries += [str(p) for p in sorted(vendor.glob("*")) if p.is_dir()]
        inherited = os.environ.get("LD_LIBRARY_PATH")
        return {
            **os.environ,
            "LD_LIBRARY_PATH": os.pathsep.join([*libraries, *([inherited] if inherited else [])]),
        }


def read_help(text: str) -> tuple[dict[str, str], list[str], bool]:
    """Read flags, ways to guess ahead, and whether the memory cache can size itself."""
    flags: dict[str, str] = {}
    for line in text.splitlines():
        if match := _FLAG_GROUP_RE.match(line):
            names = [n.strip() for n in match[1].split(",")]
            # `-kvo, --kv-offload, -nkvo, --no-kv-offload` share a line but mean opposite things
            on = [i for i, n in enumerate(names) if n.startswith("--") and not n.startswith("--no-")]
            has_off = any(n.startswith("--no-") for n in names)
            cut = on[-1] + 1 if on and has_off else 0 if has_off else len(names)
            for group in (names[:cut], names[cut:]):
                long_names = [n for n in group if n.startswith("--")]
                for name in group:
                    flags[name] = long_names[-1] if long_names else name
    kinds = _KINDS_RE.search(text)
    auto_ram = bool(re.search(r"--cache-ram\s+N\|auto", text))
    return flags, kinds[1].split(",") if kinds else [], auto_ram


async def _output_of(engine: Engine, *arguments: str) -> str:
    process = await asyncio.create_subprocess_exec(
        engine.path,
        *arguments,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=engine.environment(),
    )
    try:
        async with asyncio.timeout(_CHECK_TIMEOUT_S):
            output, _ = await process.communicate()
    except TimeoutError:
        raise EngineError("It did not answer in time.") from None
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return output.decode("utf-8", "replace")


async def graphics_memory(engine: Engine) -> int:
    """Ask an engine how much memory the graphics chip can use, in bytes. Loads no model."""
    if not engine.knows("--list-devices"):
        return 0
    try:
        found = _GRAPHICS_RE.findall(await _output_of(engine, "--list-devices"))
    except (EngineError, OSError):
        return 0
    return max((int(size) for size in found), default=0) * 1024 * 1024


def _candidates(app_dir: Path, custom: list[str], home: Path) -> list[Engine]:
    """List programs that could be an engine, best first."""
    found = [Engine(path=p, name=Path(p).parent.name, source="custom") for p in custom]
    downloaded = app_dir.glob(f"*/{PROGRAM}")
    for path in sorted(downloaded, key=lambda p: [int(n) for n in re.findall(r"\d+", p.parent.name)], reverse=True):
        build = re.search(r"-(b\d+)-", path.parent.name)
        name = f"llama.cpp {build[1]}" if build else "llama.cpp"
        found.append(Engine(path=str(path), name=name, source="official", gpu="vulkan" in path.parent.name))

    def version_of(path: Path) -> list[int]:
        return [int(n) for n in re.findall(r"\d+", path.parent.name.rpartition("-")[2])]

    lm_studio = home / ".lmstudio" / "extensions" / "backends"
    paths = sorted(lm_studio.glob(f"llama.cpp-linux-*/{PROGRAM}"), key=version_of, reverse=True)
    for gpu in (True, False):  # the newest of each kind
        for path in paths:
            if ("vulkan" in path.parent.name or "cuda" in path.parent.name) is gpu:
                version = path.parent.name.rpartition("-")[2]
                found.append(Engine(path=str(path), name=f"LM Studio {version}", source="lmstudio", gpu=gpu))
                break
    unsloth = home / ".unsloth" / "llama.cpp"
    for path in (unsloth / "build" / "bin" / PROGRAM, unsloth / PROGRAM):
        if path.is_file():
            has_gpu = any(path.parent.glob("libggml-vulkan*")) or any(path.parent.glob("libggml-cuda*"))
            found.append(Engine(path=str(path), name="Unsloth Studio", source="unsloth", gpu=has_gpu))
            break
    return found


class EngineRegistry:
    """The engines on this computer. What each one understands is remembered."""

    def __init__(self, data_dir: Path, home: Path | None = None) -> None:
        self.app_dir = data_dir / "engines"
        self._home = home or Path.home()
        self._cache_path = data_dir / "engines.json"
        self.engines: list[Engine] = []

    async def scan(self, custom: list[str]) -> list[Engine]:
        """Look for engines and ask new ones what they understand."""
        remembered = self._read_cache()
        candidates = await asyncio.to_thread(_candidates, self.app_dir, custom, self._home)
        self.engines = await asyncio.gather(*(self._describe(c, remembered) for c in candidates))
        stamps = {e.path: self._stamp(e.path) for e in self.engines}
        self.app_dir.parent.mkdir(parents=True, exist_ok=True)
        self._cache_path.write_text(
            json.dumps({e.path: [stamps[e.path], e.model_dump()] for e in self.engines if not e.problem}),
            encoding="utf-8",
        )
        return self.engines

    def choose(self, path: str = "") -> Engine:
        """Return the wanted engine, or the best one there is."""
        if path:
            engine = next((e for e in self.engines if e.path == path), None)
            if engine is None:
                raise EngineError("The chosen engine is no longer there. Pick another one.")
            if engine.problem:
                raise EngineError(f"The chosen engine does not work: {engine.problem}")
            return engine
        working = [e for e in self.engines if not e.problem]
        if not working:
            raise EngineError("There is no engine yet. Download llama.cpp first.")
        return next((e for e in working if e.gpu), working[0])

    async def _describe(self, engine: Engine, remembered: dict[str, Any]) -> Engine:
        stamp = self._stamp(engine.path)
        known = remembered.get(engine.path)
        if known and known[0] == stamp:
            return engine.model_copy(
                update={k: known[1][k] for k in ("version", "flags", "speculation_kinds", "auto_cache_ram")}
            )
        try:
            if not os.access(engine.path, os.X_OK):
                raise EngineError("The file is missing or is not a program.")
            version, help_text = await asyncio.gather(
                _output_of(engine, "--version"), _output_of(engine, "--help")
            )
            flags, kinds, auto_ram = read_help(help_text)
            if "--ctx-size" not in flags:
                raise EngineError("This is not llama-server from llama.cpp.")
        except (EngineError, OSError) as exc:
            return engine.model_copy(update={"problem": str(exc)})
        found = _VERSION_RE.search(version)
        return engine.model_copy(
            update={
                "version": found[1] if found else "",
                "flags": flags,
                "speculation_kinds": kinds,
                "auto_cache_ram": auto_ram,
            }
        )

    @staticmethod
    def _stamp(path: str) -> list[int]:
        try:
            stat = os.stat(path)
        except OSError:
            return []
        return [stat.st_size, stat.st_mtime_ns]

    def _read_cache(self) -> dict[str, Any]:
        try:
            data = json.loads(self._cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}


class EngineDownload(BaseModel):
    """An official build that can be downloaded."""

    version: str
    file: str
    url: str
    size_bytes: int
    sha256: str


async def find_official_build(client: httpx.AsyncClient, *, gpu: bool = True) -> EngineDownload:
    """Ask GitHub for the newest official build for this computer."""

    async def release(path: str) -> dict[str, Any]:
        response = await client.get(f"{_RELEASES}/{path}", headers={"Accept": "application/vnd.github+json"})
        if response.status_code == 403:
            raise EngineError("GitHub allows only a few requests per hour. Try again later.")
        response.raise_for_status()
        return response.json()

    machine = {"x86_64": "x64", "aarch64": "arm64"}.get(os.uname().machine, os.uname().machine)
    ending = f"-bin-ubuntu-{'vulkan-' if gpu else ''}{machine}.tar.gz"
    try:
        found = await release("latest")
        pointer = next((a for a in found["assets"] if a["name"] == "nightly-tag.txt"), None)
        if pointer and not any(a["name"].endswith(ending) for a in found["assets"]):
            # Stable releases only name the build that holds the programs
            tag = (await client.get(pointer["browser_download_url"], follow_redirects=True)).text.strip()
            if not re.fullmatch(r"b\d+", tag):
                raise EngineError("GitHub sent an unexpected answer.")
            found = await release(f"tags/{tag}")
        asset = next((a for a in found["assets"] if a["name"].endswith(ending)), None)
    except httpx.HTTPError as exc:
        raise EngineError("GitHub cannot be reached. Check the internet connection.") from exc
    except (KeyError, ValueError) as exc:
        raise EngineError("GitHub sent an unexpected answer.") from exc
    digest = str(asset.get("digest") or "") if asset else ""
    if not asset or not digest.startswith("sha256:"):
        raise EngineError("There is no official build for this computer.")
    return EngineDownload(
        version=found["tag_name"],
        file=asset["name"],
        url=asset["browser_download_url"],
        size_bytes=asset["size"],
        sha256=digest.removeprefix("sha256:"),
    )


async def download_engine(
    client: httpx.AsyncClient, build: EngineDownload, app_dir: Path
) -> AsyncIterator[int]:
    """Download, check and unpack an official build. Yields the bytes received so far."""
    app_dir.mkdir(parents=True, exist_ok=True)
    target = app_dir / build.file.removesuffix(".tar.gz")
    with tempfile.TemporaryDirectory(dir=app_dir, prefix=".download-") as temporary:
        archive = Path(temporary) / "engine.tar.gz"
        checksum = hashlib.sha256()
        received = 0
        try:
            async with client.stream("GET", build.url, follow_redirects=True) as response:
                response.raise_for_status()
                with archive.open("wb") as file:
                    async for block in response.aiter_bytes(1024 * 256):
                        received += len(block)
                        if received > _MAX_DOWNLOAD_BYTES:
                            raise EngineError("The download is larger than expected.")
                        checksum.update(block)
                        file.write(block)
                        yield received
        except httpx.HTTPError as exc:
            raise EngineError("The download was interrupted. Try again.") from exc
        if checksum.hexdigest() != build.sha256:
            raise EngineError("The download is damaged, so it was deleted. Try again.")
        unpacked = Path(temporary) / "unpacked"
        await asyncio.to_thread(_unpack, archive, unpacked)
        program = next(unpacked.rglob(PROGRAM), None)
        if program is None:
            raise EngineError("The download does not contain llama-server.")
        shutil.rmtree(target, ignore_errors=True)
        program.parent.rename(target)


def _unpack(archive: Path, target: Path) -> None:
    try:
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(target, filter="data")  # refuses files outside the folder
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise EngineError("The download cannot be unpacked.") from exc
