"""Services on the internet that the user connects with a key."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date
import re

from fastapi import APIRouter, HTTPException
import httpx
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig, mask_key
from harnass.models import CloudSpending
from harnass.providers.base import ProviderError
from harnass.providers.cloud import CloudConnection
from harnass.providers.cloud_services import BY_ID, SERVICES, Service
from harnass.storage import SessionStore


class CloudService(BaseModel):
    """One service, and whether it is connected. The key itself never leaves the server again."""

    id: str
    name: str
    note: str
    keys_at: str
    # How its keys begin, so that the page can recognise one without sending it anywhere
    starts: list[str]
    connected: bool = False
    key_preview: str = ""
    models: int = 0
    problem: str = ""
    encrypted: bool = False  # kept in the password store of the computer, and not in the file


class CloudUseNow(BaseModel):
    """What the services have cost so far, by the prices they publish and without taxes."""

    chat: CloudSpending
    today: CloudSpending
    month: CloudSpending


class CloudKey(BaseModel):
    """A key as the user pasted it."""

    key: str = Field(min_length=8, max_length=4000)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient()


def clean_key(pasted: str) -> str:
    """Take the key out of what people copy, such as `export GROQ_API_KEY="gsk_…"`."""
    text = pasted.strip()
    text = re.sub(r"^(?:export\s+)?[A-Z][A-Z0-9_]*\s*=\s*", "", text)
    text = re.sub(r"^(?:authorization:\s*)?bearer\s+", "", text, flags=re.I)
    return text.strip().strip("\"'`").strip()


def build_cloud_router(
    config: HarnessConfig, store: SessionStore, forget_adapters: Callable[[], Awaitable[None]]
) -> APIRouter:
    """Build the routes. `forget_adapters` lets the next question use the new keys."""
    router = APIRouter()

    def _known(service_id: str) -> Service:
        if service_id not in BY_ID:
            raise HTTPException(status_code=404, detail="This service is not known.")
        return BY_ID[service_id]

    async def _describe(service: Service) -> CloudService:
        info = CloudService(
            id=service.id, name=service.name, note=service.note, keys_at=service.keys_at, starts=list(service.starts)
        )  # fmt: skip
        if key := config.cloud_keys.get(service.id):
            info.connected, info.key_preview = True, mask_key(key)
            info.encrypted = config.is_encrypted(f"cloud_keys.{service.id}")
            async with _client() as client:
                try:
                    info.models = len(await CloudConnection(service, key, client).list_models())
                except ProviderError as exc:
                    info.problem = str(exc)
        return info

    @router.get("/cloud", response_model=list[CloudService])
    async def services() -> list[CloudService]:
        """Return every known service. The connected ones say how many models they have."""
        return list(await asyncio.gather(*(_describe(s) for s in SERVICES)))

    @router.get("/cloud/use", response_model=CloudUseNow)
    async def use(session_id: str = "") -> CloudUseNow:
        """Return what one chat, this day and this month took."""
        today = date.today()
        return CloudUseNow(
            chat=await store.cloud_spending(session_id=session_id) if session_id else CloudSpending(),
            today=await store.cloud_spending(since=today.isoformat()),
            month=await store.cloud_spending(since=today.replace(day=1).isoformat()),
        )

    @router.put("/cloud/{service_id}", response_model=CloudService)
    async def connect(service_id: str, body: CloudKey) -> CloudService:
        """Try a key at the service it is for, and keep it if it works."""
        service, key = _known(service_id), clean_key(body.key)
        if not key.isascii() or re.search(r"\s", key):
            raise HTTPException(status_code=422, detail="This does not look like a key. It has a space or a special letter in it.")
        async with _client() as client:
            try:
                await CloudConnection(service, key, client).check()
            except ProviderError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        config.cloud_keys = {**config.cloud_keys, service.id: key}
        config.save_user_settings()
        await forget_adapters()
        return await _describe(service)

    @router.delete("/cloud/{service_id}", response_model=CloudService)
    async def disconnect(service_id: str) -> CloudService:
        """Forget the key of a service."""
        service = _known(service_id)
        config.cloud_keys = {name: key for name, key in config.cloud_keys.items() if name != service.id}
        config.save_user_settings()
        await forget_adapters()
        return await _describe(service)

    return router
