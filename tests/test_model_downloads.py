"""Tests for downloading models: pause, continue, damaged and changed files, a full disk, and safe names."""

import asyncio
import errno
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from harnass.config import HarnessConfig
from harnass.runtime import downloads
from harnass.runtime.downloads import Download, DownloadError, usable_folder
from harnass.runtime.hub import HubClient, HubError, HubFile, ModelDetails, read_options
from harnass.runtime.manager import EngineManager
from harnass.server import create_app
from tests.fakes import llama_server
from tests.fakes.hub import FakeHub
from tests.fakes.models import chat_model, model_bytes


REPO = "maker/Tiny-Talker-3B-GGUF"
FILE = "Tiny-Talker-3B-Q4_K_M.gguf"
MODEL = model_bytes(chat_model(), padding=5_000_000)
VISION = model_bytes({"general.architecture": "clip"}, padding=300_000)


@pytest.fixture(autouse=True)
def no_long_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Try again at once after a lost connection, and pretend that the disk is large."""
    monkeypatch.setattr(downloads, "_WAITS_S", (0.01, 0.01))
    monkeypatch.setattr(downloads, "free_bytes", lambda _folder: 10**12)


@pytest.fixture
def hub() -> Iterator[FakeHub]:
    with FakeHub() as fake:
        fake.add(REPO, {FILE: MODEL, "mmproj-F16.gguf": VISION})
        yield fake


@pytest.fixture
def config(hub: FakeHub, tmp_path: Path) -> HarnessConfig:
    return HarnessConfig(
        workspace_root=tmp_path,
        global_config_dir=tmp_path / "config",
        model_folders=[],
        custom_engines=[llama_server.__file__],
        default_engine=llama_server.__file__,
        hub_url=hub.url,
    )


@pytest.fixture
async def manager(config: HarnessConfig, tmp_path: Path) -> AsyncIterator[EngineManager]:
    made = EngineManager(config, home=tmp_path)
    yield made
    await made.close()


def _folder(manager: EngineManager, repo: str = REPO) -> Path:
    return manager.download_folder() / repo


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


async def _until(item: Download, *states: str) -> Download:
    async with asyncio.timeout(20):
        while item.state not in (states or ("done", "failed")):
            await asyncio.sleep(0.01)
    return item


async def _some_of(item: Download, share: float = 0.2) -> None:
    async with asyncio.timeout(20):
        while item.received < item.size * share:
            await asyncio.sleep(0.005)


async def test_a_downloaded_model_is_in_the_library_and_can_be_loaded(manager: EngineManager, hub: FakeHub) -> None:
    item = await _until(await manager.model_downloads.start(REPO, FILE))
    assert (item.state, item.error, item.received) == ("done", "", len(MODEL) + len(VISION))
    assert _names(_folder(manager)) == [FILE, "mmproj-F16.gguf"]
    assert (_folder(manager) / FILE).read_bytes() == MODEL
    [model] = manager.library.models
    assert (model.id, model.name, model.publisher) == ("maker/tiny-talker-3b", "Tiny Talker 3B", "maker")
    assert item.model_id == model.id and Path(model.vision_path or "").name == "mmproj-F16.gguf"
    await manager.load(model.id, force=True)
    async with asyncio.timeout(10):
        while manager.status().state != "ready":
            await asyncio.sleep(0.02)
    # A neutral name, no account, and nothing about this computer
    for _, headers in hub.asked:
        assert headers["user-agent"] == "harnassLLM"
        assert not {"authorization", "cookie", "referer", "from"} & headers.keys()


async def test_goes_on_by_itself_when_the_connection_breaks(manager: EngineManager, hub: FakeHub) -> None:
    hub.drops = [2_000_000, 1_500_000, 0]
    item = await _until(await manager.model_downloads.start(REPO, FILE))
    assert (item.state, item.error) == ("done", "")
    assert (_folder(manager) / FILE).read_bytes() == MODEL
    first, second, third, fourth, vision = hub.fetched()
    assert first is None and vision is None
    starts = [int((r or "").removeprefix("bytes=").rstrip("-")) for r in (second, third, fourth)]
    assert 0 < starts[0] <= 2_000_000 < starts[1] <= 3_500_000 and starts[1] == starts[2]


async def test_gives_up_after_a_while_without_internet_and_keeps_what_is_there(
    manager: EngineManager, hub: FakeHub
) -> None:
    hub.drops = [3_000_000]
    item = await manager.model_downloads.start(REPO, FILE)
    await _some_of(item)
    hub.offline = True
    await _until(item)
    assert item.state == "failed" and "connection was lost" in item.error and item.received > 0
    assert [n.endswith(".part") for n in _names(_folder(manager))] == [True]
    assert manager.library.models == []  # an unfinished file is no model
    hub.offline = False
    await _until(await manager.model_downloads.resume(item.id))
    assert item.state == "done" and (hub.fetched()[1] or "").startswith("bytes=")


async def test_can_be_paused_and_goes_on_after_the_app_was_closed(
    manager: EngineManager, hub: FakeHub, config: HarnessConfig, tmp_path: Path
) -> None:
    hub.bytes_per_second = 4_000_000
    item = await manager.model_downloads.start(REPO, FILE)
    await _some_of(item)
    await manager.model_downloads.pause(item.id)
    assert item.state == "paused"
    stopped_at = item.received
    await asyncio.sleep(0.1)
    assert item.received == stopped_at and 0 < stopped_at < len(MODEL)

    await manager.model_downloads.resume(item.id)
    async with asyncio.timeout(20):
        while not (shown := manager.model_downloads.items()[0]).speed:
            await asyncio.sleep(0.02)
    assert 500_000 < shown.speed < 20_000_000 and shown.seconds_left is not None
    await manager.close()  # the app is closed while it runs

    asked = len(hub.asked)
    again = EngineManager(config, home=tmp_path)
    try:
        [saved] = again.model_downloads.items()
        assert (saved.state, saved.name, saved.label) == ("paused", "Tiny Talker 3B", "Q4_K_M")
        assert saved.received >= stopped_at
        await asyncio.sleep(0.1)
        assert len(hub.asked) == asked  # nothing is asked before the user wants it
        hub.bytes_per_second = 0
        await _until(await again.model_downloads.resume(saved.id))
        assert saved.state == "done" and (_folder(again) / FILE).read_bytes() == MODEL
        assert int((hub.fetched()[-2] or "bytes=0-")[6:-1]) >= stopped_at
    finally:
        await again.close()


async def test_a_damaged_file_never_becomes_a_model(manager: EngineManager, hub: FakeHub) -> None:
    hub.damaged = set(hub.files)
    item = await _until(await manager.model_downloads.start(REPO, FILE))
    assert item.state == "failed" and "damaged" in item.error
    assert _names(_folder(manager)) == [] and item.received == 0
    hub.damaged = set()
    await _until(await manager.model_downloads.resume(item.id))
    assert item.state == "done" and (_folder(manager) / FILE).read_bytes() == MODEL


async def test_starts_over_when_the_server_cannot_go_on_in_the_middle(manager: EngineManager, hub: FakeHub) -> None:
    hub.can_continue = False
    hub.drops = [2_000_000]
    item = await _until(await manager.model_downloads.start(REPO, FILE))
    assert item.state == "done" and (_folder(manager) / FILE).read_bytes() == MODEL


async def test_a_changed_file_on_the_server_is_noticed(manager: EngineManager, hub: FakeHub) -> None:
    hub.drops = [2_000_000, 0, 0, 0]
    item = await _until(await manager.model_downloads.start(REPO, FILE))
    assert item.state == "failed"
    newer = model_bytes(chat_model(**{"general.size_label": "3B"}), padding=5_100_000)
    revision = hub.add(REPO, {FILE: newer, "mmproj-F16.gguf": VISION})
    await _until(await manager.model_downloads.resume(item.id))
    assert item.state == "failed" and "no longer on Hugging Face" in item.error  # the old version is gone
    await _until(await manager.model_downloads.resume(item.id))
    assert (item.state, item.revision) == ("done", revision)
    assert (_folder(manager) / FILE).read_bytes() == newer
    assert _names(_folder(manager)) == [FILE, "mmproj-F16.gguf"]  # nothing of the old one is left


async def test_does_not_start_what_would_fill_the_disk(
    manager: EngineManager, hub: FakeHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(downloads, "free_bytes", lambda _folder: downloads.RESERVE_BYTES + len(MODEL))
    with pytest.raises(DownloadError, match=r"needs 5 MB, but only 3\.0 GB are free .* 3\.0 GB stay free"):
        await manager.model_downloads.start(REPO, FILE)
    assert manager.model_downloads.items() == [] and hub.fetched() == []

    # What another download still needs counts too
    monkeypatch.setattr(downloads, "free_bytes", lambda _folder: downloads.RESERVE_BYTES + 6_000_000)
    hub.add("maker/Second-3B-GGUF", {"Second-3B-Q4_0.gguf": MODEL})
    hub.bytes_per_second = 1_000_000
    first = await manager.model_downloads.start(REPO, FILE)
    with pytest.raises(DownloadError, match="other downloads still need"):
        await manager.model_downloads.start("maker/Second-3B-GGUF", "Second-3B-Q4_0.gguf")
    await manager.model_downloads.remove(first.id)
    await manager.model_downloads.start("maker/Second-3B-GGUF", "Second-3B-Q4_0.gguf")


async def test_a_disk_that_fills_up_meanwhile_stops_the_download(
    manager: EngineManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = downloads._PartFile.write

    def full(self: Any, block: bytes) -> None:
        if self.size > 2_000_000:
            raise OSError(errno.ENOSPC, "No space left on device")
        write(self, block)

    monkeypatch.setattr(downloads._PartFile, "write", full)
    item = await _until(await manager.model_downloads.start(REPO, FILE))
    assert item.state == "failed" and item.error.startswith("The disk is full") and item.received > 0
    monkeypatch.setattr(downloads._PartFile, "write", write)
    monkeypatch.setattr(downloads, "_DISK_CHECK_EVERY", 1)
    space = iter([10**12, 10**12, 10**8])
    monkeypatch.setattr(downloads, "free_bytes", lambda _folder: next(space, 10**8))
    await _until(await manager.model_downloads.resume(item.id))
    assert item.state == "failed" and "almost full" in item.error
    monkeypatch.setattr(downloads, "free_bytes", lambda _folder: 10**12)
    await _until(await manager.model_downloads.resume(item.id))
    assert item.state == "done" and (_folder(manager) / FILE).read_bytes() == MODEL


@pytest.mark.parametrize(
    "path",
    [
        "../../escape.gguf", "/etc/escape.gguf", "a/../../../escape.gguf", "..\\escape.gguf", "~/escape.gguf",
        ".hidden.gguf", "-rf.gguf", "C:escape.gguf", "a//escape.gguf", "line\nbreak.gguf", "\x00.gguf",
        "x" * 300 + ".gguf", "install.sh", "model.gguf.py", "model.safetensors",
    ],
)
async def test_file_names_from_the_internet_cannot_leave_the_folder(
    manager: EngineManager, hub: FakeHub, path: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    hub.add("maker/Trap-3B-GGUF", {path: MODEL})
    assert (await manager.hub.details("maker/Trap-3B-GGUF")).options == []
    with pytest.raises(DownloadError, match="no longer on Hugging Face"):
        await manager.model_downloads.start("maker/Trap-3B-GGUF", path)

    # Even if such a name got this far, it would not be written
    file = HubFile(path=path, size=5, sha256="0" * 64)
    [option] = read_options([file.model_copy(update={"path": "Trap-Q4_0.gguf"})])
    trap = ModelDetails(repo="maker/Trap", name="Trap", publisher="maker", revision="a" * 40, options=[option])
    option.id, option.files = path, [file]

    async def details(_self: HubClient, _repo: str, *, fresh: bool = False) -> ModelDetails:
        return trap

    monkeypatch.setattr(HubClient, "details", details)
    with pytest.raises(DownloadError, match="not safe"):
        await manager.model_downloads.start("maker/Trap", path)
    assert [p for p in tmp_path.rglob("*") if p.suffix in (".part", ".sh", ".py") or "escape" in p.name] == []


@pytest.mark.parametrize("repo", ["../..", "maker/..", "maker", "a/b/c", "maker/../x", "", "a/b?x=1", "maker/a b"])
async def test_only_real_names_of_models_are_asked_for(manager: EngineManager, hub: FakeHub, repo: str) -> None:
    with pytest.raises(HubError):
        await manager.model_downloads.start(repo, FILE)
    assert hub.asked == []


async def test_a_link_out_of_the_model_folder_is_not_followed(manager: EngineManager, tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir()
    manager.download_folder().mkdir(parents=True)
    (manager.download_folder() / "maker").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(DownloadError, match="not safe"):
        await manager.model_downloads.start(REPO, FILE)
    assert _names(tmp_path / "elsewhere") == []


async def test_asking_twice_downloads_once(manager: EngineManager, hub: FakeHub) -> None:
    hub.bytes_per_second = 20_000_000
    ways = manager.model_downloads
    first, second = await asyncio.gather(ways.start(REPO, FILE), ways.start(REPO, FILE))
    assert first is second and await ways.start(REPO, FILE) is first
    await _until(first)
    assert len(hub.fetched()) == 2  # the model and its vision file
    with pytest.raises(DownloadError, match="You already have this one"):
        await ways.start(REPO, FILE)
    assert len(ways.items()) == 1


async def test_a_file_that_is_just_being_written_is_not_unsafe(
    manager: EngineManager, hub: FakeHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows gives the place of such a file as `//?/C:/...`, which lies in no folder. GitHub's computers showed it."""
    real = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: Path("/?/C") / self.name if self.suffix == ".gguf" else real(self, strict))
    item = await manager.model_downloads.start(REPO, FILE)
    monkeypatch.undo()
    await _until(item)


