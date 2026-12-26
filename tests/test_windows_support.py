"""Unit tests for Windows x64 runtime, engine, archive, and tool compatibility."""

from __future__ import annotations

import asyncio
import io
import zipfile
from pathlib import Path

import pytest

from harnass.config import HarnessConfig
from harnass.runtime import app_installer, app_updates, hardware, official, voice_assets, voice_worker
from harnass.runtime.engines import BUILD_RE, EngineRegistry, build_kind, build_runs, kind_of_libraries
from harnass.tools import pty_runner


def _asset(name: str, size: int = 1234) -> dict[str, object]:
    return {"name": name, "size": size, "digest": "sha256:00", "browser_download_url": name}


def _make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_hardware_detect_windows_nvidia_and_intel() -> None:
    def smi(*args: str) -> str:
        return "NVIDIA GeForce RTX 4060\n" if args else "| Driver Version: 560.0   CUDA Version: 12.8 |\n"

    hw = hardware.detect(
        platform="win32",
        machine="x64",
        win_gpus=lambda: ["Intel(R) Iris(R) Xe Graphics", "NVIDIA GeForce RTX 4060"],
        smi=smi,
        find_library=lambda name: "C:\\Windows\\System32\\vulkan-1.dll" if name == "vulkan-1" else None,
    )
    assert hw.cuda == "12.8"
    assert hw.vulkan is True
    assert hw.rocm is False
    assert hw.has("intel") and hw.has("nvidia")
    assert "CUDA 12.8" in hw.summary() and "Vulkan" in hw.summary()


def test_official_builds_match_real_windows_assets_and_unversioned_cudart() -> None:
    assets = [
        _asset("llama-b13368-bin-win-cpu-x64.zip"),
        _asset("llama-b13368-bin-win-vulkan-x64.zip"),
        _asset("llama-b13368-bin-win-cuda-12.4-x64.zip"),
        _asset("llama-b13368-bin-win-cuda-13.5-x64.zip"),
        _asset("llama-b13368-bin-win-rocm-10.0-x64.zip"),
        _asset("cudart-llama-bin-win-cuda-12.4-x64.zip"),
        _asset("cudart-llama-bin-win-cuda-13.5-x64.zip"),
        _asset("llama-b13368-bin-win-opencl-adreno-arm64.zip"),
        _asset("llama-b13368-bin-ubuntu-x64.tar.gz"),
        _asset("llama-b13368-bin-macos-arm64.tar.gz"),
    ]
    win_builds = official.read_builds(assets, "x64", platform="win32")
    assert [(b.id, b.kind, b.runs, b.version, len(b.files)) for b in win_builds] == [
        ("cpu", "cpu", "", "b13368", 1),
        ("vulkan", "vulkan", "", "b13368", 1),
        ("cuda-12", "cuda", "12.4", "b13368", 2),
        ("cuda-13", "cuda", "13.5", "b13368", 2),
        ("rocm", "rocm", "10.0", "b13368", 1),
    ]
    assert win_builds[2].files[1].file == "cudart-llama-bin-win-cuda-12.4-x64.zip"
    assert win_builds[3].files[1].file == "cudart-llama-bin-win-cuda-13.5-x64.zip"

    # Linux/macOS must never see Windows zips
    assert official.read_builds(assets, "x64", platform="linux") == [
        official.read_builds([_asset("llama-b13368-bin-ubuntu-x64.tar.gz")], "x64", platform="linux")[0]
    ]
    assert official.read_builds(assets, "x64", platform="darwin") == []

    match = BUILD_RE.fullmatch("llama-b13368-bin-win-cuda-13.5-x64")
    assert match is not None and build_kind(match) == "cuda" and build_runs(match) == "13.5"


def test_zip_unpack_extracts_safe_and_rejects_traversal(tmp_path: Path) -> None:
    good = tmp_path / "good.zip"
    good.write_bytes(_make_zip({"bin/llama-server.exe": b"mz", "bin/ggml-vulkan.dll": b"dll"}))
    out = tmp_path / "out"
    official._unpack(good, out)
    assert (out / "bin" / "llama-server.exe").read_bytes() == b"mz"
    assert kind_of_libraries(out / "bin") == "vulkan"

    evil = tmp_path / "evil.zip"
    evil.write_bytes(_make_zip({"../escape.txt": b"nope"}))
    with pytest.raises(official.EngineError, match="cannot be unpacked"):
        official._unpack(evil, tmp_path / "evil-out")


def test_windows_app_installer_and_hint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "cfg", model_folders=[])
    updates = app_updates.AppUpdates(cfg)
    monkeypatch.setattr(app_installer.sys, "platform", "win32")
    monkeypatch.setattr(app_installer.sys, "frozen", True, raising=False)
    inst = app_installer.AppInstaller(cfg, updates)
    assert inst.possible is False
    assert inst.kind == "Windows app"

    hw = hardware.Hardware(machine="x64", chips=[hardware.Chip(vendor="intel", name="Intel UHD")], vulkan=False)
    monkeypatch.setattr(official.sys, "platform", "win32")
    assert "update your graphics driver" in official.hint_for(hw).lower()


def test_windows_voice_runtime_and_worker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert voice_assets.runtime_lib_name("win32") == "sherpa-onnx-c-api.dll"
    assert "win-x64-shared.tar.bz2" in voice_assets.runtime_asset_for("win32").url

    rt_dir = tmp_path / "runtime"
    rt_dir.mkdir()
    dll = rt_dir / "sherpa-onnx-c-api.dll"
    dll.write_bytes(b"")
    monkeypatch.setattr(voice_assets.sys, "platform", "win32")
    assert voice_assets._has_runtime(tmp_path) is True
    monkeypatch.setattr(voice_worker.sys, "platform", "win32")
    worker = voice_worker._SherpaRuntime.__new__(voice_worker._SherpaRuntime)
    worker.voice_dir = tmp_path
    assert worker._find_library() == dll


def test_windows_venv_and_lmstudio_detection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    win_py = tmp_path / "proj" / ".venv" / "Scripts" / "python.exe"
    win_py.parent.mkdir(parents=True)
    win_py.write_bytes(b"")
    assert pty_runner.find_python_environment(tmp_path / "proj") == tmp_path / "proj" / ".venv"

    lm_dir = tmp_path / "home" / ".lmstudio/extensions/backends/llama.cpp-win-x86_64-vulkan-avx2-2.90.0"
    lm_dir.mkdir(parents=True)
    (lm_dir / "llama-server.exe").write_text("x")
    monkeypatch.setattr("harnass.runtime.engines.PROGRAM", "llama-server.exe")
    engines = asyncio.run(EngineRegistry(tmp_path / "data", home=tmp_path / "home").scan([]))
    assert [(e.name, e.kind, e.release, e.gpu) for e in engines] == [
        ("LM Studio Vulkan", "vulkan", "2.90.0", True)
    ]
