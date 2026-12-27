"""Routes for messages: attached files, retry and edit, and searching all chats."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import uuid
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from harnass.config import HarnessConfig
from harnass.engine import doc_lookup, doc_text
from harnass.models import Attachment, SessionInfo
from harnass.storage import SessionStore, TranscriptLogger, WorkspaceLayout
from harnass.tools import documents


_MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_TEXT_BYTES = 2 * 1024 * 1024
_ATTACHMENT_ID_RE = re.compile(r"[0-9a-f]{12}")
_IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF8", "image/gif"),
    (b"BM", "image/bmp"),
)
DOCUMENT_MIMES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "odt": "application/vnd.oasis.opendocument.text",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
WHAT_WORKS = "Only PDF, Word, LibreOffice, Excel (.xlsx), pictures (PNG, JPEG, WebP, GIF, BMP) and text files work here."


class FileFacts(BaseModel):
    """What the app knows about a file before it is sent."""

    problem: str = ""  # why it cannot be used
    kind: Literal["", "document", "text"] = ""  # empty for a picture
    pages: int = 0  # known for PDF only
    tokens: int = 0  # 0 for a picture
    use: Literal["", "whole", "parts"] = ""  # what the app would do
    fits_whole: bool = True
    why_not: str = ""
    ocr: Literal["", "tesseract"] = ""
    ocr_pages: int = 0


class RewindRequest(BaseModel):
    """The user message to go back to; it and everything after it is removed."""

    message_id: int


class RewindResponse(BaseModel):
    """How many messages were removed."""

    removed: int


class ForkRequest(BaseModel):
    """Branch a chat from this message onwards (inclusive)."""

    message_id: int
    title: str = ""


class ChatSearchHit(BaseModel):
    """A chat whose messages contain the search text."""

    session_id: str
    snippet: str


def detect_kind(raw: bytes) -> tuple[str, str] | None:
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

    # What was read last, so that a file is not read once for its size and again when it is sent
    documents_read: OrderedDict[str, dict[str, Any]] = OrderedDict()

    async def _read_body(request: Request) -> bytes:
        raw = b""
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > documents.MAX_BYTES:
                raise HTTPException(status_code=413, detail="Files can be up to 50 MB.")
        return raw

    async def _read_document(raw: bytes, kind: str, name: str) -> dict[str, Any]:
        key = f"{hashlib.sha256(raw).hexdigest()} {kind}"
        if key not in documents_read:
            suffix = Path(name).suffix.lower()
            with tempfile.TemporaryDirectory() as folder:
                file = Path(folder) / f"file{suffix if suffix == '.doc' else ''}"
                file.write_bytes(raw)
                documents_read[key] = await documents.read(file, kind)
            while len(documents_read) > 4:
                documents_read.popitem(last=False)
        documents_read.move_to_end(key)
        return documents_read[key]

    async def _take(raw: bytes, name: str) -> tuple[str, str, dict[str, Any] | None]:
        """Return `(kind, mime, what was read)` of a file, or say why it cannot be used."""
        if document := documents.kind_of(raw, name):
            try:
                doc = await _read_document(raw, document, name)
            except documents.DocumentProblem as problem:
                raise HTTPException(status_code=415, detail=str(problem)) from None
            return "document", DOCUMENT_MIMES[document], doc
        kind = detect_kind(raw) if raw else None
        if kind is None:
            raise HTTPException(status_code=415, detail=WHAT_WORKS)
        if kind[0] == "text" and len(raw) > MAX_TEXT_BYTES:
            raise HTTPException(status_code=413, detail="Text files can be up to 2 MB.")
        if kind[0] == "image" and len(raw) > _MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Pictures can be up to 20 MB.")
        if kind[0] == "text":
            body = raw.decode("utf-8")
            return "text", kind[1], {"pages": 0, "blocks": [["", body]]}
        return kind[0], kind[1], None

    @router.post("/documents/inspect", response_model=FileFacts)
    async def inspect_file(
        request: Request,
        name: str = Query(min_length=1, max_length=200),
        context: int | None = Query(default=None, ge=0),
    ) -> FileFacts:
        """Say how large a file is before it is sent. The request body is the file itself."""
        try:
            kind, _, doc = await _take(await _read_body(request), name)
        except HTTPException as refused:
            return FileFacts(problem=str(refused.detail))
        if doc is None:  # a picture
            return FileFacts()
        tokens = doc_text.size(doc)
        limit = doc_lookup.whole_fits_up_to(context)
        fits = tokens <= limit
        attached = Attachment(
            id="", name=name, kind="text", mime="", size=0, path="", tokens=tokens, pages=doc["pages"]
        )
        [decided] = doc_lookup.decide([attached], "", context)
        return FileFacts(
            kind=kind,  # type: ignore[arg-type]
            pages=doc["pages"],
            tokens=tokens,
            use=decided.use or "whole",
            fits_whole=fits,
            why_not="" if fits else f"Too long: this model takes about {limit:,} tokens at once.",
            ocr="tesseract" if doc.get("ocr") == "tesseract" else "",
            ocr_pages=int(doc.get("ocr_pages") or 0),
        )

    @router.post("/sessions/{session_id}/attachments", response_model=Attachment)
    async def add_attachment(
        session_id: str,
        request: Request,
        name: str = Query(min_length=1, max_length=200),
        use: Literal["", "whole", "parts"] = "",
    ) -> Attachment:
        """Store a file for the next message. The request body is the file itself."""
        folder = await _attachments_dir(session_id)
        raw = await _read_body(request)
        kind, mime, doc = await _take(raw, name)
        attachment_id = uuid.uuid4().hex[:12]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / attachment_id
        path.write_bytes(raw)
        if kind == "document":
            Path(f"{path}.doc.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        item = Attachment(
            id=attachment_id,
            name=Path(name.replace("\\", "/")).name or "file",
            kind=kind,  # type: ignore[arg-type]
            mime=mime,
            size=len(raw),
            path=str(path),
            pages=doc["pages"] if doc else 0,
            tokens=doc_text.size(doc) if doc else 0,
            use=use if doc else "",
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

    @router.post("/sessions/{session_id}/fork", response_model=SessionInfo)
    async def fork_session(session_id: str, body: ForkRequest) -> SessionInfo:
        """Create a new chat branched from an existing non-archived message."""
        parent = await store.get_session(session_id)
        if parent is None:
            raise HTTPException(status_code=404, detail="Session not found")
        new_id = f"s_{uuid.uuid4().hex[:10]}"
        layout = WorkspaceLayout(Path(parent.workspace_root), cfg.global_config_dir)
        old_paths = layout.session_paths(session_id)
        new_paths = layout.session_paths(new_id)
        try:
            created, copied, attachment_ids = await store.fork_session(
                session_id,
                body.message_id,
                title=body.title,
                new_session_id=new_id,
                new_attachments_dir=new_paths.attachments_dir,
            )
        except KeyError:
            raise HTTPException(
                status_code=404,
                detail="That message can no longer be branched from; it is missing or archived.",
            ) from None
        if attachment_ids:
            new_paths.attachments_dir.mkdir(parents=True, exist_ok=True)
            for att_id in attachment_ids:
                if not _ATTACHMENT_ID_RE.fullmatch(att_id):
                    continue
                for suffix in ("", ".json", ".doc.json"):
                    src = old_paths.attachments_dir / f"{att_id}{suffix}"
                    dst = new_paths.attachments_dir / f"{att_id}{suffix}"
                    if not src.is_file():
                        continue
                    if suffix == ".json":
                        meta = Attachment.model_validate_json(src.read_text(encoding="utf-8"))
                        meta = meta.model_copy(update={"path": str(new_paths.attachments_dir / att_id)})
                        dst.write_text(json.dumps(meta.model_dump(), ensure_ascii=False), encoding="utf-8")
                    else:
                        shutil.copy2(src, dst)
        for item in copied:
            TranscriptLogger.append_message(new_paths.transcript_path, item.turn_index, item.message)
        return created

    @router.get("/search", response_model=list[ChatSearchHit])
    async def search_chats(q: str = Query(min_length=2, max_length=200)) -> list[ChatSearchHit]:
        """Find chats by what was written in them."""
        hits = await store.search_messages(q)
        return [ChatSearchHit(session_id=sid, snippet=_snippet(text, q)) for sid, text in hits]

    return router
