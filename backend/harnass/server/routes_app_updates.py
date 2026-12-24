"""Whether there is a newer version of the app, and getting it."""

from __future__ import annotations

from collections.abc import Callable

import httpx
from fastapi import APIRouter, HTTPException

from harnass.runtime.app_installer import AppInstall, AppInstaller, InstallError
from harnass.runtime.app_updates import AppUpdate, AppUpdates


def build_app_updates_router(
    updates: AppUpdates, installer: AppInstaller, is_answering: Callable[[], bool]
) -> APIRouter:
    router = APIRouter()

    @router.get("/app/update", response_model=AppUpdate)
    async def app_update(refresh: bool = False) -> AppUpdate:
        async with httpx.AsyncClient() as client:
            found = await updates.get(client, refresh=refresh)
        return found.model_copy(update={"can_install": installer.possible})

    @router.get("/app/install", response_model=AppInstall)
    async def app_install() -> AppInstall:
        """Say how far getting the new version is."""
        return installer.status

    @router.post("/app/install/download", response_model=AppInstall)
    async def download_app() -> AppInstall:
        """Get the newest version and check it. Nothing is installed yet."""
        try:
            installer.start()
        except InstallError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return installer.status

    @router.post("/app/install", response_model=AppInstall)
    async def install_app() -> AppInstall:
        """Put the new version in the place of this one. The app has to start again after that."""
        if is_answering():
            raise HTTPException(status_code=409, detail="An answer is still being written. Wait for it, or stop it.")
        try:
            installer.install()
        except InstallError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return installer.status

    @router.delete("/app/install", response_model=AppInstall)
    async def cancel_app_install() -> AppInstall:
        """Stop the download."""
        await installer.cancel()
        return installer.status

    return router
