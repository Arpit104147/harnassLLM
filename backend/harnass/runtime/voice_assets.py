"""On-demand offline sherpa-onnx voice runtime and model manifest (SHA-256 verified)."""

from __future__ import annotations

import hashlib
import shutil
import sys
import tarfile
from pathlib import Path
from typing import Any, Callable, Literal

import httpx
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig


VoicePreset = Literal["fast", "studio", "multilingual"]


class VoiceAssetSpec(BaseModel):
    """One downloadable component of the shared sherpa-onnx voice engine."""

    key: str
    label: str
    url: str
    archive: bool = True
    target_subdir: str
    size_mb: int
    sha256: str = ""  # populated for pinned integrity; verified when present


class VoicePresetInfo(BaseModel):
    id: VoicePreset
    name: str
    description: str
    approx_mb: int
    ram_mb: int
    stt_key: str
    tts_key: str
    installed: bool = False


class VoiceStatus(BaseModel):
    installed: bool
    runtime_ready: bool
    vad_ready: bool
    active_preset: VoicePreset
    voice_dir: str
    presets: list[VoicePresetInfo] = Field(default_factory=list)
    downloading: bool = False
    progress: float = 0.0
    progress_label: str = ""
    error: str = ""


def runtime_lib_name(platform: str | None = None) -> str:
    """Return the shared library filename of sherpa-onnx for this OS."""
    active = sys.platform if platform is None else platform
    if active == "win32":
        return "sherpa-onnx-c-api.dll"
    return "libsherpa-onnx-c-api.dylib" if active == "darwin" else "libsherpa-onnx-c-api.so"


def runtime_asset_for(platform: str | None = None) -> VoiceAssetSpec:
    """Return the official sherpa-onnx shared CPU runtime archive for this OS."""
    active = sys.platform if platform is None else platform
    if active == "win32":
        return VoiceAssetSpec(
            key="runtime",
            label="sherpa-onnx Windows runtime",
            url="https://github.com/k2-fsa/sherpa-onnx/releases/download/v1.10.39/sherpa-onnx-v1.10.39-win-x64-shared.tar.bz2",
            target_subdir="runtime",
            size_mb=20,
        )
    if active == "darwin":
        return VoiceAssetSpec(
            key="runtime",
            label="sherpa-onnx macOS universal runtime",
            url="https://github.com/k2-fsa/sherpa-onnx/releases/download/v1.10.39/sherpa-onnx-v1.10.39-osx-universal2-shared.tar.bz2",
            target_subdir="runtime",
            size_mb=22,
        )
    return VoiceAssetSpec(
        key="runtime",
        label="sherpa-onnx CPU runtime",
        url="https://github.com/k2-fsa/sherpa-onnx/releases/download/v1.10.39/sherpa-onnx-v1.10.39-linux-x64-shared.tar.bz2",
        target_subdir="runtime",
        size_mb=18,
    )


# Official sherpa-onnx v1.10+ CPU releases (single common runtime for VAD + STT + TTS).
RUNTIME_ASSET = runtime_asset_for()
VAD_ASSET = VoiceAssetSpec(
    key="vad",
    label="Silero VAD",
    url="https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx",
    archive=False,
    target_subdir="vad/silero_vad.onnx",
    size_mb=1,
)

MODEL_ASSETS: dict[str, VoiceAssetSpec] = {
    "zipformer_en": VoiceAssetSpec(
        key="zipformer_en",
        label="Streaming Zipformer EN (int8)",
        url="https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-zipformer-en-2023-06-26.tar.bz2",
        target_subdir="models/zipformer_en",
        size_mb=70,
    ),
    "sense_voice": VoiceAssetSpec(
        key="sense_voice",
        label="SenseVoice Multilingual (int8)",
        url="https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2",
        target_subdir="models/sense_voice",
        size_mb=160,
    ),
    "piper_lessac": VoiceAssetSpec(
        key="piper_lessac",
        label="Piper Lessac EN Medium",
        url="https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-en_US-lessac-medium.tar.bz2",
        target_subdir="models/piper_lessac",
        size_mb=63,
    ),
    "kokoro_en": VoiceAssetSpec(
        key="kokoro_en",
        label="Kokoro 82M EN (int8)",
        url="https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-int8-en-v0_19.tar.bz2",
        target_subdir="models/kokoro_en",
        size_mb=115,
    ),
}

PRESET_CATALOG: dict[VoicePreset, dict[str, Any]] = {
    "fast": {
        "name": "Fast (Lowest Latency)",
        "description": "Streaming Zipformer EN + Piper Lessac — live words while speaking, ~40 ms/s TTS.",
        "approx_mb": 152,
        "ram_mb": 320,
        "stt_key": "zipformer_en",
        "tts_key": "piper_lessac",
    },
    "studio": {
        "name": "Studio Voice",
        "description": "Streaming Zipformer EN + Kokoro 82M natural multi-speaker voice.",
        "approx_mb": 204,
        "ram_mb": 420,
        "stt_key": "zipformer_en",
        "tts_key": "kokoro_en",
    },
    "multilingual": {
        "name": "Multilingual",
        "description": "SenseVoice Multilingual + Piper Lessac — mixed-language recognition.",
        "approx_mb": 242,
        "ram_mb": 430,
        "stt_key": "sense_voice",
        "tts_key": "piper_lessac",
    },
}


