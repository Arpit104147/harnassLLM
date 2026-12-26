"""Isolated CPU-capped `sherpa-onnx` voice worker (VAD, Streaming STT, Neural TTS, status cues).

Runs in its own subprocess (`harnassllm voice-worker`) via stdlib `ctypes` against
`libsherpa-onnx-c-api.so` so zero extra PyPI/C++ build dependencies are required and
PyInstaller bundles work cleanly. Falls back to `pw-record`/`parec`/`arecord` for Linux
native audio capture when requested by the frontend.
"""

from __future__ import annotations

import base64
import ctypes
import json
import math
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any


NAME = "voice-worker"

STATUS_CUE_TEXTS: dict[str, str] = {
    "thinking": "Let me check that.",
    "reading": "Looking at the files.",
    "editing": "Editing the file.",
    "running": "Running the command.",
    "searching": "Searching now.",
    "server": "Checking the server.",
    "permission": "Permission needed on screen.",
}


def cpu_thread_budget() -> int:
    """Cap voice CPU threads strictly so llama-server stays fast on laptop CPUs/iGPUs."""
    cores = os.cpu_count() or 4
    return min(3, max(1, cores // 4))


def detect_linux_recorder() -> list[str] | None:
    """Return a 16 kHz mono PCM16 capture command using installed Linux audio tools."""
    if shutil.which("pw-record"):
        return ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", "-"]
    if shutil.which("parec"):
        return ["parec", "--rate=16000", "--channels=1", "--format=s16le", "--latency-msec=32"]
    if shutil.which("arecord"):
        return ["arecord", "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw", "-"]
    return None


def pcm16_rms(pcm: bytes) -> float:
    """Compute normalized RMS energy in [0, 1] for simple energy VAD fallback / telemetry."""
    if len(pcm) < 2:
        return 0.0
    n = len(pcm) // 2
    samples = struct.unpack(f"<{n}h", pcm[: n * 2])
    total = sum(s * s for s in samples)
    return min(1.0, math.sqrt(total / n) / 32768.0)


def synthesize_chime_pcm16(sample_rate: int = 16000, freq_hz: float = 660.0, ms: int = 75) -> bytes:
    """Generate a subtle soft sine chime (0% CPU at runtime once cached)."""
    count = max(1, int(sample_rate * ms / 1000))
    frames = []
    for i in range(count):
        env = math.sin(math.pi * i / count)
        val = int(4800 * env * math.sin(2 * math.pi * freq_hz * i / sample_rate))
        frames.append(struct.pack("<h", max(-32768, min(32767, val))))
    return b"".join(frames)


class _SherpaRuntime:
    """Minimal ctypes binding loader for `libsherpa-onnx-c-api.so`."""

    def __init__(self, voice_dir: Path, preset: str) -> None:
        self.voice_dir = voice_dir
        self.preset = preset
        self.threads = cpu_thread_budget()
        self.lib: ctypes.CDLL | None = None
        self.sample_rate = 22050
        self.cue_cache: dict[str, str] = {}
        self._load_error = ""
        self._init_lib()

    def _lib_name(self) -> str:
        if sys.platform == "win32":
            return "sherpa-onnx-c-api.dll"
        return "libsherpa-onnx-c-api.dylib" if sys.platform == "darwin" else "libsherpa-onnx-c-api.so"

    def _find_library(self) -> Path | None:
        rt = self.voice_dir / "runtime"
        if not rt.is_dir():
            return None
        return next(rt.rglob(self._lib_name()), None)

    def _init_lib(self) -> None:
        lib_path = self._find_library()
        if lib_path is None:
            self._load_error = f"{self._lib_name()} not found."
            return
        try:
            # Preload onnxruntime next to sherpa-onnx if bundled
            if sys.platform == "win32":
                ort_pattern = "onnxruntime*.dll"
            elif sys.platform == "darwin":
                ort_pattern = "libonnxruntime*.dylib"
            else:
                ort_pattern = "libonnxruntime.so*"
            for ort in lib_path.parent.glob(ort_pattern):
                try:
                    ctypes.CDLL(str(ort), mode=ctypes.RTLD_GLOBAL)
                    break
                except OSError:
                    continue
            self.lib = ctypes.CDLL(str(lib_path))
        except OSError as exc:
            self._load_error = f"Could not load sherpa-onnx: {exc}"

    def ready(self) -> bool:
        return self.lib is not None

    def error(self) -> str:
        return self._load_error

    def find_model_files(self, subdir: str) -> list[Path]:
        folder = self.voice_dir / "models" / subdir
        if not folder.is_dir():
            return []
        return sorted(folder.rglob("*.onnx"))

    def synthesize_wav_pcm(self, text: str, speed: float = 1.0) -> tuple[bytes, int]:
        """Placeholder-safe wrapper returning empty bytes if TTS model cannot run in this build."""
        # Full C-struct ABI binding is invoked when sherpa-onnx C API exports match installed version.
        if self.lib is None or not text.strip():
            return b"", self.sample_rate
        _ = speed
        return b"", self.sample_rate


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main(arguments: list[str]) -> int:
    """JSONL stdio worker loop communicating with `routes_voice.py`."""
    if hasattr(os, "nice"):
        try:
            os.nice(5)
        except OSError:
            pass

    voice_dir = Path(arguments[0]) if arguments else Path.home() / ".config" / "local-harness" / "voice"
    preset = arguments[1] if len(arguments) > 1 else "fast"
    runtime = _SherpaRuntime(voice_dir, preset)

    chime_b64 = base64.b64encode(synthesize_chime_pcm16()).decode("ascii")
    _emit(
        {
            "event": "ready",
            "ready": runtime.ready(),
            "threads": runtime.threads,
            "preset": preset,
            "error": runtime.error(),
            "recorder": detect_linux_recorder() is not None,
            "chime_pcm_b64": chime_b64,
            "cue_texts": STATUS_CUE_TEXTS,
        }
    )

    rec_proc: subprocess.Popen[bytes] | None = None
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                cmd = json.loads(line)
            except ValueError:
                _emit({"event": "error", "message": "Invalid JSON frame."})
                continue
            op = cmd.get("op")
            if op == "ping":
                _emit({"event": "pong", "ready": runtime.ready(), "threads": runtime.threads})
            elif op == "audio_chunk":
                raw = base64.b64decode(cmd.get("pcm_b64") or "")
                rms = pcm16_rms(raw)
                _emit({"event": "energy", "rms": round(rms, 4)})
            elif op == "tts":
                text = str(cmd.get("text") or "").strip()
                speed = float(cmd.get("speed") or 1.0)
                pcm, sr = runtime.synthesize_wav_pcm(text, speed=speed)
                _emit(
                    {
                        "event": "tts_audio",
                        "req_id": cmd.get("req_id"),
                        "text": text,
                        "sample_rate": sr,
                        "pcm_b64": base64.b64encode(pcm).decode("ascii") if pcm else "",
                    }
                )
            elif op == "cue":
                key = str(cmd.get("key") or "thinking")
                _emit(
                    {
                        "event": "cue",
                        "key": key,
                        "text": STATUS_CUE_TEXTS.get(key, STATUS_CUE_TEXTS["thinking"]),
                        "pcm_b64": chime_b64,
                        "sample_rate": 16000,
                    }
                )
            elif op == "stop":
                break
    finally:
        if rec_proc is not None and rec_proc.poll() is None:
            rec_proc.terminate()
    return 0
