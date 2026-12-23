"""Read chats on the disk: the engine writes them, the app says where and how much, and deletes."""

import asyncio
import stat
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from shutil import _ntuple_diskusage as DiskUsage

import httpx
import pytest

from harnass.config import HarnessConfig
from harnass.runtime import process as process_module
from harnass.runtime import read_chats
from harnass.runtime.engines import Engine
from harnass.runtime.library import LibraryModel
from harnass.runtime.load_settings import LoadSettings, plan_launch
from harnass.runtime import manager as manager_module
from harnass.runtime.manager import EngineManager
from harnass.server import create_app
from tests.test_engine import config, engine, manager, model  # noqa: F401  (fixtures)


GB = 10**9
MIB = 1024**2
FLAGS = ("--cache-disk", "--cache-disk-max-size")


def _disk(monkeypatch: pytest.MonkeyPatch, free: float) -> None:
    monkeypatch.setattr(read_chats.shutil, "disk_usage", lambda _path: DiskUsage(0, 0, int(free)))


def _arguments(model: LibraryModel, engine: Engine, tmp_path: Path, gb: int = 4, **settings: object) -> dict[str, str]:
    plan = plan_launch(model, LoadSettings(**settings), engine, data_dir=tmp_path, read_chats_gb=gb)
    return {a.flag: a.value for a in plan.arguments}


def _left(data_dir: Path) -> list[str]:
    return sorted(path.name for path in read_chats.folder(data_dir).glob("*"))


def _put(data_dir: Path, name: str = "old.bin", size: int = 100) -> None:
    (read_chats.make_folder(data_dir) / name).write_bytes(b"x" * size)