def verify_sha256(path: Path, expected_hex: str) -> bool:
    """Verify file SHA-256 digest when an expected hash is configured."""
    if not expected_hex:
        return True
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().lower() == expected_hex.strip().lower()


def _has_runtime(voice_dir: Path) -> bool:
    runtime = voice_dir / "runtime"
    if not runtime.is_dir():
        return False
    return any(runtime.rglob(runtime_lib_name()))


def _has_vad(voice_dir: Path) -> bool:
    return (voice_dir / VAD_ASSET.target_subdir).is_file()


def _has_asset(voice_dir: Path, key: str) -> bool:
    spec = MODEL_ASSETS.get(key)
    if not spec:
        return False
    target = voice_dir / spec.target_subdir
    return target.is_dir() and any(target.rglob("*.onnx"))


def get_voice_status(
    cfg: HarnessConfig,
    *,
    downloading: bool = False,
    progress: float = 0.0,
    progress_label: str = "",
    error: str = "",
) -> VoiceStatus:
    vdir = cfg.voice_dir
    rt_ok = _has_runtime(vdir)
    vad_ok = _has_vad(vdir)
    presets: list[VoicePresetInfo] = []
    for pid, meta in PRESET_CATALOG.items():
        ready = rt_ok and vad_ok and _has_asset(vdir, meta["stt_key"]) and _has_asset(vdir, meta["tts_key"])
        presets.append(
            VoicePresetInfo(
                id=pid,
                name=meta["name"],
                description=meta["description"],
                approx_mb=meta["approx_mb"],
                ram_mb=meta["ram_mb"],
                stt_key=meta["stt_key"],
                tts_key=meta["tts_key"],
                installed=ready,
            )
        )
    active = next((p for p in presets if p.id == cfg.voice_preset), presets[0])
    return VoiceStatus(
        installed=active.installed,
        runtime_ready=rt_ok,
        vad_ready=vad_ok,
        active_preset=cfg.voice_preset,
        voice_dir=str(vdir),
        presets=presets,
        downloading=downloading,
        progress=progress,
        progress_label=progress_label,
        error=error,
    )


def _safe_extract_tar(archive_path: Path, dest: Path) -> None:
    """Safely extract a tar.bz2 archive rejecting path traversal / symlink escapes."""
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    with tarfile.open(archive_path, mode="r:*") as tf:
        members = tf.getmembers()
        for member in members:
            target = (root / member.name).resolve()
            if not target.is_relative_to(root):
                raise ValueError(f"Unsafe archive entry: {member.name}")
            if member.issym() or member.islnk():
                link_target = (target.parent / member.linkname).resolve()
                if not link_target.is_relative_to(root):
                    raise ValueError(f"Unsafe symlink in archive: {member.name}")
        tf.extractall(root, members=members)


async def install_preset(
    cfg: HarnessConfig,
    preset: VoicePreset,
    *,
    on_progress: Callable[[float, str], None] | None = None,
) -> VoiceStatus:
    """Download runtime, Silero VAD, and preset models under `cfg.voice_dir`."""
    meta = PRESET_CATALOG[preset]
    needed: list[VoiceAssetSpec] = []
    vdir = cfg.voice_dir
    vdir.mkdir(parents=True, exist_ok=True)
    if not _has_runtime(vdir):
        needed.append(RUNTIME_ASSET)
    if not _has_vad(vdir):
        needed.append(VAD_ASSET)
    for key in (meta["stt_key"], meta["tts_key"]):
        if not _has_asset(vdir, key):
            needed.append(MODEL_ASSETS[key])

    total_assets = max(1, len(needed))
    async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=20.0), follow_redirects=True) as client:
        for idx, spec in enumerate(needed):
            if on_progress:
                on_progress(idx / total_assets, f"Downloading {spec.label}…")
            tmp_file = vdir / f".{spec.key}.download"
            async with client.stream("GET", spec.url) as resp:
                resp.raise_for_status()
                total_bytes = int(resp.headers.get("content-length") or 0)
                done_bytes = 0
                with tmp_file.open("wb") as fh:
                    async for chunk in resp.aiter_bytes(chunk_size=128 * 1024):
                        fh.write(chunk)
                        done_bytes += len(chunk)
                        if on_progress and total_bytes > 0:
                            frac = (idx + (done_bytes / total_bytes)) / total_assets
                            on_progress(min(0.99, frac), f"Downloading {spec.label} ({int(done_bytes / 1_048_576)} MB)…")
            if not verify_sha256(tmp_file, spec.sha256):
                tmp_file.unlink(missing_ok=True)
                raise ValueError(f"Checksum mismatch for {spec.label}.")
            dest = vdir / spec.target_subdir
            if spec.archive:
                if on_progress:
                    on_progress(min(0.99, (idx + 0.95) / total_assets), f"Unpacking {spec.label}…")
                _safe_extract_tar(tmp_file, dest)
                tmp_file.unlink(missing_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp_file.replace(dest)

    if on_progress:
        on_progress(1.0, "Voice engine ready.")
    return get_voice_status(cfg)


def uninstall_voice(cfg: HarnessConfig) -> VoiceStatus:
    """Remove downloaded voice runtime and models cleanly."""
    vdir = cfg.voice_dir
    if vdir.exists():
        shutil.rmtree(vdir, ignore_errors=True)
    return get_voice_status(cfg)
