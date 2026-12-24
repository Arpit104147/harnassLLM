"""The first start with one button."""

from __future__ import annotations

from fastapi import APIRouter

from harnass.runtime.first_setup import FirstSetup, SetupStatus


def build_setup_router(setup: FirstSetup) -> APIRouter:
    router = APIRouter()

    @router.get("/setup", response_model=SetupStatus)
    async def setup_status() -> SetupStatus:
        """Say how far the first setup is. Asks nobody on the internet."""
        return setup.status()

    @router.post("/setup", response_model=SetupStatus)
    async def start_setup() -> SetupStatus:
        """Get an engine and a small model that fit this computer, and load the model."""
        setup.start()
        return setup.status()

    @router.delete("/setup", response_model=SetupStatus)
    async def stop_setup() -> SetupStatus:
        """Stop for now. What was downloaded is kept."""
        await setup.stop()
        return setup.status()

    return router