async def test_another_file_with_the_same_name_is_never_replaced(manager: EngineManager, hub: FakeHub) -> None:
    mine = _folder(manager) / FILE
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"my own work")
    with pytest.raises(DownloadError, match="already another file with this name"):
        await manager.model_downloads.start(REPO, FILE)
    assert mine.read_bytes() == b"my own work" and hub.fetched() == []


async def test_two_versions_share_the_vision_file(manager: EngineManager, hub: FakeHub) -> None:
    other = "Tiny-Talker-3B-Q8_0.gguf"
    hub.add(REPO, {FILE: MODEL, other: MODEL + b"\0" * 9, "mmproj-F16.gguf": VISION})
    hub.bytes_per_second = 30_000_000
    ways = manager.model_downloads
    first, second = await ways.start(REPO, FILE), await ways.start(REPO, other)
    await _until(first)
    await _until(second)
    assert (first.state, second.state) == ("done", "done")
    assert len(hub.fetched()) == 3
    assert {m.id for m in manager.library.models} == {"maker/tiny-talker-3b@q4_k_m", "maker/tiny-talker-3b@q8_0"}


async def test_cancelling_deletes_what_it_wrote_and_nothing_else(manager: EngineManager, hub: FakeHub) -> None:
    neighbour = _folder(manager) / "notes.txt"
    neighbour.parent.mkdir(parents=True)
    neighbour.write_text("mine", encoding="utf-8")
    hub.bytes_per_second = 4_000_000
    item = await manager.model_downloads.start(REPO, FILE)
    await _some_of(item)
    await manager.model_downloads.remove(item.id)
    assert _names(_folder(manager)) == ["notes.txt"] and manager.model_downloads.items() == []

    neighbour.unlink()
    hub.bytes_per_second = 0
    item = await _until(await manager.model_downloads.start(REPO, FILE))
    await manager.model_downloads.remove(item.id)  # finished: only the entry goes away
    assert _names(_folder(manager)) == [FILE, "mmproj-F16.gguf"]


