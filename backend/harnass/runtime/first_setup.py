"""The first start with one button: an engine that fits this computer, a small model, and loading it."""

from __future__ import annotations

import asyncio
from typing import Literal

from pydantic import BaseModel

from harnass.runtime.downloads import Download, DownloadError
from harnass.runtime.engines import EngineError
from harnass.runtime.hub import DownloadOption, HubError, judge
from harnass.runtime.manager import EngineManager


# Small models that chat, look at pictures and use tools. The app was tried out most with the
# first one. The second is for computers with little memory
STARTERS = ("Qwen/Qwen3-VL-4B-Instruct-GGUF", "Qwen/Qwen3-VL-2B-Instruct-GGUF")
_LOOK_S = 0.2


class SetupStatus(BaseModel):
    """How far it is. The numbers are about what is being downloaded."""

    step: Literal["", "engine", "model", "loading", "done"] = ""
    model: str = ""
    received: int = 0
    size: int = 0
    seconds_left: int | None = None
    problem: str = ""
    model_id: str = ""  # its name in the library, once it is there


class _Problem(RuntimeError):
    """Why it cannot go on, for the user."""


class FirstSetup:
    """Uses the same downloads as the Models screen, so everything can also be seen and stopped there."""

    def __init__(self, manager: EngineManager) -> None:
        self._manager = manager
        self._status = SetupStatus()
        self._item: Download | None = None
        self._task: asyncio.Task[None] | None = None

    def status(self) -> SetupStatus:
        """Say how far it is."""
        now = self._status
        if now.step == "engine":
            now.received, now.size = self._manager.download.received, self._manager.download.size
        elif now.step == "model" and self._item:
            self._manager.model_downloads.items()  # works out the speed
            now.received, now.size, now.seconds_left = self._item.received, self._item.size, self._item.seconds_left
        return now

    def start(self) -> None:
        """Begin, or go on where it stopped. A second click changes nothing."""
        if self._task is None or self._task.done():
            self._status, self._item = SetupStatus(step="engine"), None
            self._task = asyncio.create_task(self._run(self._status))

    async def stop(self) -> None:
        """Stop for now. What was downloaded is kept."""
        await self.close()
        if self._item and self._item.state == "running":
            await self._manager.model_downloads.pause(self._item.id)
        self._status = SetupStatus()

    async def close(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.wait({self._task})

    async def _run(self, status: SetupStatus) -> None:
        try:
            await self._get_engine()
            status.step, status.received, status.size = "model", 0, 0
            repo, option = await self._choose()
            self._item = item = await self._manager.model_downloads.start(repo, option.id)
            status.model = f"{item.name} {item.label}"
            while item.state == "running":
                await asyncio.sleep(_LOOK_S)
            if item.state != "done":  # the user paused it, or it failed
                raise _Problem(item.error)
        except (_Problem, HubError, DownloadError) as exc:
            status.step, status.problem = "", str(exc)
            return
        status.step, status.model_id = "loading", item.model_id
        try:
            await self._manager.load(item.model_id)
            while self._manager.status().state == "loading":
                await asyncio.sleep(_LOOK_S)
        except EngineError:
            pass  # the first message tries again, and says what is wrong
        status.step = "done"

    async def _get_engine(self) -> None:
        await self._manager.scanned()
        if self._manager.official.in_use() is None:
            self._manager.start_download()
            await self._manager.engine_downloaded()
            if self._manager.download.error:
                raise _Problem(self._manager.download.error)

    async def _choose(self) -> tuple[str, DownloadOption]:
        """Take the first model that fits beside the other programs, else the first that fits without them."""
        room = await self._manager.room()
        for wanted in ("now", "alone"):
            for repo in STARTERS:
                model = (await self._manager.hub.details(repo)).model_copy(deep=True)
                judge(model.options, room)
                for option in model.options:
                    if option.recommended and option.fits == wanted:
                        return repo, option
        raise _Problem("There is too little memory for the small models that the app knows. Look for one yourself.")
