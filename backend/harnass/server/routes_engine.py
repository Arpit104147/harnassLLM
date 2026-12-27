"""Routes for the built-in engine: models on disk, their settings, loading and downloading."""

from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from harnass.runtime.engines import EngineError
from harnass.runtime.library import LibraryModel, chat_template_of
from harnass.runtime.load_settings import (
    ArgumentOverride,
    LaunchArgument,
    LoadSettings,
    ModelSettings,
    SettingsProblem,
    parse_arguments,
)
from harnass.runtime.manager import (
    EngineDownloadStatus,
    EngineManager,
    EngineStatus,
    MemoryEstimate,
)
from harnass.runtime.official import OfficialOverview
from harnass.runtime.system import mapped_memory, process_memory, read_memory
from harnass.runtime.tuning import TuningStatus


class EngineInfo(BaseModel):
    """One copy of llama.cpp on this computer."""

    path: str
    name: str
    source: str
    version: str
    kind: str
    release: str
    gpu: bool
    problem: str


class SystemUse(BaseModel):
    """Memory in bytes and processor use in percent.

    `engine_mapped` is the part of `engine_memory` that mirrors the file of the model. `memory_used` leaves it out.
    """

    memory_total: int
    memory_used: int
    cpu_percent: float
    engine_memory: int = 0
    engine_mapped: int = 0
    engine_cpu_percent: float = 0


class EngineOverview(BaseModel):
    """What the engine is doing and how busy the computer is."""

    status: EngineStatus
    system: SystemUse
    download: EngineDownloadStatus
    tuning: TuningStatus


class EnginesResponse(BaseModel):
    """All engines, and the one used unless a model has its own."""

    engines: list[EngineInfo]
    active: str
    chosen: str  # empty when it is "the best one for this computer"
    best: str  # what that would be


class LibraryItem(LibraryModel):
    """A model on disk, with whether its load settings were changed."""

    changed: bool = False


class LibraryResponse(BaseModel):
    """All models in the chosen folders."""

    folders: list[str]
    # Where new models are saved. It is always looked through, like the app's own folder
    download_folder: str
    models: list[LibraryItem]


class PlannedArgument(BaseModel):
    """An argument the engine will be started with."""

    flag: str
    value: str
    by_hand: bool


class ModelSettingsResponse(BaseModel):
    """The settings of a model and what they mean for the engine."""

    settings: ModelSettings
    standard: ModelSettings
    arguments: list[PlannedArgument] = Field(default_factory=list)
    # The same without the arguments changed by hand: what there is to change or switch off
    app_arguments: list[PlannedArgument] = Field(default_factory=list)
    # Flags this engine version does not know
    unknown: list[str] = Field(default_factory=list)
    context_length: int | None = None
    problem: str = ""
    # What the model runs with right now, if it is loaded. It can differ from the saved settings
    in_use: LoadSettings | None = None
    threads: int = 1  # of this computer's processor


class LoadRequest(BaseModel):
    """Which model to load."""

    model_id: str
    force: bool = False  # even if it does not fit into the free memory
    settings: LoadSettings | None = None  # for this time only, nothing is saved


class PasteRequest(BaseModel):
    """Arguments copied from a command line."""

    model_id: str
    text: str = Field(max_length=20_000)


class TemplateResponse(BaseModel):
    """The chat template a model file comes with."""

    template: str


