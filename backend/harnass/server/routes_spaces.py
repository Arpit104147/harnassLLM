"""Routes for Chat Spaces (shared document folders and instructions across chats)."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig
from harnass.engine import doc_text
from harnass.models import Attachment
from harnass.server.routes_chats import DOCUMENT_MIMES, MAX_TEXT_BYTES, WHAT_WORKS, detect_kind
from harnass.storage import SessionStore
from harnass.tools import documents


_SPACE_ID_RE = re.compile(r"[a-zA-Z0-9_-]{3,40}")


class ChatSpace(BaseModel):
    """A shared folder of Chat documents and custom instructions."""

    id: str
    name: str
    description: str = ""
    instructions: str = ""
    doc_count: int = 0
    created_at: str = ""
    updated_at: str = ""


class SpaceDocument(BaseModel):
    """A document stored inside a Chat Space and indexed under `doc_fts`."""

    id: str
    space_id: str
    filename: str
    kind: str
    mime: str
    size: int
    path: str
    pages: int = 0
    tokens: int = 0
    ocr: str = ""
    created_at: str = ""


class CreateSpaceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    instructions: str = Field(default="", max_length=2_000)


class UpdateSpaceRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)
    instructions: str | None = Field(default=None, max_length=2_000)


def _to_space(row: dict[str, object]) -> ChatSpace:
    return ChatSpace(
        id=str(row["id"]),
        name=str(row.get("name") or ""),
        description=str(row.get("description") or ""),
        instructions=str(row.get("instructions") or ""),
        doc_count=int(row.get("doc_count") or 0),  # type: ignore[arg-type]
        created_at=str(row.get("created_at") or ""),
        updated_at=str(row.get("updated_at") or ""),
    )


def _to_doc(row: dict[str, object]) -> SpaceDocument:
    return SpaceDocument(
        id=str(row["id"]),
        space_id=str(row["space_id"]),
        filename=str(row.get("filename") or ""),
        kind=str(row.get("kind") or "document"),
        mime=str(row.get("mime") or "application/octet-stream"),
        size=int(row.get("size") or 0),  # type: ignore[arg-type]
        path=str(row.get("path") or ""),
        pages=int(row.get("pages") or 0),  # type: ignore[arg-type]
        tokens=int(row.get("tokens") or 0),  # type: ignore[arg-type]
        ocr=str(row.get("ocr") or ""),
        created_at=str(row.get("created_at") or ""),
    )


def space_docs_dir(cfg: HarnessConfig, space_id: str) -> Path:
    if not _SPACE_ID_RE.fullmatch(space_id):
        raise HTTPException(status_code=400, detail="Invalid space id.")
    base = cfg.spaces_dir.resolve()
    target = (base / space_id / "docs").resolve()
    if not target.is_relative_to(base):
        raise HTTPException(status_code=400, detail="Invalid space path.")
    return target


async def load_space_attachments(store: SessionStore, space_id: str) -> list[Attachment]:
    """Load shared Space documents as Attachment objects ready for `doc_lookup`."""
    if not space_id:
        return []
    docs = await store.list_space_documents(space_id)
    out: list[Attachment] = []
    for row in docs:
        doc_kind = "text" if str(row.get("kind")) == "text" else "document"
        out.append(
            Attachment(
                id=str(row["id"]),
                name=str(row.get("filename") or "file"),
                kind=doc_kind,
                mime=str(row.get("mime") or "application/octet-stream"),
                size=int(row.get("size") or 0),  # type: ignore[arg-type]
                path=str(row.get("path") or ""),
                pages=int(row.get("pages") or 0),  # type: ignore[arg-type]
                tokens=int(row.get("tokens") or 0),  # type: ignore[arg-type]
                use="parts",
            )
        )
    return out


def build_spaces_router(cfg: HarnessConfig, store: SessionStore) -> APIRouter:
    """Create routes for Chat Spaces and shared document folders."""
    router = APIRouter()

    @router.get("/spaces", response_model=list[ChatSpace])
    async def list_spaces() -> list[ChatSpace]:
        return [_to_space(r) for r in await store.list_spaces()]

    @router.post("/spaces", response_model=ChatSpace)
    async def create_space(body: CreateSpaceRequest) -> ChatSpace:
        row = await store.create_space(
            name=body.name,
            description=body.description,
            instructions=body.instructions,
        )
        folder = space_docs_dir(cfg, str(row["id"]))
        folder.mkdir(parents=True, exist_ok=True)
        return _to_space({**row, "doc_count": 0})

    @router.patch("/spaces/{space_id}", response_model=ChatSpace)
    async def update_space(space_id: str, body: UpdateSpaceRequest) -> ChatSpace:
        row = await store.update_space(
            space_id,
            name=body.name,
            description=body.description,
            instructions=body.instructions,
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Space not found")
        docs = await store.list_space_documents(space_id)
        return _to_space({**row, "doc_count": len(docs)})

    @router.delete("/spaces/{space_id}")
    async def delete_space(space_id: str) -> dict[str, Any]:
        deleted = await store.delete_space(space_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Space not found")
        if _SPACE_ID_RE.fullmatch(space_id):
            base = cfg.spaces_dir.resolve()
            folder = (base / space_id).resolve()
            if folder.is_relative_to(base) and folder.exists():
                shutil.rmtree(folder, ignore_errors=True)
        return {"deleted": True, "id": space_id}

    @router.get("/spaces/{space_id}/documents", response_model=list[SpaceDocument])
    async def list_space_documents(space_id: str) -> list[SpaceDocument]:
        if await store.get_space(space_id) is None:
            raise HTTPException(status_code=404, detail="Space not found")
        return [_to_doc(r) for r in await store.list_space_documents(space_id)]

    @router.post("/spaces/{space_id}/documents", response_model=SpaceDocument)
    async def add_space_document(
        space_id: str,
        request: Request,
        name: str = Query(min_length=1, max_length=200),
    ) -> SpaceDocument:
        if await store.get_space(space_id) is None:
            raise HTTPException(status_code=404, detail="Space not found")
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > documents.MAX_BYTES:
                raise HTTPException(status_code=413, detail="Files can be up to 50 MB.")
        doc_data: dict[str, Any]
        kind: str
        mime: str
        if doc_kind := documents.kind_of(raw, name):
            suffix = Path(name).suffix.lower()
            with tempfile.TemporaryDirectory() as tmp:
                tmp_file = Path(tmp) / f"file{suffix if suffix == '.doc' else ''}"
                tmp_file.write_bytes(raw)
                try:
                    doc_data = await documents.read(tmp_file, doc_kind)
                except documents.DocumentProblem as problem:
                    raise HTTPException(status_code=415, detail=str(problem)) from None
            kind = "document"
            mime = DOCUMENT_MIMES[doc_kind]
        else:
            detected = detect_kind(raw) if raw else None
            if detected is None or detected[0] != "text":
                raise HTTPException(status_code=415, detail=WHAT_WORKS)
            if len(raw) > MAX_TEXT_BYTES:
                raise HTTPException(status_code=413, detail="Text files can be up to 2 MB.")
            kind = "text"
            mime = detected[1]
            doc_data = {"unit": "lines", "pages": 0, "headings": [], "blocks": [["", raw.decode("utf-8")]]}

        doc_id = uuid.uuid4().hex[:12]
        folder = space_docs_dir(cfg, space_id)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / doc_id
        path.write_bytes(raw)
        if kind == "document":
            Path(f"{path}.doc.json").write_text(json.dumps(doc_data, ensure_ascii=False), encoding="utf-8")
        tokens = doc_text.size(doc_data)
        safe_name = Path(name.replace("\\", "/")).name or "file"
        await store.index_document(f"space:{space_id}", doc_id, 0, doc_text.passages(doc_data))
        row = await store.add_space_document(
            space_id=space_id,
            doc_id=doc_id,
            filename=safe_name,
            kind=kind,
            mime=mime,
            size=len(raw),
            path=str(path),
            pages=int(doc_data.get("pages") or 0),
            tokens=tokens,
            ocr=str(doc_data.get("ocr") or ""),
        )
        return _to_doc(row)

    @router.delete("/spaces/{space_id}/documents/{doc_id}")
    async def delete_space_document(space_id: str, doc_id: str) -> dict[str, Any]:
        removed = await store.delete_space_document(space_id, doc_id)
        if removed is None:
            raise HTTPException(status_code=404, detail="Document not found")
        if _SPACE_ID_RE.fullmatch(space_id) and re.fullmatch(r"[0-9a-f]{12}", doc_id):
            folder = space_docs_dir(cfg, space_id)
            for suffix in ("", ".doc.json", ".json"):
                target = folder / f"{doc_id}{suffix}"
                if target.is_file():
                    target.unlink(missing_ok=True)
        return {"deleted": True, "id": doc_id}

    return router
