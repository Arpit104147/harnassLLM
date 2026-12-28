"""Routes for cross-chat persistent memories."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from harnass.engine.memory import (
    MemoryCategory,
    MemoryEntry,
    is_safe_to_remember,
    normalize_memory_text,
)
from harnass.storage import SessionStore
from harnass.storage.db import SameMemory


class CreateMemoryRequest(BaseModel):
    """Add a new persistent memory item."""

    content: str = Field(min_length=3, max_length=400)
    scope: str = Field(default="global", max_length=260)
    category: MemoryCategory = "fact"
    pinned: bool = False
    source_session_id: str = ""


class UpdateMemoryRequest(BaseModel):
    """Edit an existing persistent memory item."""

    content: str | None = Field(default=None, min_length=3, max_length=400)
    scope: str | None = Field(default=None, max_length=260)
    category: MemoryCategory | None = None
    pinned: bool | None = None


class DeleteMemoryResponse(BaseModel):
    """Result of deleting one or more memories."""

    deleted: int


def _to_entry(row: dict[str, object]) -> MemoryEntry:
    raw_cat = str(row.get("category") or "fact")
    cat: MemoryCategory = (
        raw_cat if raw_cat in ("preference", "fact", "setup", "decision") else "fact"  # type: ignore[assignment]
    )
    return MemoryEntry(
        id=int(row["id"]),  # type: ignore[arg-type]
        scope=str(row.get("scope") or "global"),
        category=cat,
        content=str(row.get("content") or ""),
        source_session_id=str(row.get("source_session_id") or ""),
        pinned=bool(row.get("pinned")),
        created_at=str(row.get("created_at") or ""),
        updated_at=str(row.get("updated_at") or ""),
    )


def _valid_scope(scope: str) -> str:
    cleaned = scope.strip() or "global"
    if cleaned == "global" or cleaned.startswith(("project:", "space:")):
        return cleaned
    raise HTTPException(status_code=422, detail="Memory scope must be global, project:<path>, or space:<id>.")


def build_memory_router(store: SessionStore) -> APIRouter:
    """Create CRUD routes for cross-chat memory."""
    router = APIRouter()

    @router.get("/memories", response_model=list[MemoryEntry])
    async def list_memories(
        scope: str | None = Query(default=None),
        q: str = Query(default="", max_length=200),
        pinned_only: bool = Query(default=False),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> list[MemoryEntry]:
        scopes = [scope] if scope else None
        rows = await store.list_memories(scopes=scopes, query=q, pinned_only=pinned_only, limit=limit)
        return [_to_entry(r) for r in rows]

    @router.post("/memories", response_model=MemoryEntry)
    async def create_memory(body: CreateMemoryRequest) -> MemoryEntry:
        scope = _valid_scope(body.scope)
        cleaned = normalize_memory_text(body.content)
        if not is_safe_to_remember(cleaned):
            raise HTTPException(
                status_code=422,
                detail="Secrets, passwords, API keys, and very short notes cannot be saved to memory.",
            )
        row = await store.upsert_memory(
            scope=scope,
            category=body.category,
            content=cleaned,
            source_session_id=body.source_session_id,
            pinned=body.pinned,
        )
        return _to_entry(row)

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
        try:
            row = await store.update_memory(
                memory_id,
                content=content,
                category=body.category,
                pinned=body.pinned,
                scope=scope,
            )
        except SameMemory as problem:
            raise HTTPException(status_code=409, detail=str(problem)) from problem
        if row is None:
            raise HTTPException(status_code=404, detail="Memory not found")
        return _to_entry(row)

    @router.delete("/memories/{memory_id}", response_model=DeleteMemoryResponse)
    async def delete_memory(memory_id: int) -> DeleteMemoryResponse:
        deleted = await store.delete_memory(memory_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Memory not found")
        return DeleteMemoryResponse(deleted=1)

    @router.delete("/memories", response_model=DeleteMemoryResponse)
    async def clear_memories(
        match: str = Query(default="", max_length=200),
    ) -> DeleteMemoryResponse:
        if match.strip():
            removed = await store.delete_memories_matching(match)
        else:
            removed = await store.clear_memories()
        return DeleteMemoryResponse(deleted=removed)

    return router
