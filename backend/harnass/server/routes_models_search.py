"""Routes to look for models on Hugging Face and to download them. Nothing is asked there on its own."""

from __future__ import annotations

import asyncio
import webbrowser
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from harnass.runtime.downloads import RESERVE_BYTES, Download, DownloadError, free_bytes
from harnass.runtime.hub import FoundModel, HubError, HubGone, ModelDetails, SearchSort, is_repo, judge, safe_file_name
from harnass.runtime.manager import EngineManager
from harnass.runtime.model_card import ModelCard


# When most of a page does not fit, look at more pages, but not at all of Hugging Face
_WANTED = 15
_MAX_PAGES = 3


class SearchResponse(BaseModel):
    """Found models, and what was left out on the way."""

    models: list[FoundModel]
    # Ask with this for more. Empty at the end
    next: str = ""
    # Models that make pictures, sound or video, or do not say what they are for
    for_other_programs: int = 0
    # Larger than the memory, or nobody knows how large
    too_big: int = 0
    # About how large a model can be on this computer right now. Zero when that is not known
    limit_bytes: int = 0


class DownloadsResponse(BaseModel):
    """All downloads, and the disk they go to."""

    items: list[Download]
    folder: str
    free_bytes: int
    reserve_bytes: int = RESERVE_BYTES


class DownloadRequest(BaseModel):
    """Which version of which model to download."""

    repo: str
    option: str


def _refused(problem: HubError | DownloadError) -> HTTPException:
    status = 404 if isinstance(problem, HubGone) else 502 if isinstance(problem, HubError) else 409
    return HTTPException(status_code=status, detail=str(problem))


def build_models_search_router(manager: EngineManager) -> APIRouter:
    """Create the routes for searching and downloading models."""
    router = APIRouter()
    hub, downloads = manager.hub, manager.model_downloads

    async def _state() -> DownloadsResponse:
        folder = manager.download_folder()
        try:
            free = free_bytes(folder)
        except OSError:
            free = 0
        return DownloadsResponse(items=downloads.items(), folder=str(folder), free_bytes=free)

    @router.get("/hub/search", response_model=SearchResponse)
    async def search(
        words: str = Query(default="", max_length=120),
        sort: SearchSort = Query(default=SearchSort.BEST),
        fits: bool = Query(default=True),
        cursor: str = Query(default="", max_length=4_000),
    ) -> SearchResponse:
        """Look for GGUF models. Without words, the ones that are popular at the moment."""
        room = await manager.room()
        answer = SearchResponse(models=[], next=cursor, limit_bytes=room.now)
        try:
            for _ in range(_MAX_PAGES):
                found, others, answer.next = await hub.search(words.strip(), sort, answer.next)
                answer.for_other_programs += others
                for model in found:
                    if not words.strip() and model.tools is None:  # no chat template, so it may not talk at all
                        answer.for_other_programs += 1
                    elif fits and room.now and (model.about_bytes is None or model.about_bytes > room.now):
                        answer.too_big += 1
                    else:
                        answer.models.append(model)
                if len(answer.models) >= _WANTED or not answer.next:
                    break
        except HubError as exc:
            raise _refused(exc) from exc
        return answer

    @router.get("/hub/model", response_model=ModelDetails)
    async def details(repo: str = Query(...)) -> ModelDetails:
        """Return one model with the versions it can be downloaded in."""
        try:
            model = (await hub.details(repo)).model_copy(deep=True)
        except HubError as exc:
            raise _refused(exc) from exc
        judge(model.options, await manager.room())
        present = {(Path(m.path).name, m.size_bytes) for m in manager.library.models if not m.problem}
        for option in model.options:
            size = sum(f.size for f in option.files)
            option.here = (safe_file_name(option.files[0].path), size) in present
        return model

    @router.get("/hub/card", response_model=ModelCard)
    async def card(repo: str = Query(...)) -> ModelCard:
        """Return the description its maker wrote, as plain Markdown."""
        try:
            return await hub.card(repo)
        except HubError as exc:
            raise _refused(exc) from exc

    @router.post("/hub/open", status_code=204)
    async def open_page(repo: str = Query(...)) -> None:
        """Open the page of a model in the user's browser. The desktop window cannot do that itself."""
        if not is_repo(repo):
            raise HTTPException(status_code=404, detail="This is not the name of a model on Hugging Face.")
        if not await asyncio.to_thread(webbrowser.open, f"{hub.url}/{repo}"):
            raise HTTPException(status_code=409, detail=f"No browser was found. The address is {hub.url}/{repo}")

    @router.get("/downloads", response_model=DownloadsResponse)
    async def list_downloads() -> DownloadsResponse:
        """List running, paused and finished downloads. Asks nobody on the internet."""
        return await _state()

    @router.post("/downloads", response_model=DownloadsResponse)
    async def start(body: DownloadRequest) -> DownloadsResponse:
        """Start a download in the background."""
        try:
            await downloads.start(body.repo, body.option)
        except (HubError, DownloadError) as exc:
            raise _refused(exc) from exc
        return await _state()

    @router.post("/downloads/{download_id}/pause", response_model=DownloadsResponse)
    async def pause(download_id: str) -> DownloadsResponse:
        """Stop a download for now and keep what is there."""
        try:
            await downloads.pause(download_id)
        except DownloadError as exc:
            raise _refused(exc) from exc
        return await _state()

    @router.post("/downloads/{download_id}/continue", response_model=DownloadsResponse)
    async def go_on(download_id: str) -> DownloadsResponse:
        """Go on with a paused download, or try a failed one again."""
        try:
            await downloads.resume(download_id)
        except (HubError, DownloadError) as exc:
            raise _refused(exc) from exc
        return await _state()

    @router.delete("/downloads/{download_id}", response_model=DownloadsResponse)
    async def remove(download_id: str) -> DownloadsResponse:
        """Take a download off the list. An unfinished one is cancelled and its files are deleted."""
        try:
            await downloads.remove(download_id)
        except DownloadError as exc:
            raise _refused(exc) from exc
        return await _state()

    return router