def test_the_engine_is_told_where_and_how_much(
    model: LibraryModel, engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _disk(monkeypatch, 100 * GB)
    given = _arguments(model, engine, tmp_path)
    folder = tmp_path / "read_chats"
    assert (given["--cache-disk"], given["--cache-disk-max-size"]) == (str(folder), "3814")
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


@pytest.mark.parametrize(
    ("free", "used", "expected"),
    [
        (100 * GB, 0, "3814"),
        (8 * GB, 0, "2861"),  # 5 GB stay free
        (6 * GB, 2 * GB, "2861"),  # what the folder uses already is available to it
        (5.4 * GB, 0, None),  # less than half a GB is not worth it
        (1 * GB, 0, None),
    ],
)
def test_room_on_the_disk(
    model: LibraryModel,
    engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    free: float,
    used: int,
    expected: str | None,
) -> None:
    _disk(monkeypatch, free)
    monkeypatch.setattr(read_chats, "used_bytes", lambda _dir: used)
    given = _arguments(model, engine, tmp_path)
    assert given.get("--cache-disk-max-size") == expected
    assert ("--cache-disk" in given) is (expected is not None)


def test_when_nothing_is_added(model: LibraryModel, engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _disk(monkeypatch, 100 * GB)
    older = engine.model_copy(update={"flags": {k: v for k, v in engine.flags.items() if k != FLAGS[1]}})
    off_by_hand = [{"flag": "--cache-disk", "enabled": False}]
    for given in (
        _arguments(model, engine, tmp_path, gb=0),  # the setting is off
        _arguments(model, older, tmp_path),  # the engine knows only one of the two
        _arguments(model, engine, tmp_path, arguments=[{"flag": "--cache-ram", "value": "0"}]),
        _arguments(model, engine, tmp_path, arguments=off_by_hand),
    ):
        assert not set(FLAGS) & given.keys()


def test_what_was_set_by_hand_wins(
    model: LibraryModel, engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _disk(monkeypatch, 100 * GB)
    own = [{"flag": "--cache-disk-max-size", "value": "100"}]
    assert _arguments(model, engine, tmp_path, arguments=own)["--cache-disk-max-size"] == "100"
    elsewhere = [{"flag": "--cache-disk", "value": "/elsewhere"}]
    assert _arguments(model, engine, tmp_path, arguments=elsewhere)["--cache-disk"] == "/elsewhere"
    assert _arguments(model, engine, tmp_path, gb=0, arguments=elsewhere)["--cache-disk"] == "/elsewhere"


async def _ready(manager: EngineManager, **settings: object) -> None:
    await manager.load("maker/tiny", force=True, settings=LoadSettings(**settings))
    while manager.status().state == "loading":
        await asyncio.sleep(0.02)
    assert manager.status().state == "ready"


async def test_a_trial_run_keeps_no_chats(manager: EngineManager) -> None:
    await manager.scanned()
    model = manager.model("maker/tiny")
    assert "--cache-disk" in manager.plan(model, LoadSettings()).command_line()
    assert "--cache-disk" not in manager.plan(model, LoadSettings(), keep_chats=False).command_line()


async def test_deleting_counts_for_what_the_running_engine_writes_later(manager: EngineManager) -> None:
    await _ready(manager)
    _put(manager.data_dir)
    manager.forget_read_chats()
    assert _left(manager.data_dir) == []
    await manager.unload()  # the stand-in writes now
    assert _left(manager.data_dir) == []

    await _ready(manager)  # nothing was deleted this time, so what it writes stays
    await manager.unload()
    assert _left(manager.data_dir) == ["written-at-the-end.bin"]


async def test_loading_another_model_keeps_deleted_chats_deleted(manager: EngineManager) -> None:
    await _ready(manager)
    manager.forget_read_chats()
    await manager.load("maker/other", force=True)
    assert _left(manager.data_dir) == []


async def test_an_app_that_ends_first_deletes_at_its_next_start(config: HarnessConfig, tmp_path: Path) -> None:
    data_dir = config.global_config_dir / "runtime"
    _put(data_dir)
    read_chats.empty_again_later(data_dir)
    EngineManager(config, home=tmp_path)
    assert _left(data_dir) == []
    assert not read_chats.waits_to_be_emptied(data_dir)


async def test_a_sleeping_engine_has_written_deleted_chats(manager: EngineManager) -> None:
    await _ready(manager, api_name="sleepy")
    manager.forget_read_chats()
    _put(manager.data_dir, "written-when-falling-asleep.bin")
    async with asyncio.timeout(10):
        while _left(manager.data_dir):
            await asyncio.sleep(0.1)
    assert manager.status().state == "sleeping"


async def test_the_engine_gets_time_to_write(manager: EngineManager, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(process_module, "_STOP_GRACE_S", 0.05)  # too short for this stand-in
    monkeypatch.setattr(process_module, "_STOP_WRITE_S", 20.0)
    await _ready(manager, api_name="slow-save")
    await manager.unload()
    assert _left(manager.data_dir) == ["written-at-the-end.bin"]


async def test_closing_the_app_does_not_wait_as_long(manager: EngineManager, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(manager_module, "_CLOSE_STOP_S", 0.05)
    await _ready(manager, api_name="slow-save")
    await manager.close()
    assert _left(manager.data_dir) == []


def test_stopping_fits_into_the_time_of_the_desktop_program() -> None:
    assert manager_module._CLOSE_STOP_S < 15 < process_module._STOP_WRITE_S


@asynccontextmanager
async def _client(config: HarnessConfig) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(config, auth_token=None)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        yield client


async def test_size_limit_and_delete_all(config: HarnessConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    _disk(monkeypatch, 100 * GB)
    data_dir = config.global_config_dir / "runtime"
    async with _client(config) as client:
        _put(data_dir, size=1000)
        state = (await client.get("/engine/read-chats")).json()
        assert state == {"engine_can": True, "used_bytes": 1000, "limit_bytes": 3814 * MIB, "problem": ""}
        saved = (await client.patch("/settings", json={"keep_read_chats": False, "keep_read_chats_gb": 2})).json()
        assert (saved["keep_read_chats"], saved["keep_read_chats_gb"]) == (False, 2)
        assert (await client.get("/engine/read-chats")).json()["limit_bytes"] == 1907 * MIB
        assert (await client.patch("/settings", json={"keep_read_chats_gb": 101})).status_code == 422
        preview = (await client.get("/library/settings", params={"model_id": "maker/tiny"})).json()
        assert not [a for a in preview["arguments"] if a["flag"] in FLAGS]
        assert (await client.delete("/engine/read-chats")).json()["used_bytes"] == 0
        _disk(monkeypatch, 1 * GB)
        assert (await client.get("/engine/read-chats")).json()["problem"] == read_chats.NO_ROOM


@pytest.mark.parametrize("what", ["session", "project"])
async def test_deleting_a_chat_or_project_empties_the_folder(config: HarnessConfig, tmp_path: Path, what: str) -> None:
    data_dir = config.global_config_dir / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    async with _client(config) as client:
        made = await client.post("/sessions", json={"workspace_root": str(project), "active_model_id": "maker/tiny"})
        assert made.status_code == 200, made.text
        session_id = made.json()["id"]
        _put(data_dir)
        assert (await client.delete("/sessions/nothing-here")).status_code == 404
        assert _left(data_dir) == ["old.bin"]
        if what == "session":
            assert (await client.delete(f"/sessions/{session_id}")).status_code == 200
        else:
            gone = await client.delete("/workspaces", params={"workspace_root": str(project)})
            assert gone.status_code == 200
        assert _left(data_dir) == []