async def test_joins_all_parts_of_a_split_model(manager: EngineManager, hub: FakeHub) -> None:
    parts = {
        "Q4_K_M/Big-9B-Q4_K_M-00001-of-00002.gguf": MODEL,
        "Q4_K_M/Big-9B-Q4_K_M-00002-of-00002.gguf": b"x" * 400_000,
        "mmproj-BF16.gguf": VISION,
    }
    hub.add("maker/Big-9B-GGUF", parts)
    item = await _until(await manager.model_downloads.start("maker/Big-9B-GGUF", next(iter(parts))))
    [model] = manager.library.models
    assert (item.state, item.model_id, model.problem) == ("done", "maker/big-9b", "")
    assert model.size_bytes == len(MODEL) + 400_000 and model.vision_path


async def test_a_model_that_needs_an_account_is_explained(manager: EngineManager, hub: FakeHub) -> None:
    hub.add("maker/Closed-3B-GGUF", {"Closed-3B-Q4_0.gguf": MODEL}, gated="manual")
    with pytest.raises(DownloadError, match="sign in on Hugging Face .* web page"):
        await manager.model_downloads.start("maker/Closed-3B-GGUF", "Closed-3B-Q4_0.gguf")
    # Closed in the time between looking and downloading
    hub.drops = [0, 0, 0]
    item = await _until(await manager.model_downloads.start(REPO, FILE))
    hub.models[REPO]["gated"] = "auto"
    await _until(await manager.model_downloads.resume(item.id))
    assert item.state == "failed" and "sign in" in item.error


