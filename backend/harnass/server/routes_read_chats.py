"""The read chats that the engine keeps on the disk: how much room they take, and deleting them."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from harnass.runtime.manager import EngineManager, ReadChats


def build_read_chats_router(manager: EngineManager) -> APIRouter:
    router = APIRouter()

    @router.get("/engine/read-chats", response_model=ReadChats)
    async def read_chats() -> ReadChats:
        return await manager.read_chats()

    @router.delete("/engine/read-chats", response_model=ReadChats)
    async def delete_read_chats() -> ReadChats:
        manager.forget_read_chats()
        return await manager.read_chats()

    return router
