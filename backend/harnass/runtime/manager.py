"""The built-in engine as the rest of the app sees it: models, settings, and one loaded model."""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel

from harnass.config import HarnessConfig
from harnass.runtime import read_chats
from harnass.runtime.downloads import DownloadError, DownloadManager
from harnass.runtime.engines import (
    Engine,
    EngineError,
    EngineRegistry,
    KIND_NAMES,
    graphics_memory,
)
from harnass.runtime.hub import HubClient, Room
from harnass.runtime.library import LibraryModel, ModelLibrary, default_model_folders
from harnass.runtime.load_settings import (
    LaunchPlan,
    LoadSettings,
    SettingsProblem,
    SettingsStore,
    plan_launch,
)
from harnass.runtime.official import OfficialEngines, OfficialOverview
from harnass.runtime.process import EngineProcess
from harnass.runtime.system import CpuMeter, read_memory
from harnass.runtime.tuning import TuningStatus, everyday_seconds, measure, ways_to_run


_MIB = 1024 * 1024
_ESTIMATE_TIMEOUT_S = 20.0
# The desktop program gives the whole backend 15 seconds to end (STOP_LIMIT in lib.rs)
_CLOSE_STOP_S = 12.0
_AUTO_UPDATE_EVERY_S = 24 * 3600
_AUTO_UPDATE_LOOK_S = 600
_FIT_DONE_RE = re.compile(r"fitting params to (?:free|device) memory took|(?:un)?successfully fit params|failed to fit")
_DEVICE_ROW_RE = re.compile(
    r"\|\s+- (?P<name>.+?)\s+\|\s+\d+ =\s+(?P<free>\d+) \+ \(\s*(?P<self>\d+) =\s+"
    r"(?P<model>\d+) \+\s+(?P<context>\d+) \+\s+(?P<compute>\d+)\)"
)
_HOST_ROW_RE = re.compile(
    r"\|\s+- Host\s+\|\s+(?P<self>\d+) =\s+(?P<model>\d+) \+\s+(?P<context>\d+) \+\s+(?P<compute>\d+)"
)


class EngineStatus(BaseModel):
    """What the built-in engine is doing."""

    state: Literal["empty", "loading", "ready", "sleeping", "failed"] = "empty"
    model_id: str = ""
    model_name: str = ""
    progress: float | None = None
    context_length: int | None = None
    engine: str = ""
    engine_kind: str = ""
    error: str = ""
    # Settings this engine version does not know, so they had no effect
    ignored: list[str] = []


class ReadChats(BaseModel):
    """The read chats that the engine keeps on the disk."""

    engine_can: bool  # whether the engine in use is able to
    used_bytes: int
    limit_bytes: int  # what the engine gets: the chosen size, or less on a full disk
    problem: str = ""  # why none are kept although the engine could


class MemoryEstimate(BaseModel):
    """How much memory a model will need, in bytes, as worked out by the engine."""

    gpu: int
    computer: int
    vision: int
    total: int
    # What is free now, plus what the loaded model gives back
    available: int
    fits: bool


class EngineDownloadStatus(BaseModel):
    """Progress of downloading an official engine."""

    running: bool = False
    version: str = ""
    received: int = 0
    size: int = 0
    error: str = ""
    build: str = ""  # which row of the official builds
    finished: int = 0  # counts the downloads that ended, so the interface reads the list again


