"""The first start with one button, with stand-ins for GitHub, Hugging Face and the engine."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from harnass.config import HarnessConfig
from harnass.runtime import hardware as hardware_module
from harnass.runtime import manager as manager_module
from harnass.runtime import official
from harnass.runtime.first_setup import STARTERS, FirstSetup, SetupStatus
from harnass.runtime.hardware import Hardware
from harnass.runtime.manager import EngineManager
from harnass.runtime.system import Memory
from tests.fakes.github import FakeGitHub
from tests.fakes.hub import FakeHub
from tests.fakes.models import chat_model, model_bytes


pytestmark = pytest.mark.skipif(hardware_module.machine_name() != "x64", reason="the sample builds are for x64")

GB = 10**9
SMALL = "Qwen3VL-2B-Instruct-Q4_K_M.gguf"
USUAL = "Qwen3VL-4B-Instruct-Q4_K_M.gguf"


@pytest.fixture
def github() -> Iterator[FakeGitHub]:
    github = FakeGitHub()
    github.publish("b7", stable="v1.0.0")
    yield github
    github.close()


@pytest.fixture
def hub() -> Iterator[FakeHub]:
    with FakeHub() as hub:
        for repo, name in zip(STARTERS, (USUAL, SMALL), strict=True):
            hub.add(repo, {
                name: model_bytes(chat_model(**{"general.name": name}), padding=3_000_000),
                name.replace("Q4_K_M", "F16"): 9 * GB,
                f"mmproj-{name.replace('Q4_K_M', 'Q8_0')}": model_bytes(chat_model(), padding=1_000),
            })  # fmt: skip
        yield hub


@pytest.fixture
async def manager(
    tmp_path: Path, github: FakeGitHub, hub: FakeHub, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[EngineManager]:
    """A computer on which nothing is installed yet."""
    monkeypatch.setattr(official, "detect", lambda: Hardware(machine="x64"))
    config = HarnessConfig(
        workspace_root=tmp_path, global_config_dir=tmp_path / "data", releases_url=github.url, hub_url=hub.url
    )
    manager = EngineManager(config, home=tmp_path)
    yield manager
    await manager.close()


async def until(setup: FirstSetup, *steps: str) -> SetupStatus:
    async with asyncio.timeout(20):
        while setup.status().step not in steps:
            await asyncio.sleep(0.02)
    return setup.status()


async def test_one_button_gets_everything_and_loads_the_model(manager: EngineManager, github: FakeGitHub) -> None:
    github.delay = 0.05
    setup = FirstSetup(manager)
    assert setup.status() == SetupStatus()
    setup.start()
    setup.start()  # a second click changes nothing
    while not setup.status().received:
        await asyncio.sleep(0.01)
    assert (setup.status().step, setup.status().size) == ("engine", manager.download.size)
    status = await until(setup, "model")
    status = await until(setup, "done")
    assert status.model.endswith("Q4_K_M") and "4B" in status.model and not status.problem
    assert manager.status().state == "ready" and manager.status().model_id == status.model_id
    assert [bool(m.vision_path) for m in manager.library.models] == [True]
    # Once more: nothing is downloaded a second time
    asked = len(github.asked)
    assert manager.official.in_use() is not None
    setup.start()
    assert "already have this one" in (await until(setup, "")).problem and len(github.asked) == asked


@pytest.mark.parametrize(
    ("free", "total", "file"), [(26, 33, USUAL), (4, 8, USUAL), (2, 4, SMALL), (0.5, 4, USUAL)]
)
async def test_a_small_computer_gets_a_smaller_model(
    manager: EngineManager, hub: FakeHub, monkeypatch: pytest.MonkeyPatch, free: float, total: float, file: str
) -> None:
    for repo, size in zip(STARTERS, (2.9 * GB, 1.5 * GB), strict=True):
        for part in hub.models[repo]["siblings"]:
            if "Q4_K_M" in part["rfilename"]:
                part["size"] = part["lfs"]["size"] = int(size)
    monkeypatch.setattr(manager_module, "read_memory", lambda: Memory(int(total * GB), int(free * GB)))
    _, option = await FirstSetup(manager)._choose()
    assert option.id == file


async def test_too_little_memory_is_said(manager: EngineManager, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "read_memory", lambda: Memory(3_000_000, 2_000_000))
    setup = FirstSetup(manager)
    setup.start()
    status = await until(setup, "")
    assert "too little memory" in status.problem


async def test_what_did_not_work_is_said_and_goes_on_from_there(
    manager: EngineManager, github: FakeGitHub, hub: FakeHub
) -> None:
    setup = FirstSetup(manager)
    github.down = True
    setup.start()
    assert "GitHub cannot be reached" in (await until(setup, "")).problem
    github.down, hub.refuse_with = False, 500
    setup.start()
    assert setup.status().problem == ""
    assert "Hugging Face has a problem" in (await until(setup, "")).problem
    hub.refuse_with, asked = 0, len(github.asked)
    setup.start()
    assert (await until(setup, "done")).problem == ""
    assert len(github.asked) == asked  # the engine was there already


async def test_it_can_be_stopped_and_keeps_what_is_there(manager: EngineManager, hub: FakeHub) -> None:
    hub.bytes_per_second = 2_000_000
    setup = FirstSetup(manager)
    setup.start()
    while setup.status().received < 1_000_000 or setup.status().step != "model":
        await asyncio.sleep(0.02)
    await setup.stop()
    assert setup.status() == SetupStatus()
    [item] = manager.model_downloads.items()
    assert item.state == "paused" and item.received >= 1_000_000
    hub.bytes_per_second = 0
    setup.start()
    await until(setup, "done")
    assert any(part for part in hub.fetched())  # it only fetched the rest


async def test_pausing_in_the_list_of_downloads_ends_it(manager: EngineManager, hub: FakeHub) -> None:
    hub.bytes_per_second = 2_000_000
    setup = FirstSetup(manager)
    setup.start()
    while setup.status().step != "model" or not setup.status().received:
        await asyncio.sleep(0.02)
    await manager.model_downloads.pause(manager.model_downloads.items()[0].id)
    assert (await until(setup, "")).problem == ""
