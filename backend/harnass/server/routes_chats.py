"""Routes for messages: attached files, retry and edit, and searching all chats."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from harnass.config import HarnessConfig
from harnass.models import Attachment
from harnass.storage import SessionStore, WorkspaceLayout


_MAX_IMAGE_BYTES = 20 * 1024 * 1024
_MAX_TEXT_BYTES = 2 * 1024 * 1024
_ATTACHMENT_ID_RE = re.compile(r"[0-9a-f]{12}")
_IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF8", "image/gif"),
    (b"BM", "image/bmp"),
)


class RewindRequest(BaseModel):
    """The user message to go back to; it and everything after it is removed."""

    message_id: int


class RewindResponse(BaseModel):
    """How many messages were removed."""

    removed: int


class ChatSearchHit(BaseModel):
    """A chat whose messages contain the search text."""

    session_id: str
    snippet: str


def _detect_kind(raw: bytes) -> tuple[str, str] | None:
    """Return `(kind, mime)` from the content, not the file name, or None if unsupported."""
    for signature, mime in _IMAGE_SIGNATURES:
        if raw.startswith(signature):
            return "image", mime
    if b"\x00" in raw:
        return None
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return "text", "text/plain"


def _snippet(text: str, query: str) -> str:
    """Cut the text around the first hit so it fits on one line."""
    flat = " ".join(text.split())
    at = max(0, flat.lower().find(query.lower()) - 30)
    return ("…" if at else "") + flat[at : at + 110]


def load_attachments(folder: Path, ids: list[str]) -> list[Attachment]:
    """Look up uploaded files by ID inside one chat's folder."""
    found: list[Attachment] = []
    for attachment_id in ids:
        info = folder / f"{attachment_id}.json"
        if not _ATTACHMENT_ID_RE.fullmatch(attachment_id) or not info.is_file():
            raise HTTPException(status_code=404, detail="An attached file was not found.")
        found.append(Attachment.model_validate_json(info.read_text(encoding="utf-8")))
    return found


def build_chat_router(
    cfg: HarnessConfig, store: SessionStore, is_answering: Callable[[str], bool]
) -> APIRouter:
    """Create the routes; `is_answering` tells whether a chat has a running answer."""
    router = APIRouter()

    async def _attachments_dir(session_id: str) -> Path:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        return layout.session_paths(session_id).attachments_dir

    @router.post("/sessions/{session_id}/attachments", response_model=Attachment)
    async def add_attachment(
        session_id: str, request: Request, name: str = Query(min_length=1, max_length=200)
    ) -> Attachment:
        """Store a file for the next message. The request body is the file itself."""
        folder = await _attachments_dir(session_id)
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > _MAX_IMAGE_BYTES:
                raise HTTPException(status_code=413, detail="Pictures can be up to 20 MB.")
        kind = _detect_kind(raw) if raw else None
        if kind is None:
            raise HTTPException(
                status_code=415, detail="Only pictures (PNG, JPEG, GIF, BMP) and text files work here."
            )
        if kind[0] == "text" and len(raw) > _MAX_TEXT_BYTES:
            raise HTTPException(status_code=413, detail="Text files can be up to 2 MB.")
        attachment_id = uuid.uuid4().hex[:12]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / attachment_id
        path.write_bytes(raw)
        item = Attachment(
            id=attachment_id,
            name=Path(name.replace("\\", "/")).name or "file",
            kind=kind[0],  # type: ignore[arg-type]
            mime=kind[1],
            size=len(raw),
            path=str(path),
        )
        (folder / f"{attachment_id}.json").write_text(
            json.dumps(item.model_dump(), ensure_ascii=False), encoding="utf-8"
        )
        return item

    @router.get("/sessions/{session_id}/attachments/{attachment_id}")
    async def read_attachment(session_id: str, attachment_id: str) -> FileResponse:
        """Return an attached file, for example to show a picture in the chat."""
        [item] = load_attachments(await _attachments_dir(session_id), [attachment_id])
        return FileResponse(item.path, media_type=item.mime)

    @router.post("/sessions/{session_id}/rewind", response_model=RewindResponse)
    async def rewind(session_id: str, body: RewindRequest) -> RewindResponse:
        """Go back to a user message, so it can be sent again or changed."""
        if is_answering(session_id):
            raise HTTPException(status_code=409, detail="This chat is still answering.")
        try:
            removed = await store.rewind_to(session_id, body.message_id)
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="That message can no longer be changed; it is already in the archive.",
            ) from None
        return RewindResponse(removed=removed)

    @router.get("/search", response_model=list[ChatSearchHit])
    async def search_chats(q: str = Query(min_length=2, max_length=200)) -> list[ChatSearchHit]:
        """Find chats by what was written in them."""
        hits = await store.search_messages(q)
        return [ChatSearchHit(session_id=sid, snippet=_snippet(text, q)) for sid, text in hits]

    return router
