"""Find llama.cpp on this computer, or download the official build."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field


PROGRAM = "llama-server.exe" if sys.platform == "win32" else "llama-server"
_FLAG_GROUP_RE = re.compile(r"^(-{1,2}[A-Za-z][\w-]*(?:,\s*-{1,2}[A-Za-z][\w-]*)*)")
_VERSION_RE = re.compile(r"version:\s*(\S+)")
_KINDS_RE = re.compile(r"^--spec-type\s+(\S+)", re.MULTILINE)
_GRAPHICS_RE = re.compile(r"\((\d+) MiB, \d+ MiB free\)")
_CHECK_TIMEOUT_S = 15.0
_GPU_KINDS = ("vulkan", "cuda", "rocm", "metal")
KIND_NAMES = {
    "cpu": "processor only",
    "vulkan": "Vulkan",
    "cuda": "CUDA",
    "rocm": "ROCm",
    "metal": "Metal",
    "": "",
}
# The names of the official files, e.g. llama-b7-bin-ubuntu-cuda-13.5-x64.tar.gz,
# llama-b13368-bin-macos-arm64.tar.gz, llama-b13368-bin-win-vulkan-x64.zip
BUILD_RE = re.compile(
    r"llama-(?P<build>b\d+)-bin-"
    r"(?:"
    r"ubuntu-(?:(?P<vulkan>vulkan)-|(?P<kind>cuda|rocm)-(?P<runs>\d+\.\d+)-)"
    r"|ubuntu-"
    r"|(?P<macos>macos)-"
    r"|(?P<win>win)-(?:(?P<win_cpu>cpu)|(?P<win_vulkan>vulkan)|(?P<win_kind>cuda|rocm)-(?P<win_runs>\d+\.\d+))-"
    r")(?P<machine>x64|arm64)"
)


def build_kind(match: re.Match[str]) -> str:
    """Return the backend kind named by a matched official build folder or file."""
    if match["macos"]:
        return "metal" if match["machine"] == "arm64" else "cpu"
    if match["win"]:
        return "vulkan" if match["win_vulkan"] else match["win_kind"] or "cpu"
    return "vulkan" if match["vulkan"] else match["kind"] or "cpu"


def build_runs(match: re.Match[str]) -> str:
    """Return the CUDA/ROCm version named by a matched official build folder or file."""
    return match["runs"] or match["win_runs"] or ""


class EngineError(RuntimeError):
    """The engine cannot do what was asked, with a reason for the user."""


class Engine(BaseModel):
    """One copy of llama.cpp and what it understands."""

    path: str
    name: str
    source: Literal["official", "lmstudio", "unsloth", "custom"]
    version: str = ""
    # What it runs models with: cpu, vulkan, cuda, rocm, or empty when that is not known
    kind: str = ""
    # The version shown beside the name
    release: str = ""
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
        if sys.platform == "win32":
            var = "PATH"
        elif sys.platform == "darwin":
            var = "DYLD_LIBRARY_PATH"
        else:
            var = "LD_LIBRARY_PATH"
        inherited = os.environ.get(var)
        return {
            **os.environ,
            var: os.pathsep.join([*libraries, *([inherited] if inherited else [])]),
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


def _engine(path: Path | str, source: str, name: str, kind: str, release: str = "") -> Engine:
    return Engine(
        path=str(path), name=name, source=source, kind=kind, release=release, gpu=kind in _GPU_KINDS
    )


def kind_of_libraries(folder: Path) -> str:
    """Tell what a build runs models with from the libraries beside it."""
    for kind, pattern in (
        ("cuda", "cuda"),
        ("rocm", "hip"),
        ("rocm", "rocm"),
        ("metal", "metal"),
        ("vulkan", "vulkan"),
    ):
        if any(folder.glob(f"libggml-{pattern}*")) or any(folder.glob(f"ggml-{pattern}*")):
            return kind
    return (
        "cpu"
        if any(folder.glob("libggml-cpu*")) or any(folder.glob("ggml-cpu*"))
        else ""
    )


def _titled(maker: str, kind: str) -> str:
    return f"{maker}, {KIND_NAMES[kind]}" if kind == "cpu" else f"{maker} {KIND_NAMES[kind]}".strip()


def _numbers(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", text)]


def _newness(program: Path) -> tuple[list[int], bool]:
    name = program.parent.name
    return _numbers(name)[:1], "-cuda-" in name or "-rocm-" in name


def _candidates(app_dir: Path, custom: list[str], home: Path) -> list[Engine]:
    """List programs that could be an engine, best first."""
    found = [_engine(p, "custom", Path(p).parent.name, kind_of_libraries(Path(p).parent)) for p in custom]
    # The newest build first, and of one build the one made for the maker of the graphics chip
    downloaded = sorted(app_dir.glob(f"*/{PROGRAM}"), key=lambda p: p.parent.name)
    for path in sorted(downloaded, key=_newness, reverse=True):
        build = BUILD_RE.fullmatch(path.parent.name)
        if build:
            kind = build_kind(build)
            release = build["build"]
        else:
            kind, release = kind_of_libraries(path.parent), ""
        found.append(_engine(path, "official", _titled("llama.cpp", kind), kind, release))

    lm_studio = home / ".lmstudio" / "extensions" / "backends"
    paths = [
        *lm_studio.glob(f"llama.cpp-linux-*/{PROGRAM}"),
        *lm_studio.glob(f"llama.cpp-mac-*/{PROGRAM}"),
        *lm_studio.glob(f"llama.cpp-win-*/{PROGRAM}"),
    ]
    for path in sorted(paths, key=lambda p: _numbers(p.parent.name.rpartition("-")[2]), reverse=True):
        folder = path.parent.name
        kind = next((k for k in _GPU_KINDS if k in folder), "metal" if "mac-arm64" in folder else "cpu")
        found.append(_engine(path, "lmstudio", _titled("LM Studio", kind), kind, folder.rpartition("-")[2]))
    unsloth = home / ".unsloth" / "llama.cpp"
    for path in (unsloth / "build" / "bin" / PROGRAM, unsloth / PROGRAM):
        if path.is_file():
            found.append(_engine(path, "unsloth", "Unsloth Studio", kind_of_libraries(path.parent)))
            break
    return found


def _with_release(engine: Engine) -> Engine:
    """Show the version the engine gives itself where its folder names none."""
    return engine if engine.release else engine.model_copy(update={"release": engine.version})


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
            return _with_release(
                engine.model_copy(
                    update={k: known[1][k] for k in ("version", "flags", "speculation_kinds", "auto_cache_ram")}
                )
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
        return _with_release(
            engine.model_copy(
                update={
                    "version": found[1] if found else "",
                    "flags": flags,
                    "speculation_kinds": kinds,
                    "auto_cache_ram": auto_ram,
                }
            )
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