async def test_the_interface_can_do_all_of_it(config: HarnessConfig, hub: FakeHub, tmp_path: Path) -> None:
    app = create_app(config, auth_token=None)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t"
    ) as c:
        assert (await c.get("/downloads")).json()["items"] == [] and hub.asked == []
        assert (await c.post("/downloads", json={"repo": REPO, "option": "x.gguf"})).status_code == 409
        assert (await c.post("/downloads", json={"repo": "maker/Gone", "option": FILE})).status_code == 404
        hub.bytes_per_second = 4_000_000
        [item] = (await c.post("/downloads", json={"repo": REPO, "option": FILE})).json()["items"]
        address = f"/downloads/{item['id']}"
        assert (await c.post(f"{address}/pause")).json()["items"][0]["state"] == "paused"
        assert (await c.post(f"{address}/continue")).json()["items"][0]["state"] == "running"
        assert (await c.delete(address)).json()["items"] == []
        assert (await c.post(f"{address}/pause")).status_code == 409

        # Another folder can be chosen, and the app's own one stays in the library
        own = Path((await c.get("/library")).json()["download_folder"])
        assert own == tmp_path / "config" / "runtime" / "models"
        chosen = tmp_path / "my models"
        assert (await c.patch("/settings", json={"download_folder": "models"})).status_code == 422
        saved = (await c.patch("/settings", json={"download_folder": str(chosen)})).json()
        assert saved["download_folder"] == str(chosen) and chosen.is_dir()
        hub.bytes_per_second = 0
        await c.post("/downloads", json={"repo": REPO, "option": FILE})
        async with asyncio.timeout(20):
            while (answer := (await c.get("/downloads")).json())["items"][0]["state"] != "done":
                await asyncio.sleep(0.02)
        assert answer["folder"] == str(chosen) and (chosen / REPO / FILE).is_file()
        library = (await c.get("/library")).json()
        assert [m["id"] for m in library["models"]] == [answer["items"][0]["model_id"]] == ["maker/tiny-talker-3b"]
        assert library["folders"] == []  # it is shown on its own
        assert (await c.patch("/settings", json={"download_folder": ""})).json()["download_folder"] == ""


def test_a_folder_that_cannot_be_used_is_explained(tmp_path: Path) -> None:
    assert usable_folder(f" {tmp_path / 'new'} ") == tmp_path / "new"
    (tmp_path / "file").write_text("", encoding="utf-8")
    with pytest.raises(DownloadError, match="cannot be made"):
        usable_folder(str(tmp_path / "file" / "inside"))
    with pytest.raises(DownloadError, match="whole path"):
        usable_folder("models")
