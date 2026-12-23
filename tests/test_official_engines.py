"""The official llama.cpp builds: what fits the computer, getting, updating and removing them."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig
from harnass.runtime import hardware as hardware_module
from harnass.runtime import official
from harnass.runtime.engines import EngineError, EngineRegistry
from harnass.runtime.hardware import Chip, Hardware, detect
from harnass.runtime.load_settings import LoadSettings, ModelSettings
from harnass.runtime.manager import EngineManager
from harnass.runtime.official import find_release, hint_for, read_builds, recommend, why_not
from harnass.server import create_app
from tests.fakes.github import FakeGitHub, build_files


pytestmark = pytest.mark.skipif(hardware_module.machine_name() != "x64", reason="the sample builds are for x64")

INTEL = Hardware(machine="x64", chips=[Chip(vendor="intel", name="Intel Iris Xe")], vulkan=True)
NVIDIA = Hardware(machine="x64", chips=[Chip(vendor="nvidia", name="NVIDIA RTX")], cuda="13.0", vulkan=True)


# ---------------------------------------------------------------- the computer


def _computer(root: Path, *cards: tuple[str, str], vulkan: bool = True, kfd: bool = False) -> Path:
    for number, (vendor, device) in enumerate(cards):
        folder = root / f"sys/class/drm/card{number}/device"
        folder.mkdir(parents=True)
        (folder / "vendor").write_text(vendor + "\n")
        (folder / "device").write_text(device + "\n")
    (root / "sys/class/drm/card0-eDP-1").mkdir(parents=True)  # a screen, not a chip
    if vulkan:
        (root / "usr/share/vulkan/icd.d").mkdir(parents=True)
        (root / "usr/share/vulkan/icd.d/some.json").write_text("{}")
    if kfd:
        (root / "dev").mkdir()
        (root / "dev/kfd").write_text("")
    names = root / "usr/share/misc"
    names.mkdir(parents=True)
    (names / "pci.ids").write_text(
        "8086  Intel Corporation\n\t46a8  Alder Lake-UP3 GT2 [Iris Xe Graphics]\n1002  AMD\n\t73bf  Navi 21\n"
    )
    return root


def _no_smi(*_: str) -> str:
    return ""


def _smi(*arguments: str) -> str:
    return "GeForce RTX 3050\n" if arguments else "| Driver Version: 580.1   CUDA Version: 13.0 |\n"


@pytest.mark.parametrize(
    ("cards", "options", "smi", "library", "summary", "best"),
    [
        ([("0x8086", "0x46a8")], {}, _no_smi, True, "Intel Iris Xe Graphics, works with Vulkan", "vulkan"),
        ([("0x8086", "0x46a8")], {"vulkan": False}, _no_smi, True, "Intel Iris Xe Graphics, not ready to be used", "cpu"),
        ([("0x8086", "0x9999")], {}, _no_smi, False, "Intel graphics, not ready to be used", "cpu"),
        ([("0x1002", "0x73bf")], {"kfd": True}, _no_smi, True, "AMD Navi 21, works with ROCm and Vulkan", "vulkan"),
        ([("0x1002", "0x73bf")], {}, _no_smi, True, "AMD Navi 21, works with Vulkan", "vulkan"),
        ([("0x10de", "0x25a2")], {}, _smi, True, "NVIDIA GeForce RTX 3050, works with CUDA 13.0 and Vulkan", "cuda-12"),
        ([("0x10de", "0x25a2")], {}, _no_smi, True, "NVIDIA graphics, works with Vulkan", "vulkan"),
        ([("0x1234", "0x1111")], {}, _no_smi, True, "No graphics chip found", "cpu"),
        ([], {}, _no_smi, True, "No graphics chip found", "cpu"),
    ],
)
def test_finds_the_graphics_chips_and_recommends_a_build(
    tmp_path: Path,
    cards: list[tuple[str, str]],
    options: dict[str, bool],
    smi: object,
    library: bool,
    summary: str,
    best: str,
) -> None:
    hardware = detect(
        _computer(tmp_path, *cards, **options), smi=smi, find_library=lambda _: "libvulkan.so.1" if library else None
    )
    assert hardware.summary() == summary
    # CUDA 13.5 is newer than this driver, so the older line is the one that fits
    builds = read_builds(_assets("b7") + _assets("b7", cuda="12.8"), "x64")
    chosen, reason = recommend(hardware, builds)
    assert chosen == best and reason.endswith(".")


def test_a_missing_vulkan_gets_a_hint() -> None:
    bare = INTEL.model_copy(update={"vulkan": False})
    assert "mesa-vulkan-drivers" in hint_for(bare)
    assert hint_for(INTEL) == "" == hint_for(Hardware(machine="x64"))
    assert why_not(bare, "vulkan", "") == "Vulkan is not set up on this computer."
    assert why_not(INTEL, "cuda", "12.8") == "Needs an NVIDIA graphics chip."
    assert "up to CUDA 13.0" in why_not(NVIDIA, "cuda", "13.5")
    assert why_not(NVIDIA, "cuda", "12.8") == "" == why_not(bare, "cpu", "")


def test_a_failing_nvidia_smi_is_no_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert hardware_module._nvidia_smi() == ""


# ---------------------------------------------------------------- reading GitHub


def _assets(build: str, **options: str) -> list[dict[str, object]]:
    return [
        {"name": name, "size": len(data), "digest": "sha256:00", "browser_download_url": name}
        for name, data in build_files(build, **options).items()
    ]


def test_reads_the_names_of_the_files() -> None:
    builds = read_builds(_assets("b13368"), "x64")
    assert [(b.id, b.kind, b.runs, b.version, len(b.files)) for b in builds] == [
        ("cpu", "cpu", "", "b13368", 1),
        ("vulkan", "vulkan", "", "b13368", 1),
        ("cuda-13", "cuda", "13.5", "b13368", 2),
        ("rocm", "rocm", "10.0", "b13368", 1),
    ]
    assert builds[2].files[1].file == "cudart-llama-b13368-bin-ubuntu-cuda-13.5-x64.tar.gz"
    assert read_builds(_assets("b13368"), "arm64") == []
    without_libraries = [a for a in _assets("b13368") if not str(a["name"]).startswith("cudart")]
    assert "cuda-13" not in [b.id for b in read_builds(without_libraries, "x64")]


@pytest.fixture
def github() -> Iterator[FakeGitHub]:
    fake = FakeGitHub()
    fake.publish("b7", stable="v1.0.0")
    yield fake
    fake.close()


async def test_stable_and_newest_build(github: FakeGitHub) -> None:
    github.publish("b9")  # a nightly after the stable release
    github.builds["b10"] = {}  # one whose files are not there yet
    async with httpx.AsyncClient() as client:
        stable = await find_release(client, github.url, "stable")
        nightly = await find_release(client, github.url, "nightly")
    assert (stable.version, stable.build, stable.date) == ("1.0.0", "b7", "2026-12-19")
    assert (nightly.version, nightly.build) == ("", "b9")


# ---------------------------------------------------------------- the app


@pytest.fixture
def config(tmp_path: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> HarnessConfig:
    monkeypatch.setattr(official, "detect", lambda: INTEL)
    return HarnessConfig(
        workspace_root=tmp_path, global_config_dir=tmp_path / "config", model_folders=[], releases_url=github.url
    )


@pytest.fixture
async def manager(config: HarnessConfig, tmp_path: Path) -> AsyncIterator[EngineManager]:
    made = EngineManager(config, home=tmp_path)
    yield made
    await made.close()


async def _get(manager: EngineManager, row: str = "", *, asked: bool = True) -> None:
    manager.start_download(row, asked=asked)
    while manager.download.running:
        await asyncio.sleep(0.01)


def _folders(manager: EngineManager) -> list[str]:
    return sorted(p.name for p in manager.registry.app_dir.iterdir())


def _name(build: str, part: str = "vulkan-") -> str:
    return f"llama-{build}-bin-ubuntu-{part}x64"


async def _rows(manager: EngineManager, **options: bool) -> dict[str, official.OfficialRow]:
    return {r.id: r for r in (await manager.official_builds(**options)).builds}


async def test_shows_the_builds_and_keeps_the_answer_for_a_day(
    manager: EngineManager, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await manager.official_builds()
    assert first.hardware == "Intel Iris Xe, works with Vulkan"
    assert (first.version, first.build, first.problem, first.updates) == ("1.0.0", "b7", "", False)
    assert [(r.id, r.recommended, bool(r.why_not)) for r in first.builds] == [
        ("cpu", False, False),
        ("vulkan", True, False),
        ("cuda-13", False, True),
        ("rocm", False, True),
    ]
    assert first.builds[2].size_bytes == sum(
        len(d) for n, d in github.builds["b7"].items() if "cuda" in n
    )
    asked = len(github.asked)
    await manager.official_builds()
    assert len(github.asked) == asked  # kept
    await manager.official_builds(refresh=True)
    assert len(github.asked) == 2 * asked
    now = official.time.time()
    monkeypatch.setattr(official.time, "time", lambda: now + 25 * 3600)
    await manager.official_builds()
    assert len(github.asked) == 3 * asked


async def test_works_without_internet_with_what_is_known(manager: EngineManager, github: FakeGitHub) -> None:
    github.down = True
    bare = await manager.official_builds()
    assert "GitHub cannot be reached" in bare.problem and bare.checked == 0
    assert [(r.id, r.size_bytes) for r in bare.builds] == [("cpu", 0), ("vulkan", 0)]
    await _get(manager)
    assert "GitHub cannot be reached" in manager.download.error
    github.down = False
    await _get(manager)
    github.down = True
    later = await manager.official_builds(refresh=True)
    assert later.problem and later.checked and later.version == "1.0.0"  # the last answer stays
    assert {r.id: r.installed for r in later.builds}["vulkan"] == "b7"


async def test_downloads_the_recommended_build_and_uses_it(
    manager: EngineManager, config: HarnessConfig
) -> None:
    await _get(manager)
    status = manager.download
    assert (status.error, status.build, status.received, status.finished) == ("", "vulkan", status.size, 1)
    assert _folders(manager) == [_name("b7")]  # nothing left over
    used = manager.engine_for(LoadSettings())
    assert (used.name, used.release, used.kind, used.gpu) == ("llama.cpp Vulkan", "b7", "vulkan", True)
    assert config.default_engine == used.path and used.path in config.settings_json_path.read_text()
    await _get(manager, "cpu")
    used = manager.engine_for(LoadSettings())
    assert (used.name, used.gpu) == ("llama.cpp, processor only", False)


async def test_cuda_is_two_files_in_one_folder(manager: EngineManager, monkeypatch: pytest.MonkeyPatch) -> None:
    fast = NVIDIA.model_copy(update={"cuda": "13.5"})
    monkeypatch.setattr(official, "detect", lambda: fast)
    seen: list[int] = []
    build = await manager.official.pick(manager._client)
    async for received in official.download_build(manager._client, build, manager.registry.app_dir):
        seen.append(received)
    assert build.id == "cuda-13" and seen == sorted(seen) and seen[-1] == build.size_bytes
    folder = manager.registry.app_dir / _name("b7", "cuda-13.5-")
    assert sorted(p.name for p in folder.iterdir()) == ["libcudart.so.13", "libggml-cpu.so", "llama-server"]
    assert _folders(manager) == [folder.name]


@pytest.mark.parametrize(
    ("trouble", "file", "reason"),
    [
        ("damaged", "cudart-", "damaged"),
        ("cut", "cudart-", "interrupted|damaged"),
        ("damaged", "llama-", "damaged"),
    ],
)
async def test_a_bad_download_leaves_nothing_behind(
    manager: EngineManager,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    trouble: str,
    file: str,
    reason: str,
) -> None:
    monkeypatch.setattr(official, "detect", lambda: NVIDIA.model_copy(update={"cuda": "13.5"}))
    name = next(n for n in github.builds["b7"] if n.startswith(file) and "cuda" in n)
    getattr(github, trouble).add(name)
    await _get(manager)
    assert official.re.search(reason, manager.download.error)
    assert _folders(manager) == [] and (await manager.official_builds()).builds[2].installed == ""


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"readme.txt": "hi"}, "does not contain llama-server"),
        ({"../../outside/llama-server": "hi"}, "cannot be unpacked"),
        ({"llama-b7/llama-server": "#!/bin/sh\nexit 1\n"}, "does not run"),
    ],
)
async def test_a_useless_download_is_not_used(
    manager: EngineManager, github: FakeGitHub, config: HarnessConfig, files: dict[str, str], reason: str
) -> None:
    from tests.fakes.github import archive

    github.builds["b7"][f"{_name('b7')}.tar.gz"] = archive(files)
    await _get(manager)
    assert reason in manager.download.error and config.default_engine == ""


async def test_refuses_without_room_or_when_too_large(
    manager: EngineManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(official.shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(1, 1, 0))
    await _get(manager)
    assert "not enough free disk space" in manager.download.error
    monkeypatch.setattr(official, "_MAX_DOWNLOAD_BYTES", 10)
    await _get(manager)
    assert "larger than expected" in manager.download.error
    assert _folders(manager) == []


async def test_an_update_keeps_the_version_before_and_can_go_back(
    manager: EngineManager, github: FakeGitHub, config: HarnessConfig
) -> None:
    await _get(manager)
    for number in ("b8", "b9"):
        github.publish(number, stable=f"v1.{number}")
        assert (await _rows(manager, refresh=True))["vulkan"].update
        assert (await manager.official_builds()).updates
        await _get(manager, "vulkan")
    assert _folders(manager) == [_name("b8"), _name("b9")]  # b7 is gone
    row = (await _rows(manager))["vulkan"]
    assert (row.installed, row.previous, row.update) == ("b9", "b8", False)

    await manager.change_engines("vulkan", remove=False)
    assert manager.engine_for(LoadSettings()).release == "b8"
    row = (await _rows(manager))["vulkan"]
    assert (row.installed, row.previous, row.update) == ("b8", "", True)
    with pytest.raises(EngineError, match="no earlier version"):
        await manager.change_engines("vulkan", remove=False)
    asked = len(github.asked)
    await _get(manager, "vulkan")  # b9 is still here, so nothing is downloaded
    assert manager.engine_for(LoadSettings()).release == "b9"
    assert len(github.asked) == asked


async def test_keeps_what_runs_or_a_model_has_chosen(
    manager: EngineManager, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _get(manager)
    first = manager.engine_for(LoadSettings()).path
    manager.settings.save("maker/tiny", ModelSettings(load=LoadSettings(engine=first)))
    for number in ("b8", "b9"):
        github.publish(number, stable=f"v{number}")
        await manager.official_builds(refresh=True)
        await _get(manager, "vulkan")
    assert _folders(manager) == [_name("b7"), _name("b8"), _name("b9")]
    with pytest.raises(EngineError, match="maker/tiny is set to use it"):
        await manager.change_engines("vulkan", remove=True)
    manager.settings.save("maker/tiny", ModelSettings())
    monkeypatch.setattr(manager.official, "_running", lambda: first)
    with pytest.raises(EngineError, match="is running"):
        await manager.change_engines("vulkan", remove=True)
    assert _folders(manager) == [_name("b7"), _name("b8"), _name("b9")]


async def test_removes_only_from_the_app_folder(
    manager: EngineManager, config: HarnessConfig, tmp_path: Path
) -> None:
    other = tmp_path / ".unsloth" / "llama.cpp"
    other.mkdir(parents=True)
    (other / "llama-server").write_text("x")
    await _get(manager)
    await manager.change_engines("vulkan", remove=True)
    assert _folders(manager) == [] and config.default_engine == "" and (other / "llama-server").exists()
    with pytest.raises(EngineError, match="not on this computer"):
        await manager.change_engines("vulkan", remove=True)


async def test_updates_by_itself_when_asked_to(
    manager: EngineManager, github: FakeGitHub, config: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _get(manager)
    old = config.default_engine
    github.publish("b8", stable="v1.1.0")
    await manager.official_builds(refresh=True)

    monkeypatch.setattr(manager.official, "_running", lambda: old)
    await manager.update_by_itself()
    assert _folders(manager) == [_name("b7")]  # never while it runs
    monkeypatch.setattr(manager.official, "_running", lambda: "")

    github.damaged.add(f"{_name('b8')}.tar.gz")
    await manager.update_by_itself()
    assert "did not work" in (await manager.official_builds()).auto_problem
    assert manager.download.error == "" and config.default_engine == old
    github.damaged.clear()

    manager.watch_for_updates()  # off: nothing happens
    await asyncio.sleep(0.05)
    assert _folders(manager) == [_name("b7")]
    manager._updater.cancel()
    config.engine_auto_update = True
    manager.watch_for_updates()
    for _ in range(300):
        if manager.engine_for(LoadSettings()).release == "b8" and not manager.download.running:
            break
        await asyncio.sleep(0.01)
    assert config.default_engine.endswith(f"{_name('b8')}/llama-server")

    await manager.change_engines("vulkan", remove=False)
    await manager.update_by_itself()
    assert manager.engine_for(LoadSettings()).release == "b7"  # going back stays


async def test_the_best_one_stays_the_choice_after_updating_by_itself(
    manager: EngineManager, github: FakeGitHub, config: HarnessConfig
) -> None:
    await _get(manager)
    config.default_engine = ""
    github.publish("b8", stable="v1.1.0")
    await manager.official_builds(refresh=True)
    await manager.update_by_itself()
    assert config.default_engine == "" and manager.engine_for(LoadSettings()).release == "b8"


async def test_the_routes_of_the_page(config: HarnessConfig) -> None:
    app = create_app(config, auth_token=None)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        page = (await c.get("/engine/official")).json()
        assert [r["id"] for r in page["builds"] if r["recommended"]] == ["vulkan"]
        await c.post("/engine/download", params={"build": "cpu"})
        while (await c.get("/engine")).json()["download"]["running"]:
            await asyncio.sleep(0.02)
        engines = (await c.get("/engine/engines")).json()
        assert engines["chosen"] == engines["active"]
        assert [e["kind"] for e in engines["engines"] if e["path"] == engines["active"]] == ["cpu"]
        assert (await c.post("/engine/official/back", params={"build": "cpu"})).status_code == 409
        gone = await c.delete("/engine/official", params={"build": "cpu"})
        assert [r["installed"] for r in gone.json()["builds"]] == ["", "", "", ""]
        saved = await c.patch("/settings", json={"engine_channel": "nightly", "engine_auto_update": True})
        assert (saved.json()["engine_channel"], saved.json()["engine_auto_update"]) == ("nightly", True)
        assert (await c.get("/engine/official")).json()["version"] == ""


def test_engines_say_what_they_run_with(tmp_path: Path) -> None:
    home = tmp_path / "home"
    for name in ("avx2-2.86.0", "vulkan-avx2-2.89.0", "avx2-2.89.0", "nvidia-cuda-avx2-2.89.0"):
        folder = home / ".lmstudio/extensions/backends" / f"llama.cpp-linux-x86_64-{name}"
        folder.mkdir(parents=True)
        (folder / "llama-server").write_text("x")
    unsloth = home / ".unsloth/llama.cpp"
    unsloth.mkdir(parents=True)
    (unsloth / "llama-server").write_text("x")
    (unsloth / "libggml-hip.so").write_text("x")
    engines = asyncio.run(EngineRegistry(tmp_path / "data", home=home).scan([]))
    # All of LM Studio's versions, the newest first
    assert sorted((e.name, e.release, e.kind) for e in engines) == [
        ("LM Studio CUDA", "2.89.0", "cuda"),
        ("LM Studio Vulkan", "2.89.0", "vulkan"),
        ("LM Studio, processor only", "2.86.0", "cpu"),
        ("LM Studio, processor only", "2.89.0", "cpu"),
        ("Unsloth Studio", "", "rocm"),
    ]
    assert [e.release for e in engines][3] == "2.86.0"


def test_the_best_of_one_build_is_the_one_for_the_maker_of_the_chip(tmp_path: Path) -> None:
    app_dir = tmp_path / "data" / "engines"
    for name in ("b7-bin-ubuntu-x64", "b7-bin-ubuntu-vulkan-x64", "b7-bin-ubuntu-cuda-13.5-x64", "b6-bin-ubuntu-x64"):
        (app_dir / f"llama-{name}").mkdir(parents=True)
        (app_dir / f"llama-{name}" / "llama-server").write_text("x")
    engines = asyncio.run(EngineRegistry(tmp_path / "data", home=tmp_path).scan([]))
    assert [(e.release, e.kind) for e in engines] == [("b7", "cuda"), ("b7", "vulkan"), ("b7", "cpu"), ("b6", "cpu")]