def build_engine_router(manager: EngineManager) -> APIRouter:
    """Create the routes for one engine manager."""
    router = APIRouter()

    def _find(model_id: str) -> LibraryModel:
        model = manager.library.find(model_id)
        if model is None:
            raise HTTPException(status_code=404, detail="This model is not in your model folders.")
        return model

    def _describe(model: LibraryModel, settings: ModelSettings) -> ModelSettingsResponse:
        response = ModelSettingsResponse(
            settings=settings, standard=ModelSettings(), in_use=manager.in_use(model.id), threads=os.cpu_count() or 1
        )
        def listed(arguments: list[LaunchArgument]) -> list[PlannedArgument]:
            return [PlannedArgument(flag=a.flag, value=a.value, by_hand=a.by_hand) for a in arguments]

        try:
            own = manager.plan(model, settings.load.model_copy(update={"arguments": []}))
            response.app_arguments = listed(own.arguments)
            plan = manager.plan(model, settings.load)
        except EngineError as exc:
            response.problem = str(exc)
            return response
        response.arguments = listed(plan.arguments)
        response.unknown = plan.unknown
        response.context_length = plan.context_length
        return response

    @router.get("/engine", response_model=EngineOverview)
    async def engine_overview() -> EngineOverview:
        """Return the state of the engine. Cheap enough to ask every second."""
        memory = read_memory()
        use = SystemUse(
            memory_total=memory.total,
            memory_used=memory.total - memory.available,
            cpu_percent=manager.cpu.percent(),
        )
        if manager.process and (pid := manager.process.pid):
            use.engine_memory = process_memory(pid)
            use.engine_mapped = min(use.engine_memory, mapped_memory(pid))
            use.engine_cpu_percent = manager.cpu.percent(pid)
        return EngineOverview(
            status=manager.status(), system=use, download=manager.download, tuning=manager.tuning
        )

    @router.post("/engine/load", response_model=EngineStatus)
    async def load(body: LoadRequest) -> EngineStatus:
        """Start loading a model, with its saved settings or the ones sent along.

        Progress is in the engine's state.
        """
        try:
            await manager.load(body.model_id, force=body.force, settings=body.settings)
        except EngineError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return manager.status()

    @router.post("/engine/unload", response_model=EngineStatus)
    async def unload() -> EngineStatus:
        """Free the memory of the loaded model."""
        await manager.unload()
        return manager.status()

    @router.post("/engine/tune", response_model=TuningStatus)
    async def tune(body: LoadRequest) -> TuningStatus:
        """Look for the fastest settings. Progress is in the engine's state."""
        try:
            await manager.start_tuning(body.model_id)
        except EngineError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return manager.tuning

    @router.delete("/engine/tune", response_model=TuningStatus)
    async def stop_tuning() -> TuningStatus:
        """Stop looking for the fastest settings."""
        await manager.stop_tuning()
        return manager.tuning

    @router.get("/engine/engines", response_model=EnginesResponse)
    async def engines() -> EnginesResponse:
        """List the copies of llama.cpp on this computer."""
        await manager.scanned()
        try:
            active = manager.engine_for(LoadSettings()).path
        except EngineError:
            active = ""
        try:
            best = manager.registry.choose().path
        except EngineError:
            best = ""
        shown = [EngineInfo(**e.model_dump(include=EngineInfo.model_fields.keys())) for e in manager.registry.engines]
        return EnginesResponse(engines=shown, active=active, chosen=manager.chosen_engine(), best=best)

    @router.get("/engine/official", response_model=OfficialOverview)
    async def official(refresh: bool = Query(default=False)) -> OfficialOverview:
        """List the official builds. GitHub is asked at most once a day, unless `refresh` is set."""
        return await manager.official_builds(refresh=refresh)

    @router.post("/engine/download", response_model=EngineDownloadStatus)
    async def download(build: str = Query(default="")) -> EngineDownloadStatus:
        """Download an official build, the recommended one unless named. Progress is in the engine's state."""
        manager.start_download(build)
        return manager.download

    async def _change(row: str, *, remove: bool) -> OfficialOverview:
        try:
            await manager.change_engines(row, remove=remove)
        except EngineError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await manager.official_builds()

    @router.post("/engine/official/back", response_model=OfficialOverview)
    async def go_back(build: str = Query(...)) -> OfficialOverview:
        """Use the version before the current one of an official build."""
        return await _change(build, remove=False)

    @router.delete("/engine/official", response_model=OfficialOverview)
    async def remove_official(build: str = Query(...)) -> OfficialOverview:
        """Delete an official build from the app's own folder."""
        return await _change(build, remove=True)

    @router.get("/library", response_model=LibraryResponse)
    async def library(refresh: bool = Query(default=False)) -> LibraryResponse:
        """List the models on disk."""
        await (manager.rescan() if refresh else manager.scanned())
        changed = manager.settings.changed_models()
        return LibraryResponse(
            folders=[str(f) for f in manager.chosen_folders()],
            download_folder=str(manager.download_folder()),
            models=[
                LibraryItem(**m.model_dump(), changed=m.key in changed) for m in manager.library.models
            ],
        )

    @router.get("/library/settings", response_model=ModelSettingsResponse)
    async def read_settings(model_id: str = Query(...)) -> ModelSettingsResponse:
        """Return how a model is loaded and how it answers."""
        await manager.scanned()
        model = _find(model_id)
        return _describe(model, manager.settings.get(model.key))

    @router.put("/library/settings", response_model=ModelSettingsResponse)
    async def save_settings(body: ModelSettings, model_id: str = Query(...)) -> ModelSettingsResponse:
        """Remember how a model is loaded and how it answers."""
        await manager.scanned()
        model = _find(model_id)
        manager.settings.save(model.key, body)
        return _describe(model, body)

    @router.post("/library/preview", response_model=ModelSettingsResponse)
    async def preview_settings(body: ModelSettings, model_id: str = Query(...)) -> ModelSettingsResponse:
        """Show what settings would do, without saving them."""
        await manager.scanned()
        return _describe(_find(model_id), body)

    @router.post("/library/estimate", response_model=MemoryEstimate)
    async def estimate(body: LoadSettings, model_id: str = Query(...)) -> MemoryEstimate:
        """Ask the engine how much memory a model needs with these settings."""
        try:
            return await manager.estimate(model_id, body)
        except EngineError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/library/template", response_model=TemplateResponse)
    async def template(model_id: str = Query(...)) -> TemplateResponse:
        """Return the chat template that is stored in the model file."""
        await manager.scanned()
        return TemplateResponse(template=chat_template_of(_find(model_id)))

    @router.post("/engine/arguments", response_model=list[ArgumentOverride])
    async def paste_arguments(body: PasteRequest) -> list[ArgumentOverride]:
        """Read arguments copied from a command line."""
        await manager.scanned()
        settings = manager.settings.get(_find(body.model_id).key)
        try:
            return parse_arguments(body.text, manager.engine_for(settings.load))
        except (SettingsProblem, EngineError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return router