class EngineManager:
    """Finds models and engines, and keeps at most one model loaded."""

    def __init__(self, config: HarnessConfig, *, home: Path | None = None) -> None:
        self._config = config
        self._home = home
        self.data_dir = config.global_config_dir.expanduser().resolve() / "runtime"
        read_chats.empty_if_noted(self.data_dir)  # the app may have ended before its engine did
        self.library = ModelLibrary(self.folders, self.data_dir / "library.json")
        self.registry = EngineRegistry(self.data_dir, home)
        self.settings = SettingsStore(self.data_dir / "model_settings.json")
        self.official = OfficialEngines(
            config,
            self.registry,
            self.data_dir,
            running=lambda: self.process.engine.path if self.process else "",
            chosen_by_models=self.settings.chosen_engines,
        )
        self.cpu = CpuMeter()
        self.download = EngineDownloadStatus()
        self.tuning = TuningStatus()
        self.hub = HubClient(config.hub_url)
        self.model_downloads = DownloadManager(
            self.hub, self.download_folder, self.data_dir / "downloads.json", self._take_in
        )
        self._graphics: dict[str, int] = {}
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5))
        self._status = EngineStatus()
        self._process: EngineProcess | None = None
        self._stopping: EngineProcess | None = None
        self._loader: asyncio.Task[None] | None = None
        self._downloader: asyncio.Task[None] | None = None
        self._updater: asyncio.Task[None] | None = None
        self._tuner: asyncio.Task[None] | None = None
        self._scan: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        # Settings the user chose for one load only: model key, settings, and whether it may fill the memory
        self._once: tuple[str, LoadSettings, bool] | None = None
        # The settings the engine was last started with
        self._used = LoadSettings()
        self._changed = asyncio.Event()
        # The loaded model guesses ahead with App Engram, which can be switched per answer
        self.uses_engram = False

    # ------------------------------------------------------------ models and engines

    def chosen_folders(self) -> list[Path]:
        """Return the folders that the user wants to look for models in."""
        chosen = self._config.model_folders
        if chosen is None:
            return default_model_folders(self._home)
        return [Path(f).expanduser() for f in chosen]

    def download_folder(self) -> Path:
        """Return the folder that new models are saved in."""
        chosen = self._config.download_folder
        return Path(chosen).expanduser() if chosen else self.data_dir / "models"

    def folders(self) -> list[Path]:
        """Return all folders with models: the chosen ones, and those with downloads of the app."""
        folders = self.chosen_folders()
        for own in (self.data_dir / "models", self.download_folder()):
            if not any(own.is_relative_to(f) for f in folders):
                folders = [*folders, own]
        return folders

    async def _take_in(self, path: Path) -> str:
        """Add a downloaded model to the library and return its ID there."""
        await self.rescan()
        return next((m.id for m in self.library.models if m.path == str(path)), "")

    async def scanned(self) -> None:
        """Make sure models and engines were looked up at least once."""
        if self._scan is None:
            self._scan = asyncio.create_task(self._scan_all())
        await asyncio.shield(self._scan)

    async def rescan(self) -> None:
        """Look for models and engines again."""
        if self._scan is not None and not self._scan.done():
            await asyncio.shield(self._scan)
        self._scan = None
        await self.scanned()

    async def _scan_all(self) -> None:
        await asyncio.gather(
            asyncio.to_thread(self.library.scan), self.registry.scan(self._config.custom_engines)
        )

    def model(self, model_id: str) -> LibraryModel:
        """Return a model by ID, or explain why it cannot be used."""
        found = self.library.find(model_id)
        if found is None:
            raise EngineError(f"The model {model_id} is not in your model folders.")
        if found.problem:
            raise EngineError(f"{found.name} cannot be loaded. {found.problem}")
        return found

    def chosen_engine(self) -> str:
        """Return the engine the user chose for all models, empty for the best one."""
        return self._config.default_engine

    def engine_for(self, settings: LoadSettings) -> Engine:
        """Return the engine a model is loaded with."""
        return self.registry.choose(settings.engine or self._config.default_engine)

    def plan(self, model: LibraryModel, settings: LoadSettings, *, keep_chats: bool = True) -> LaunchPlan:
        """Work out the arguments for loading a model. A trial run keeps no chats."""
        draft = self.library.find(settings.draft_model) if settings.draft_model else None
        try:
            return plan_launch(
                model,
                settings,
                self.engine_for(settings),
                data_dir=self.data_dir,
                draft_path=draft.path if draft else settings.draft_model,
                read_chats_gb=self._config.keep_read_chats_gb if keep_chats and self._config.keep_read_chats else 0,
            )
        except SettingsProblem as exc:
            raise EngineError(str(exc)) from exc

    # ------------------------------------------------------------ loading

    @property
    def process(self) -> EngineProcess | None:
        """The running engine, if a model is loaded."""
        return self._process if self._process and self._process.running else None

    def context_of(self, model_id: str) -> int | None:
        """Return the context a model runs with, or the one it would be loaded with."""
        if self._status.model_id == model_id and self._status.context_length:
            return self._status.context_length
        try:
            model = self.model(model_id)
            once = self._once if self._once and self._once[0] == model.key else None
            return self.plan(model, once[1] if once else self.settings.get(model.key).load).context_length
        except EngineError:
            return None

    def status(self) -> EngineStatus:
        """Return what the engine is doing right now."""
        return self._status

    def _set(self, status: EngineStatus) -> None:
        self._status = status
        self._changed.set()
        self._changed = asyncio.Event()

    async def load(
        self, model_id: str, *, again: bool = True, force: bool = False, settings: LoadSettings | None = None
    ) -> None:
        """Start loading a model with its saved settings. The one loaded before is replaced.

        With `again=False`, nothing happens if the model is already there or on its way. A model
        that does not fit into the free memory is refused unless `force` is set.

        `settings` hold for this time only and are not saved. They stay when the app starts the
        same model again by itself, until another load or an unload.
        """
        await self.scanned()
        model = self.model(model_id)
        once = None if settings is None else (model.key, settings, force)
        if not again and self._once and self._once[0] == model.key:
            once = self._once
            force = force or once[2]
        settings = once[1] if once else self.settings.get(model.key).load
        plan = self.plan(model, settings)
        engine = self.engine_for(settings)
        async with self._lock:
            current = self._status
            if not again and current.model_id == model.id and current.state not in ("empty", "failed"):
                return
            if not force:
                self._check_memory(model, settings)
            await self._stop_current()
            self._once, self._used = once, settings
            process = EngineProcess(engine, plan.command_line(), self.data_dir / "engine.log")
            self._process = process
            self.uses_engram = any(
                a.flag == "--lookup-cache-dynamic" and not a.by_hand for a in plan.arguments
            )
            raw_kind = KIND_NAMES.get(engine.kind, "")
            engine_kind = "CPU" if settings.gpu_layers == 0 or engine.kind == "cpu" else raw_kind
            self._set(
                EngineStatus(
                    state="loading",
                    model_id=model.id,
                    model_name=model.name,
                    context_length=plan.context_length,
                    engine=engine.name,
                    engine_kind=engine_kind,
                    ignored=plan.unknown,
                )
            )
            self._loader = asyncio.create_task(self._run(process))

    async def _run(self, process: EngineProcess) -> None:
        """Load a model, then watch over the engine until it ends."""

        def show(progress: float) -> None:
            if self._process is process and self._status.state == "loading":
                self._set(self._status.model_copy(update={"progress": round(min(1.0, progress), 3)}))

        try:
            await process.start()
            await process.wait_until_ready(self._client, show)
            context = await self._read_context(process)
            update = {"state": "ready", "progress": None}
            self._set(self._status.model_copy(update=update | ({"context_length": context} if context else {})))
            while process.running:
                await asyncio.sleep(2)
                await self._notice_sleep(process)
                # A sleeping engine has written its chats, the deleted ones too
                if self._status.state == "sleeping" and read_chats.waits_to_be_emptied(self.data_dir):
                    read_chats.empty_if_noted(self.data_dir)
            problem = await process.failure()
        except EngineError as exc:
            problem = str(exc)
        if not process.running:
            read_chats.empty_if_noted(self.data_dir)
        if self._process is process:
            self._process = None
            self._set(self._status.model_copy(update={"state": "failed", "progress": None, "error": problem}))

    async def _properties(self, process: EngineProcess) -> dict[str, object]:
        with contextlib.suppress(httpx.HTTPError, ValueError):
            response = await self._client.get(f"{process.url}/props", headers=process.headers)
            data = response.json()
            return data if isinstance(data, dict) else {}
        return {}

    async def _read_context(self, process: EngineProcess) -> int | None:
        """Ask how much text really fits. The engine may have made it smaller to save memory."""
        standard = (await self._properties(process)).get("default_generation_settings")
        size = standard.get("n_ctx") if isinstance(standard, dict) else None
        return size if isinstance(size, int) else None

    async def _notice_sleep(self, process: EngineProcess) -> None:
        """An idle engine frees its memory and loads again with the next message."""
        asleep = (await self._properties(process)).get("is_sleeping") is True
        state = "sleeping" if asleep else "ready"
        if self._process is process and self._status.state in ("ready", "sleeping") and self._status.state != state:
            self._set(self._status.model_copy(update={"state": state}))

    async def prepare(self, model_id: str) -> AsyncIterator[EngineStatus]:
        """Make sure a model is ready to answer, reporting on the way if it has to be loaded."""
        await self.load(model_id, again=False)
        model = self.model(model_id)
        while True:
            changed = self._changed
            status = self._status
            if status.model_id != model.id:
                raise EngineError("Another model was loaded in the meantime.")
            if status.state in ("ready", "sleeping"):
                return
            if status.state != "loading":
                raise EngineError(status.error or "The model was unloaded.")
            yield status
            await changed.wait()

    def in_use(self, model_id: str) -> LoadSettings | None:
        """Return the settings the model is running with, if it is loaded or on its way."""
        status = self._status
        running = status.model_id == model_id and status.state not in ("empty", "failed")
        return self._used if running else None

    async def unload(self, *, at_most_s: float | None = None) -> None:
        """Free the memory of the loaded model."""
        async with self._lock:
            await self._stop_current(at_most_s)
            self._once = None
            self._set(EngineStatus())

    async def _stop_current(self, at_most_s: float | None = None) -> None:
        process, self._process = self._process, None
        self._stopping = process
        if self._loader is not None:
            self._loader.cancel()
            await asyncio.wait({self._loader})
            self._loader = None
        if process is not None:
            await process.stop(at_most_s=at_most_s)
            self._stopping = None
        read_chats.empty_if_noted(self.data_dir)

    # ------------------------------------------------------------ read chats on the disk

    def forget_read_chats(self) -> None:
        """Delete the read chats on the disk, and once more when the running engine has ended."""
        read_chats.empty(self.data_dir)
        if self._process is not None or self._stopping is not None:
            read_chats.empty_again_later(self.data_dir)

    async def read_chats(self) -> ReadChats:
        """Say how much room the read chats take, and whether new ones can be kept."""
        await self.scanned()
        try:
            engine = self.engine_for(LoadSettings())
        except EngineError:
            engine = None
        limit = read_chats.limit_bytes(self.data_dir, self._config.keep_read_chats_gb)
        return ReadChats(
            engine_can=engine is not None and all(engine.knows(flag) for flag in read_chats.FLAGS),
            used_bytes=read_chats.used_bytes(self.data_dir),
            limit_bytes=limit,
            problem="" if limit else read_chats.NO_ROOM,
        )

    # ------------------------------------------------------------ memory

    async def estimate(self, model_id: str, settings: LoadSettings) -> MemoryEstimate:
        """Ask the engine how much memory a model needs. It stops before loading anything."""
        await self.scanned()
        model = self.model(model_id)
        plan = self.plan(model, settings, keep_chats=False)
        process = EngineProcess(
            self.engine_for(settings), plan.command_line(), self.data_dir / "estimate.log"
        )
        try:
            await process.start("--verbosity", "4")
            if await process.wait_for_line(_FIT_DONE_RE, _ESTIMATE_TIMEOUT_S) is None:
                raise EngineError(
                    await process.failure() if not process.running else "The engine did not report its memory."
                )
        finally:
            await process.kill()
        gpu, computer = read_memory_table(list(process.lines))
        vision = Path(model.vision_path).stat().st_size if model.vision_path and settings.use_vision else 0
        total = gpu + computer + vision
        available, _ = self._free_memory()
        return MemoryEstimate(
            gpu=gpu,
            computer=computer,
            vision=vision,
            total=total,
            available=available,
            fits=total <= available,
        )

    async def room(self) -> Room:
        """Return how much memory there is for a model, as far as the computer and the engine say."""
        await self.scanned()
        free, total = self._free_memory()
        with contextlib.suppress(EngineError):
            engine = self.engine_for(LoadSettings())
            if engine.path not in self._graphics:
                self._graphics[engine.path] = await graphics_memory(engine)
            return Room(free=free, total=total, graphics=self._graphics[engine.path])
        return Room(free=free, total=total)

    def _free_memory(self) -> tuple[int, int]:
        """Return the memory a model could use now, and all there is, in bytes."""
        memory = read_memory()
        return min(memory.total, memory.available + self._held_by_loaded_model()), memory.total

    def _check_memory(self, model: LibraryModel, settings: LoadSettings) -> None:
        """Refuse a model whose files alone are larger than the free memory.

        With Memory-map chosen the files stay on the disk, so that is slow but no reason to refuse.
        """
        if settings.load_mode == "mmap":
            return
        need = model.size_bytes
        if model.vision_path and settings.use_vision:
            need += Path(model.vision_path).stat().st_size
        free, total = self._free_memory()
        if total and need > free:
            raise EngineError(
                f"{model.name} needs at least {need / 1e9:.1f} GB, but only {free / 1e9:.1f} GB are free. "
                "Close other programs or choose a smaller model. With Memory-map (mmap) in its load settings "
                "it still loads, but it is read from the disk, which is slow."
            )

    def _held_by_loaded_model(self) -> int:
        loaded = self.library.find(self._status.model_id) if self.process else None
        return loaded.size_bytes if loaded and self._status.state == "ready" else 0

    # ------------------------------------------------------------ finding the fastest settings

    async def start_tuning(self, model_id: str) -> None:
        """Try a few ways to run a model and keep the fastest. Unloads the loaded model."""
        await self.scanned()
        model = self.model(model_id)
        if self._tuner is not None and not self._tuner.done():
            raise EngineError("The app is already looking for the fastest settings.")
        settings = self.settings.get(model.key).load
        engine = self.engine_for(settings)
        need = await self.estimate(model.id, settings)
        if not need.fits:
            raise EngineError(
                f"{model.name} needs {need.total / 1e9:.1f} GB, but only {need.available / 1e9:.1f} GB "
                "are free. Close other programs first, or choose a smaller model."
            )
        await self.unload()
        self.tuning = TuningStatus(
            running=True, model_id=model.id, trials=ways_to_run(model, gpu=engine.gpu)
        )
        self._tuner = asyncio.create_task(self._tune(model))

    async def stop_tuning(self) -> None:
        """Give up the search. Settings stay as they were."""
        if self._tuner is not None and not self._tuner.done():
            self._tuner.cancel()
            await asyncio.wait({self._tuner})

    async def _tune(self, model: LibraryModel) -> None:
        status = self.tuning
        saved = self.settings.get(model.key)
        try:
            async with self._lock:  # nothing else may load meanwhile
                for index, trial in enumerate(status.trials):
                    status.current = index
                    settings = saved.load.model_copy(update=trial.settings)
                    plan = self.plan(model, settings, keep_chats=False)
                    process = EngineProcess(
                        self.engine_for(settings), plan.command_line(), self.data_dir / "tuning.log"
                    )
                    try:
                        await process.start()
                        await process.wait_until_ready(self._client, lambda _: None)
                        trial.read_speed, trial.write_speed = await measure(self._client, process)
                        trial.seconds = everyday_seconds(trial.read_speed, trial.write_speed)
                    except EngineError as exc:
                        trial.problem = str(exc)
                    finally:
                        await process.kill()
            done = [(t.seconds, i) for i, t in enumerate(status.trials) if t.seconds is not None]
            if done:
                status.best = min(done)[1]
                best = saved.load.model_copy(update=status.trials[status.best].settings)
                self.settings.save(model.key, saved.model_copy(update={"load": best}))
            else:
                status.error = status.trials[0].problem if status.trials else "Nothing could be tried."
        except EngineError as exc:
            status.error = str(exc)
        finally:
            status.running = False

    # ------------------------------------------------------------ the official engine

    async def official_builds(self, *, refresh: bool = False) -> OfficialOverview:
        """Return the official builds, and which of them suits this computer."""
        await self.scanned()
        return await self.official.overview(self._client, refresh=refresh)

    def start_download(self, build: str = "", *, asked: bool = True) -> None:
        """Download an official engine in the background: the recommended one unless named."""
        if self._downloader is None or self._downloader.done():
            self.download = EngineDownloadStatus(running=True, build=build, finished=self.download.finished)
            self._downloader = asyncio.create_task(self._download(build, asked))

    async def engine_downloaded(self) -> None:
        """Wait until the engine that is being downloaded is there, or failed."""
        if self._downloader is not None:
            await asyncio.wait({self._downloader})

    async def _download(self, row_id: str, asked: bool) -> None:
        status = self.download
        try:
            await self.scanned()
            async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=15)) as client:
                build = await self.official.pick(client, row_id)
                status.build, status.version, status.size = build.id, build.version, build.size_bytes

                def progress(received: int) -> None:
                    status.received = received

                await self.official.install(client, build, progress, asked=asked)
        except (EngineError, DownloadError, OSError) as exc:
            status.error = str(exc)
        finally:
            status.running = False
            status.finished += 1

    async def change_engines(self, row_id: str, *, remove: bool) -> None:
        """Remove a downloaded engine, or go back to the version before."""
        await self.scanned()
        if self.download.running:
            raise EngineError("Wait until the download is done.")
        await (self.official.remove(row_id) if remove else self.official.go_back(row_id))

    async def update_by_itself(self) -> None:
        """Get a newer version of the official engine in use. Failing only leaves a line."""
        await self.scanned()
        build = await self.official.update_for_auto(self._client)
        if build is None or (self._downloader is not None and not self._downloader.done()):
            return
        self.start_download(build.id, asked=False)
        await self.engine_downloaded()
        if self.download.error:
            self.official.auto_problem = f"Updating by itself did not work: {self.download.error}"
            self.download.error = ""

    def watch_for_updates(self) -> None:
        """Once a day, update the engine by itself if the user wants that."""
        self._updater = asyncio.create_task(self._watch())

    async def _watch(self) -> None:
        looked = float("-inf")
        loop = asyncio.get_running_loop()
        while True:
            if self._config.engine_auto_update and loop.time() - looked >= _AUTO_UPDATE_EVERY_S:
                looked = loop.time()
                try:
                    await self.update_by_itself()
                except (EngineError, OSError) as exc:
                    self.official.auto_problem = f"Updating by itself did not work: {exc}"
            await asyncio.sleep(_AUTO_UPDATE_LOOK_S)

    async def close(self) -> None:
        """Stop everything. The engine never outlives the app."""
        await self.model_downloads.close()
        await self.hub.close()
        await self.stop_tuning()
        for task in (self._updater, self._downloader, self._scan):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.wait({task})
        await self.unload(at_most_s=_CLOSE_STOP_S)
        await self._client.aclose()


def read_memory_table(lines: list[str]) -> tuple[int, int]:
    """Read the engine's last memory table: bytes on the graphics chip and in the computer."""
    gpu = computer = 0
    fresh = False
    for line in lines:
        if "memory breakdown" in line:
            fresh = True  # a new table replaces the one before
        elif match := _DEVICE_ROW_RE.search(line):
            gpu = (0 if fresh else gpu) + int(match["self"]) * _MIB
            computer = 0 if fresh else computer
            fresh = False
        elif match := _HOST_ROW_RE.search(line):
            gpu = 0 if fresh else gpu
            computer = int(match["self"]) * _MIB
            fresh = False
    return gpu, computer
