"""Routes for cross-chat persistent memories."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from harnass.engine.memory import (
    MemoryCategory,
    MemoryEntry,
    entry_from_row,
    is_safe_to_remember,
    links_after_edit,
    links_of,
    normalize_memory_text,
    project_root_of,
    refresh_staleness,
)
from harnass.engine.memory_notes import MemoryAnswer, MemoryDeed, answer
from harnass.storage import SessionStore
from harnass.storage.db import SameMemory


class CreateMemoryRequest(BaseModel):
    """Add a new persistent memory item."""

    content: str = Field(min_length=3, max_length=400)
    scope: str = Field(default="global", max_length=260)
    category: MemoryCategory = "fact"
    pinned: bool = False
    source_session_id: str = ""
    # For a project memory: the files of the project it is about. Files named in the text are found too
    files: list[str] = Field(default_factory=list, max_length=20)
    symbols: list[str] = Field(default_factory=list, max_length=20)


class UpdateMemoryRequest(BaseModel):
    """Edit an existing persistent memory item."""

    content: str | None = Field(default=None, min_length=3, max_length=400)
    scope: str | None = Field(default=None, max_length=260)
    category: MemoryCategory | None = None
    pinned: bool | None = None
    # The user says a stale memory is still true: its files are hashed again and it is used again
    confirm: bool | None = None


class MemoryNoteAnswer(BaseModel):
    """The button that the user pressed on a line about a memory in the chat."""

    message_id: int
    do: MemoryDeed


class DeleteMemoryResponse(BaseModel):
    """Result of deleting one or more memories."""

    deleted: int


def _valid_scope(scope: str) -> str:
    cleaned = scope.strip() or "global"
    if cleaned == "global" or cleaned.startswith(("project:", "space:")):
        return cleaned
    raise HTTPException(status_code=422, detail="Memory scope must be global, project:<path>, or space:<id>.")


def _links_now(old: MemoryEntry, text: str, scope: str) -> dict[str, Any]:
    """The links of a memory that the user corrected, moved or called still true. It is then current again."""
    root = project_root_of(scope)
    if root is None or not root.is_dir():  # a folder that is away says nothing about its files
        return {"stale": False}
    if text != old.content:
        return {**links_after_edit(root, old, text), "stale": False}
    return {**links_of(root, "", files=old.files, symbols=old.symbols), "stale": False}


def build_memory_router(store: SessionStore) -> APIRouter:
    """Create CRUD routes for cross-chat memory."""
    router = APIRouter()

    async def look_at_files(scopes: list[str] | None = None) -> None:
        """The files may have changed since the last message: mark the memories of each project that are stale now."""
        linked = await store.list_memories(scopes=scopes, linked_only=True, limit=-1)
        await refresh_staleness(store, sorted({str(r.get("scope") or "") for r in linked}), most=-1)

    @router.get("/memories", response_model=list[MemoryEntry])
    async def list_memories(
        scope: str | None = Query(default=None),
        q: str = Query(default="", max_length=200),
        pinned_only: bool = Query(default=False),
        stale_only: bool = Query(default=False),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> list[MemoryEntry]:
        scopes = [scope] if scope else None
        await look_at_files(scopes)
        rows = await store.list_memories(scopes=scopes, query=q, pinned_only=pinned_only, stale_only=stale_only, limit=limit)
        return [entry_from_row(r) for r in rows]

    @router.post("/memories", response_model=MemoryEntry)
    async def create_memory(body: CreateMemoryRequest) -> MemoryEntry:
        scope = _valid_scope(body.scope)
        cleaned = normalize_memory_text(body.content)
        if not is_safe_to_remember(cleaned):
            raise HTTPException(
                status_code=422,
                detail="Secrets, passwords, API keys, and very short notes cannot be saved to memory.",
            )
        root = project_root_of(scope)
        links: dict[str, Any] = {}
        if root is not None:
            links = await asyncio.to_thread(links_of, root, cleaned, files=body.files, symbols=body.symbols)
            if not (links["files"] or links["symbols"]):
                links = {}
        row = await store.upsert_memory(
            scope=scope,
            category=body.category,
            content=cleaned,
            source_session_id=body.source_session_id,
            pinned=body.pinned,
            **links,
        )
        return entry_from_row(row)

    @router.patch("/memories/{memory_id}", response_model=MemoryEntry)
    async def update_memory(memory_id: int, body: UpdateMemoryRequest) -> MemoryEntry:
        scope = _valid_scope(body.scope) if body.scope is not None else None
        content = None
        if body.content is not None:
            content = normalize_memory_text(body.content)
            if not is_safe_to_remember(content):
                raise HTTPException(
                    status_code=422,
                    detail="Secrets, passwords, API keys, and very short notes cannot be saved to memory.",
                )
        found = await store.get_memory(memory_id)
        if found is None:
            raise HTTPException(status_code=404, detail="Memory not found")
        old = entry_from_row(found)
        text, place = content or old.content, scope or old.scope
        relinked: dict[str, Any] = {}
        if body.confirm or text != old.content or place != old.scope:
            relinked = await asyncio.to_thread(_links_now, old, text, place)
        try:
            row = await store.update_memory(
                memory_id,
                content=content,
                category=body.category,
                pinned=body.pinned,
                scope=scope,
                **relinked,
            )
        except SameMemory as problem:
            raise HTTPException(status_code=409, detail=str(problem)) from problem
        if row is None:
            raise HTTPException(status_code=404, detail="Memory not found")
        return entry_from_row(row)

    @router.post("/memories/{memory_id}/answer", response_model=MemoryAnswer)
    async def answer_memory_note(memory_id: int, body: MemoryNoteAnswer) -> MemoryAnswer:
        """Undo what was kept from a message, or say about a pinned memory whether it is still true."""
        return await answer(store, body.message_id, memory_id, body.do)

    @router.delete("/memories/{memory_id}", response_model=DeleteMemoryResponse)
    async def delete_memory(memory_id: int) -> DeleteMemoryResponse:
        deleted = await store.delete_memory(memory_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Memory not found")
        return DeleteMemoryResponse(deleted=1)

    @router.delete("/memories", response_model=DeleteMemoryResponse)
    async def clear_memories(
        match: str = Query(default="", max_length=200),
        stale_only: bool = Query(default=False),
    ) -> DeleteMemoryResponse:
        if stale_only:
            await look_at_files()  # what is true again, or has its folder away, is not deleted
            removed = await store.delete_stale_memories()
        elif match.strip():
            removed = await store.delete_memories_matching(match)
        else:
            removed = await store.clear_memories()
        return DeleteMemoryResponse(deleted=removed)

    return router
