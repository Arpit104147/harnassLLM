"""Routes for cross-chat persistent memories."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from harnass.engine.memory import (
    MAX_LINKED_MEMORIES,
    MemoryCategory,
    MemoryEntry,
    entry_from_row,
    find_links,
    is_safe_to_remember,
    link_files,
    normalize_memory_text,
    project_root_of,
    refresh_staleness,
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


class DeleteMemoryResponse(BaseModel):
    """Result of deleting one or more memories."""

    deleted: int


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
        # The files may have changed since the last message: the list says which memories are stale now
        linked = await store.list_memories(scopes=scopes, linked_only=True, limit=MAX_LINKED_MEMORIES)
        await refresh_staleness(store, sorted({str(r.get("scope") or "") for r in linked}))
        rows = await store.list_memories(scopes=scopes, query=q, pinned_only=pinned_only, limit=limit)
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
        links: dict[str, object] = {}
        if root is not None:
            named_files, named_symbols = find_links(root, cleaned)
            hashes = link_files(root, [*body.files, *named_files])
            symbols = list(dict.fromkeys([*body.symbols, *named_symbols]))[:20]
            if hashes or symbols:
                links = {"files": list(hashes), "symbols": symbols, "file_hashes": hashes}
        row = await store.upsert_memory(
            scope=scope,
            category=body.category,
            content=cleaned,
            source_session_id=body.source_session_id,
            pinned=body.pinned,
            **links,  # type: ignore[arg-type]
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
        relinked: dict[str, object] = {}
        if body.confirm:
            found = await store.get_memory(memory_id)
            if found is None:
                raise HTTPException(status_code=404, detail="Memory not found")
            old = entry_from_row(found)
            root = project_root_of(old.scope)
            hashes = link_files(root, old.files) if root is not None else {}
            relinked = {"files": list(hashes), "file_hashes": hashes, "stale": False}
        try:
            row = await store.update_memory(
                memory_id,
                content=content,
                category=body.category,
                pinned=body.pinned,
                scope=scope,
                **relinked,  # type: ignore[arg-type]
            )
        except SameMemory as problem:
            raise HTTPException(status_code=409, detail=str(problem)) from problem
        if row is None:
            raise HTTPException(status_code=404, detail="Memory not found")
        return entry_from_row(row)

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
            removed = await store.delete_stale_memories()
        elif match.strip():
            removed = await store.delete_memories_matching(match)
        else:
            removed = await store.clear_memories()
        return DeleteMemoryResponse(deleted=removed)

    return router
