"""What every question of the trial needs: the programs, the local servers, and a way to start each engine."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from benchmarks.browser import start, wire
from benchmarks.browser.server import Site


@dataclass
class Kit:
    """The programs under trial and the servers that they visit. One for the whole run."""

    folder: Path  # where the browsers lie. Nothing outside it is ever ended or deleted
    programs: dict[str, Path]
    pages: Site
    probes: Site
    flags: list[str] = field(default_factory=list)  # more options for Chromium, from whoever started the trial
    pipe_way: str = ""  # the way that worked in question c

    def chromiums(self) -> list[str]:
        return [name for name in ("full", "shell") if name in self.programs]

    def engines(self) -> list[str]:
        return list(self.programs)

    @asynccontextmanager
    async def started(self, name: str, *, flags: Sequence[str] = (), **more: Any) -> AsyncIterator[start.Engine]:
        """One engine, started as the later steps of the plan want to start it."""
        if name == "lightpanda":
            async with start.lightpanda(self.programs[name], flags=flags, env=more.get("env")) as engine:
                yield engine
        else:
            more.setdefault("way", self.pipe_way or "port")
            async with start.chromium(self.programs[name], flags=(*self.flags, *flags), **more) as engine:
                yield engine


async def show(tab: wire.Session, url: str, *, seconds: float = 15.0) -> bool:
    """Open a page and wait until it has loaded. Returns whether it did."""
    loaded = asyncio.Event()
    kept = tab.on_event

    def hear(name: str, data: dict[str, Any]) -> None:
        if name == "Page.loadEventFired":
            loaded.set()
        kept(name, data)

    tab.on_event = hear
    await tab.send("Page.enable")
    said = await tab.send("Page.navigate", url=url, wait=seconds)
    if said.get("errorText"):
        raise wire.BrowserError(f"{url}: {said['errorText']}")
    try:
        await asyncio.wait_for(loaded.wait(), seconds)
    except TimeoutError:
        return False
    return True


async def until(there: Any, seconds: float = 5.0) -> bool:
    """Wait until something has come, and say whether it did."""
    end = asyncio.get_running_loop().time() + seconds
    while not there():
        if asyncio.get_running_loop().time() > end:
            return False
        await asyncio.sleep(0.05)
    return True
