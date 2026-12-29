"""Routes for what a session has behind it: its notes, its messages, and the parts that were put away or shortened."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.archive import ChunkArchiver, build_archive_manifest
from harnass.models import ArchiveChunkRecord, RolloverOutcome, StoredMessage
from harnass.providers import BaseProviderAdapter
from harnass.server.live_turns import LiveTurns
from harnass.server.sessions import find_session
from harnass.storage import SessionStore, TranscriptLogger, WorkspaceLayout
from harnass.text_files import read_own, read_text

# How much of a saved file the side panel shows. The model gets far less at once
_LINES_TO_SHOW = 2_000


class CheckpointRequest(BaseModel):
    """Optional note for archiving the active subtask via `/checkpoint`."""

    note: str = ""
    context_length: int | None = None


class ArchiveRequest(BaseModel):
    """Parameters for manual `/archive` lossless chunk rollover."""

    all_turns: bool = False
    keep_recent_turns: int | None = None
    context_length: int | None = None


class CompressRequest(BaseModel):
    """Parameters for manual `/compress` or `/fast-compress` summarization + archive."""

    mode: Literal["llm", "fast", "archive"] = "llm"
    focus: str = ""
    all_turns: bool = False
    keep_recent_turns: int | None = None
    context_length: int | None = None


class WorklogResponse(BaseModel):
    """Session worklog and workspace handoff document contents."""

    session_id: str
    worklog_path: str
    handoff_path: str
    worklog: str
    handoff: str


class TranscriptResponse(BaseModel):
    """Full lossless session transcript metadata and messages."""

    session_id: str
    transcript_path: str
    message_count: int
    messages: list[StoredMessage]
    jsonl_count: int


class ArchivesResponse(BaseModel):
    """Archived rollover chunks, compressed summary card, and compact Slot 3 manifest."""

    session_id: str
    chunks: list[ArchiveChunkRecord]
    manifest: str
    compressed_summary: str = ""
    compressed_summary_mode: str = ""
    compressed_summary_updated_at: str = ""


class ScratchFileEntry(BaseModel):
    """Metadata for a single file under `.harness/scratch/`."""

    name: str
    path: str
    size_bytes: int
    line_count: int


class ScratchListResponse(BaseModel):
    """List of `.harness/scratch/` logs and cached web pages."""

    session_id: str
    files: list[ScratchFileEntry]


class TextSliceResponse(BaseModel):
    """Bounded line slice read from a scratch or archive file."""

    name: str
    path: str
    start_line: int
    end_line: int
    total_lines: int
    content: str


def _saved_logs(folder: Path) -> list[ScratchFileEntry]:
    """The files in a folder, the newest first, with the number of their lines."""
    found: list[tuple[float, ScratchFileEntry]] = []
    for path in folder.iterdir() if folder.is_dir() else ():
        with suppress(OSError):  # it can be deleted meanwhile
            if not path.is_file():
                continue
            info, lines, last = path.stat(), 0, b""
            with path.open("rb") as log:
                while part := log.read(1 << 20):
                    lines += part.count(b"\n")
                    last = part[-1:]
            entry = ScratchFileEntry(name=path.name, path=str(path), size_bytes=info.st_size, line_count=lines + (last not in (b"", b"\n")))
            found.append((info.st_mtime, entry))
    return [entry for _, entry in sorted(found, key=lambda one: one[0], reverse=True)]


def _lines_from(path: Path, start: int) -> tuple[list[str], int]:
    """The lines to show, and how many there are. Behind the end, the last line is shown."""
    shown: list[str] = []
    total, last = 0, ""
    with path.open(encoding="utf-8", errors="replace") as log:
        for total, line in enumerate(log, start=1):
            last = line.rstrip("\n")
            if start <= total < start + _LINES_TO_SHOW:
                shown.append(last)
    return shown or ([last] if total else []), total


def build_session_history_router(
    cfg: HarnessConfig, store: SessionStore, turns: LiveTurns, get_adapter: Callable[[ProviderType], BaseProviderAdapter]
) -> APIRouter:
    router = APIRouter()

    @router.get("/sessions/{session_id}/worklog", response_model=WorklogResponse)
    async def get_worklog(session_id: str) -> WorklogResponse:
        session = await find_session(store, session_id)
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        paths = ws_layout.session_paths(session_id, create=False)
        worklog = (
            read_own(paths.worklog_path)
            if paths.worklog_path.exists()
            else ""
        )
        handoff = (
            read_text(ws_layout.handoff_path)
            if ws_layout.handoff_path.exists()
            else ""
        )
        return WorklogResponse(
            session_id=session_id,
            worklog_path=str(paths.worklog_path),
            handoff_path=str(ws_layout.handoff_path),
            worklog=worklog,
            handoff=handoff,
        )

    @router.get("/sessions/{session_id}/transcript", response_model=TranscriptResponse)
    async def get_transcript(session_id: str) -> TranscriptResponse:
        session = await find_session(store, session_id)
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        paths = ws_layout.session_paths(session_id, create=False)
        messages = await store.get_all_messages(session_id, include_archived=True)
        entries = TranscriptLogger.read_entries(paths.transcript_path)
        return TranscriptResponse(
            session_id=session_id,
            transcript_path=str(paths.transcript_path),
            message_count=len(messages),
            messages=messages,
            jsonl_count=len(entries),
        )

    @router.get("/sessions/{session_id}/archives", response_model=ArchivesResponse)
    async def list_session_archives(session_id: str) -> ArchivesResponse:
        session = await find_session(store, session_id)
        chunks = await store.list_archive_chunks(session_id)
        return ArchivesResponse(
            session_id=session_id,
            chunks=chunks,
            manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
            compressed_summary=session.compressed_summary,
            compressed_summary_mode=session.compressed_summary_mode,
            compressed_summary_updated_at=session.compressed_summary_updated_at,
        )

    @router.delete("/sessions/{session_id}/compressed-summary", response_model=ArchivesResponse)
    async def clear_session_compressed_summary(session_id: str) -> ArchivesResponse:
        if turns.is_running(session_id):
            raise HTTPException(status_code=409, detail="Cannot clear summary while a turn is running.")
        await find_session(store, session_id)
        updated = await store.update_session_settings(
            session_id,
            compressed_summary="",
            compressed_summary_mode="",
            compressed_summary_updated_at="",
            last_prefix_hash="",
            last_prefix_len=0,
        )
        chunks = await store.list_archive_chunks(session_id)
        return ArchivesResponse(
            session_id=session_id,
            chunks=chunks,
            manifest=build_archive_manifest(chunks, chat_only=updated.chat_only),
            compressed_summary=updated.compressed_summary,
            compressed_summary_mode=updated.compressed_summary_mode,
            compressed_summary_updated_at=updated.compressed_summary_updated_at,
        )

    @router.get("/sessions/{session_id}/archives/read", response_model=TextSliceResponse)
    async def read_archive_slice(
        session_id: str,
        chunk_name: str = Query(...),
        start_line: int = Query(default=1, ge=1),
    ) -> TextSliceResponse:
        session = await find_session(store, session_id)
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        paths = ws_layout.session_paths(session_id, create=False)
        target = (paths.archive_dir / Path(chunk_name).name).resolve()
        if target.parent != paths.archive_dir.resolve() or not target.exists():
            raise HTTPException(status_code=404, detail="Archive chunk not found")
        lines, total = await asyncio.to_thread(_lines_from, target, start_line)
        start = min(start_line, max(1, total))
        end = min(total, start + _LINES_TO_SHOW - 1)
        return TextSliceResponse(
            name=target.name,
            path=str(target),
            start_line=start,
            end_line=end,
            total_lines=total,
            content="\n".join(lines),
        )

    @router.get("/sessions/{session_id}/scratch", response_model=ScratchListResponse)
    async def list_scratch_files(session_id: str) -> ScratchListResponse:
        session = await find_session(store, session_id)
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        # The logs of a project can be some hundred megabytes, so they are not read here
        return ScratchListResponse(session_id=session_id, files=await asyncio.to_thread(_saved_logs, ws_layout.scratch_dir))

    @router.get("/sessions/{session_id}/scratch/read", response_model=TextSliceResponse)
    async def read_scratch_slice(
        session_id: str,
        name: str = Query(...),
        start_line: int = Query(default=1, ge=1),
    ) -> TextSliceResponse:
        session = await find_session(store, session_id)
        ws_layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        target = (ws_layout.scratch_dir / Path(name).name).resolve()
        if target.parent != ws_layout.scratch_dir.resolve() or not target.exists():
            raise HTTPException(status_code=404, detail="Scratch file not found")
        lines, total = await asyncio.to_thread(_lines_from, target, start_line)
        start = min(start_line, max(1, total))
        end = min(total, start + _LINES_TO_SHOW - 1)
        return TextSliceResponse(
            name=target.name,
            path=str(target),
            start_line=start,
            end_line=end,
            total_lines=total,
            content="\n".join(lines),
        )

    @router.post("/sessions/{session_id}/archive", response_model=RolloverOutcome)
    async def archive_session(
        session_id: str, body: ArchiveRequest | None = None
    ) -> RolloverOutcome:
        session = await find_session(store, session_id)
        async with turns.hold(session_id):
            outcome, _ = await ChunkArchiver(config=cfg, store=store).archive_turns(
                session=session,
                layout=WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir),
                force=True,
                all_turns=bool(body and body.all_turns),
                keep_recent_turns=body.keep_recent_turns if body else None,
                context_length=body.context_length if body else None,
            )
        return outcome

    @router.post("/sessions/{session_id}/compress", response_model=RolloverOutcome)
    async def compress_session(
        session_id: str, body: CompressRequest | None = None
    ) -> RolloverOutcome:
        session = await find_session(store, session_id)
        async with turns.hold(session_id) as stop:  # with a model it can take two minutes
            ws_root = Path(session.workspace_root)
            ws_layout = WorkspaceLayout(ws_root, cfg.global_config_dir)
            archiver = ChunkArchiver(config=cfg, store=store)
            mode = body.mode if body else "llm"
            focus = body.focus if body else ""
            all_turns = bool(body and body.all_turns)
            keep_recent = body.keep_recent_turns if body else None
            context = body.context_length if body else None
            if mode == "archive":
                outcome, _ = await archiver.archive_turns(
                    session=session,
                    layout=ws_layout,
                    force=True,
                    all_turns=all_turns,
                    keep_recent_turns=keep_recent,
                    context_length=context,
                )
                return outcome
            if mode == "fast":
                return await archiver.fast_compress(
                    session=session,
                    layout=ws_layout,
                    focus=focus,
                    all_turns=all_turns,
                    keep_recent_turns=keep_recent,
                    context_length=context,
                )
            return await archiver.llm_compress(
                session=session,
                layout=ws_layout,
                adapter=get_adapter(session.provider),
                focus=focus,
                all_turns=all_turns,
                keep_recent_turns=keep_recent,
                context_length=context,
                cancel_event=stop,
            )

    @router.post("/sessions/{session_id}/checkpoint", response_model=RolloverOutcome)
    async def checkpoint_session(
        session_id: str, body: CheckpointRequest | None = None
    ) -> RolloverOutcome:
        session = await find_session(store, session_id)
        async with turns.hold(session_id):
            return await ChunkArchiver(config=cfg, store=store).checkpoint(
                session=session,
                layout=WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir),
                note=body.note if body else "",
                context_length=body.context_length if body else None,
            )

    return router
