"""Unit tests for macOS (Apple Silicon Metal + Intel-safe) runtime support."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from harnass import __main__ as program
from harnass.config import HarnessConfig
from harnass.runtime import app_installer, app_updates, hardware, official, system, voice_assets, voice_worker
from harnass.runtime.engines import BUILD_RE, EngineRegistry, build_kind
from harnass.tools import documents


def _asset(name: str, size: int = 1234) -> dict[str, object]:
    return {"name": name, "size": size, "digest": "sha256:00", "browser_download_url": name}


def test_hardware_detect_apple_silicon_and_intel() -> None:
    m2 = hardware.detect(platform="darwin", machine="arm64", sysctl=lambda _: "Apple M2 Pro")
    assert m2.metal is True
    assert m2.has("apple")
    assert m2.summary() == "Apple M2 Pro, works with Metal"

    fallback = hardware.detect(platform="darwin", machine="arm64", sysctl=lambda _: "")
    assert fallback.metal is True
    assert fallback.summary() == "Apple Silicon graphics, works with Metal"

    intel = hardware.detect(platform="darwin", machine="x64", sysctl=lambda _: "Intel(R) Core(TM) i7")
    assert intel.metal is False
    assert intel.chips == []
    assert intel.summary() == "No graphics chip found"


def test_official_builds_match_real_macos_arm64_asset_and_isolate_os() -> None:
    assets = [
        _asset("llama-b13368-bin-macos-arm64.tar.gz"),
        _asset("llama-b13368-bin-ubuntu-x64.tar.gz"),
        _asset("llama-b13368-bin-ubuntu-arm64.tar.gz"),
        _asset("llama-b13368-bin-ubuntu-vulkan-arm64.tar.gz"),
        _asset("llama-b13368-bin-win-vulkan-arm64.zip"),
        _asset("llama-b13368-xcframework.zip"),
    ]
    mac_builds = official.read_builds(assets, "arm64", platform="darwin")
    assert [(b.id, b.kind, b.version) for b in mac_builds] == [("metal", "metal", "b13368")]

    assert official.read_builds(assets, "x64", platform="darwin") == []

    linux_builds = official.read_builds(assets, "arm64", platform="linux")
    assert [b.id for b in linux_builds] == ["cpu", "vulkan"]

    match = BUILD_RE.fullmatch("llama-b13368-bin-macos-arm64")
    assert match is not None and build_kind(match) == "metal"


def test_recommend_why_not_and_hint_for_metal(monkeypatch: pytest.MonkeyPatch) -> None:
    m3 = hardware.detect(platform="darwin", machine="arm64", sysctl=lambda _: "Apple M3")
    mac_builds = official.read_builds([_asset("llama-b13368-bin-macos-arm64.tar.gz")], "arm64", platform="darwin")
    chosen, reason = official.recommend(m3, mac_builds)
    assert chosen == "metal"
    assert "Metal" in reason
    assert official.why_not(m3, "metal", "") == ""
    assert official.hint_for(m3) == ""

    linux_intel = hardware.Hardware(machine="x64", chips=[hardware.Chip(vendor="intel", name="Intel Iris")], vulkan=False)
    assert official.why_not(linux_intel, "metal", "") == "Needs an Apple Silicon Mac with Metal."
    monkeypatch.setattr(official.sys, "platform", "darwin")
    assert official.hint_for(linux_intel) == ""


def test_engine_registry_detects_macos_and_lmstudio_metal(tmp_path: Path) -> None:
    data = tmp_path / "data"
    official_dir = data / "engines" / "llama-b13368-bin-macos-arm64"
    official_dir.mkdir(parents=True)
    (official_dir / "llama-server").write_text("x")

    lm_dir = tmp_path / "home" / ".lmstudio/extensions/backends/llama.cpp-mac-arm64-apple-metal-advsimd-2.89.0"
    lm_dir.mkdir(parents=True)
    (lm_dir / "llama-server").write_text("x")

    engines = asyncio.run(EngineRegistry(data, home=tmp_path / "home").scan([]))
    assert sorted((e.name, e.kind, e.release, e.gpu) for e in engines) == [
        ("LM Studio Metal", "metal", "2.89.0", True),
        ("llama.cpp Metal", "metal", "b13368", True),
    ]


def test_macos_memory_and_cpu_parsers(monkeypatch: pytest.MonkeyPatch) -> None:
    vm_stat = (
        "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
        "Pages free:                               1000.\n"
        "Pages active:                             5000.\n"
        "Pages inactive:                           2000.\n"
        "Pages speculative:                         500.\n"
        "Pages purgeable:                           500.\n"
    )
    mem = system.parse_macos_memory("17179869184\n", vm_stat)
    assert mem.total == 17179869184
    assert mem.available == 4000 * 16384
    assert system.parse_macos_memory("bad", vm_stat) == system.Memory(0, 0)

    assert system._parse_ps_seconds("01:23.45") == pytest.approx(83.45)
    assert system._parse_ps_seconds("1-02:03:04") == pytest.approx(93784.0)

    monkeypatch.setattr(system.sys, "platform", "darwin")
    monkeypatch.setattr(system, "_run_text", lambda *args: "2048\n" if "rss=" in args else "00:10.50\n")
    assert system.process_memory(123) == 2048 * 1024
    assert system.CpuMeter._busy_seconds(123) == pytest.approx(10.5)
    assert system.CpuMeter._busy_seconds(None) == 0.0


def test_app_installer_kind_on_frozen_macos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "cfg", model_folders=[])
    updates = app_updates.AppUpdates(cfg)
    monkeypatch.setattr(app_installer.sys, "platform", "darwin")
    monkeypatch.setattr(app_installer.sys, "frozen", True, raising=False)
    inst = app_installer.AppInstaller(cfg, updates)
    assert inst.possible is False
    assert inst.kind == "macOS app"


def test_voice_assets_and_worker_select_macos_dylib(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert voice_assets.runtime_lib_name("darwin") == "libsherpa-onnx-c-api.dylib"
    assert voice_assets.runtime_lib_name("linux") == "libsherpa-onnx-c-api.so"
    mac_rt = voice_assets.runtime_asset_for("darwin")
    assert "osx-universal2-shared.tar.bz2" in mac_rt.url

    rt_dir = tmp_path / "runtime"
    rt_dir.mkdir()
    dylib = rt_dir / "libsherpa-onnx-c-api.dylib"
    dylib.write_bytes(b"")
    monkeypatch.setattr(voice_assets.sys, "platform", "darwin")
    assert voice_assets._has_runtime(tmp_path) is True
    monkeypatch.setattr(voice_worker.sys, "platform", "darwin")
    worker_rt = voice_worker._SherpaRuntime.__new__(voice_worker._SherpaRuntime)
    worker_rt.voice_dir = tmp_path
    assert worker_rt._find_library() == dylib


def test_give_back_library_path_restores_dyld(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DYLD_LIBRARY_PATH", "/tmp/bundle")
    monkeypatch.setenv("DYLD_LIBRARY_PATH_ORIG", "/opt/mac/lib")
    program.give_back_library_path()
    assert os.environ.get("DYLD_LIBRARY_PATH") == "/opt/mac/lib"
    assert "DYLD_LIBRARY_PATH_ORIG" not in os.environ

    monkeypatch.setenv("DYLD_LIBRARY_PATH", "/tmp/bundle")
    program.give_back_library_path()
    assert "DYLD_LIBRARY_PATH" not in os.environ


def test_documents_main_tolerates_rlimit_as_value_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import resource

    real_setrlimit = resource.setrlimit

    def fake_setrlimit(kind: int, limits: tuple[int, int]) -> None:
        if kind == resource.RLIMIT_AS:
            raise ValueError("current limit exceeds maximum limit")
        real_setrlimit(kind, limits)

    txt_pdf = tmp_path / "sample.pdf"
    txt_pdf.write_bytes(b"not a real pdf")
    monkeypatch.setattr(resource, "setrlimit", fake_setrlimit)
    assert documents.main(["pdf", str(txt_pdf)]) == 0
    assert json.loads(capsys.readouterr().out) == {"problem": documents.BROKEN}
