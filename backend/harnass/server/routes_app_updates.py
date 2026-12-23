"""Whether there is a newer version of the app."""

from __future__ import annotations

import httpx
from fastapi import APIRouter

from harnass.config import HarnessConfig
from harnass.runtime.app_updates import AppUpdate, AppUpdates


def build_app_updates_router(config: HarnessConfig) -> APIRouter:
    router = APIRouter()
    updates = AppUpdates(config)

    @router.get("/app/update", response_model=AppUpdate)
    async def app_update(refresh: bool = False) -> AppUpdate:
        async with httpx.AsyncClient() as client:
            return await updates.get(client, refresh=refresh)

    return router
