"""Ends a stream as soon as the user presses Stop."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import TypeVar

_T = TypeVar("_T")


async def until_cancelled(
    stream: AsyncIterator[_T], cancel_event: asyncio.Event | None
) -> AsyncIterator[_T]:
    """Relay `stream`, but end as soon as the user presses Stop.

    An engine can stay silent for minutes while it reads a long prompt, so checking the
    event only when a chunk arrives would leave Stop hanging until the first token.
    """
    items: asyncio.Queue[_T | Exception | None] = asyncio.Queue()

    async def _pump() -> None:
        try:
            async for item in stream:
                items.put_nowait(item)
        except Exception as exc:
            items.put_nowait(exc)
        else:
            items.put_nowait(None)

    async def _watch_for_stop() -> None:
        if cancel_event is not None:
            await cancel_event.wait()
            items.put_nowait(None)

    tasks = [asyncio.create_task(_pump()), asyncio.create_task(_watch_for_stop())]
    try:
        while (item := await items.get()) is not None:
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        # Cancelling the pump also closes the engine connection, which stops generation there
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
