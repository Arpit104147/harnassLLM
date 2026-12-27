"""Zero-token iGPU 10k->3k chunk rollover, /checkpoint reset, and archive manifest builder."""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from pathlib import Path
from typing import Any, Literal

from harnass.config import HarnessConfig, ProviderType, RolloverMode
from harnass.engine import token_scale
from harnass.engine.compress import (
    OVERSIZED_MSG_TOKENS,
    build_fast_summary,
    compact_oversized_text,
    synthesize_summary_llm,
)
from harnass.engine.prompt import PromptAssembler, estimate_tokens
from harnass.engine.session_start import SessionStart
from harnass.models import (
    ACT_NOW,
    CRAFT_REVIEW,
    JOB_CHECK,
    JOB_GOAL,
    JOB_TASK,
    TEST_CHECK,
    VERIFY_EDIT,
    ArchiveChunkRecord,
    ChatMessage,
    RolloverOutcome,
    SessionInfo,
    StoredMessage,
    utc_now_iso,
)
from harnass.providers.base import BaseProviderAdapter
from harnass.scrubber import SecretScrubber
from harnass.storage import SessionStore, TranscriptLogger, WorkspaceLayout


_CONSTRAINT_RE = re.compile(
    r"\b(?:must|never|always|don't|do not|instead|prefer|decided|agreed|constraint|"
    r"important|port|deadline|rule|avoid)\b",
    re.IGNORECASE,
)


def group_turns(rows: list[StoredMessage]) -> list[tuple[int, list[StoredMessage]]]:
    """Group StoredMessage rows cleanly by integer `turn_index` without splitting pairs."""
    grouped: OrderedDict[int, list[StoredMessage]] = OrderedDict()
    for row in rows:
        grouped.setdefault(row.turn_index, []).append(row)
    return list(grouped.items())


def extract_chunk_metadata(turns: list[StoredMessage]) -> dict[str, Any]:
    """Deterministically extract topic, files, commands, errors, decisions, and outcomes (<2 ms, 0 LLM tokens)."""
    topic = ""
    files: list[str] = []
    seen_files: set[str] = set()
    commands: list[str] = []
    seen_cmds: set[str] = set()
    errors: list[str] = []
    seen_errs: set[str] = set()
    pins: list[str] = []
    decisions: list[str] = []
    outcomes: list[str] = []
    topics: list[str] = []

    for row in turns:
        msg = row.message
        cleaned = SecretScrubber.scrub(msg.content or "").strip()
        if msg.role == "user" and cleaned and msg.name != ACT_NOW:
            first_line = next((ln.strip() for ln in cleaned.splitlines() if ln.strip()), "")
            topic = topic or first_line[:96]
            topics.append(first_line[:60])
            for line in cleaned.splitlines():
                s = line.strip()
                if s and _CONSTRAINT_RE.search(s) and len(pins) < 5 and s[:120] not in pins:
                    pins.append(s[:120])
        elif msg.role == "assistant" and cleaned and msg.name not in (JOB_TASK, JOB_CHECK, TEST_CHECK, VERIFY_EDIT, CRAFT_REVIEW):
            lines_a = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
            for line in lines_a:
                s = line.lstrip("#*-• ").strip()
                if len(s) >= 12 and _CONSTRAINT_RE.search(s) and len(decisions) < 4 and s[:120] not in decisions:
                    decisions.append(s[:120])
            if lines_a and not msg.tool_calls:
                last_ln = lines_a[-1].lstrip("#*-• ").strip()
                if len(last_ln) >= 12 and not last_ln.endswith("?") and len(outcomes) < 3:
                    outcomes.append(last_ln[:120])

        for tc in msg.tool_calls:
            p = tc.arguments.get("path") or tc.arguments.get("file_path")
            if p and str(p) not in seen_files and len(files) < 10:
                seen_files.add(str(p))
                files.append(str(p))
            cmd = tc.arguments.get("command")
            if cmd and str(cmd) not in seen_cmds and len(commands) < 6:
                seen_cmds.add(str(cmd))
                commands.append(str(cmd).replace("\n", " ")[:64])

        if msg.role == "tool":
            if cleaned.startswith("ERROR:") or "FAILED" in cleaned[:200]:
                first_err = next((ln.strip() for ln in cleaned.splitlines() if ln.strip()), "")
                short_err = first_err[:120]
                if short_err and short_err not in seen_errs and len(errors) < 4:
                    seen_errs.add(short_err)
                    errors.append(short_err)

    return {
        "topic": topic or "General task discussion",
        "files": files,
        "commands": commands,
        "errors": errors,
        "pins": pins,
        "decisions": decisions,
        "outcomes": outcomes,
        "topics": topics,
    }


def format_turns_markdown(
    turns: list[StoredMessage],
    *,
    kind: Literal["rollover", "checkpoint"],
    chunk_name: str,
    turn_start: int,
    turn_end: int,
    metadata: dict[str, Any],
    note: str = "",
) -> tuple[str, list[tuple[int, int, str, str]]]:
    """Render clean Markdown archive chunk and compute exact 1-based FTS5 line index."""
    title_kind = "Task Checkpoint" if kind == "checkpoint" else "Rollover Chunk"
    header = [
        f"# {title_kind}: `{chunk_name}` (Turns {turn_start}-{turn_end})",
        f"- **Topic:** {metadata.get('topic', 'Task context')}",
    ]
    if note.strip():
        header.append(f"- **Checkpoint Note:** {SecretScrubber.scrub(note.strip())}")
    if metadata.get("files"):
        header.append(f"- **Files:** {', '.join(metadata['files'])}")
    if metadata.get("commands"):
        header.append(f"- **Commands:** {'; '.join(metadata['commands'])}")
    if metadata.get("errors"):
        header.append(f"- **Errors:** {' | '.join(metadata['errors'])}")
    if metadata.get("pins"):
        header.append(f"- **Constraints:** {' | '.join(metadata['pins'])}")
    header.append("")

    # Build tuple list `(line_no, turn_index, role, line_text)` cleanly
    lines: list[str] = list(header)
    fts_rows: list[tuple[int, int, str, str]] = [
        (idx, turn_start, "meta", ln) for idx, ln in enumerate(header, start=1) if ln.strip()
    ]

    for turn_idx, items in group_turns(turns):
        t_head = f"## Turn {turn_idx}"
        lines.append(t_head)
        lines.append("")
        for row in items:
            msg = row.message
            if msg.role == "user":
                role_hdr = "### User"
            elif msg.role == "assistant":
                model_tag = f" (`{msg.model_id}`)" if msg.model_id else ""
                role_hdr = f"### Assistant{model_tag}"
            elif msg.role == "tool":
                tname = msg.name or "tool"
                role_hdr = f"### Tool (`{tname}`)"
            else:
                role_hdr = f"### {msg.role.title()}"

            lines.append(role_hdr)
            # Remarks between two steps, such as "Let me look", are no answers. In a long job, the app
            # writes the tasks, and the user may have changed the list since the plan
            of_app = msg.name in (JOB_TASK, JOB_CHECK, TEST_CHECK, VERIFY_EDIT, CRAFT_REVIEW, ACT_NOW) or (
                msg.role == "assistant" and items[0].message.name == JOB_GOAL
            )
            role = "step" if msg.tool_calls or of_app else msg.role
            body = SecretScrubber.scrub(msg.content or "").strip()
            if msg.attachments:
                body += f"\n[Attached: {', '.join(a.name for a in msg.attachments)}]"
            if body:
                for b_ln in body.splitlines():
                    lines.append(b_ln)
                    fts_rows.append((len(lines), turn_idx, role, b_ln))

            if msg.tool_calls:
                calls_desc = "; ".join(
                    f"{tc.name}({json.dumps(tc.arguments, ensure_ascii=False)[:140]})"
                    for tc in msg.tool_calls
                )
                call_line = f"[Tool calls: {SecretScrubber.scrub(calls_desc)}]"
                lines.append(call_line)
                fts_rows.append((len(lines), turn_idx, role, call_line))
            lines.append("")

    text = "\n".join(lines).rstrip() + "\n"
    return text, fts_rows


def _shown(path: Path) -> str:
    """Shorten a path inside `.harness` to how the model reaches it from the project folder."""
    _, found, rest = str(path).partition("/.harness/")
    return f".harness/{rest}" if found else str(path)


def _chat_headlines(chunks: list[ArchiveChunkRecord]) -> str:
    """List how the messages that were put away begin, as far as about 200 tokens reach."""
    rollover_chunks = [ch for ch in chunks if ch.kind != "offload"]
    source = rollover_chunks or chunks
    topics = [t for ch in source for t in (ch.metadata or {}).get("topics") or [ch.summary]]
    shown: list[str] = []
    room = 800
    for topic in reversed(topics):
        room -= len(topic) + 3
        if room < 0:
            break
        shown.insert(0, f"- {topic}")
    if older := len(topics) - len(shown):
        shown.insert(0, f"- ({older} older messages)")
    head = "[EARLIER IN THIS CHAT. Only how each message begins]"
    return "\n".join([head, *shown])


def build_archive_manifest(
    chunks: list[ArchiveChunkRecord],
    *,
    chat_only: bool = False,
    max_recent: int = 5,
) -> str:
    """Build compact Slot 3 `[COMPRESSED HISTORY MANIFEST]` (<250 tokens)."""
    if not chunks:
        return ""
    if chat_only:
        return _chat_headlines(chunks)
    archive_dir = _shown(Path(chunks[-1].file_path).parent)
    lines = [
        f"[COMPRESSED HISTORY MANIFEST — DIR: `{archive_dir}`]",
    ]
    if len(chunks) > max_recent:
        older = chunks[:-max_recent]
        lines.append(
            f"- Earlier chunks ({older[0].chunk_name}..{older[-1].chunk_name}): "
            f"{len(older)} chunks covering turns {older[0].turn_start}-{older[-1].turn_end}."
        )

    for ch in chunks[-max_recent:]:
        meta = ch.metadata or {}
        line = f"- `{ch.chunk_name}` (t{ch.turn_start}-{ch.turn_end}, {ch.line_count}L): {ch.summary}"
        extras: list[str] = []
        if meta.get("files"):
            extras.append(f"files={','.join(meta['files'][:4])}")
        if meta.get("errors"):
            extras.append(f"err={meta['errors'][0]}")
        if extras:
            line += f" [{' | '.join(extras)}]"
        lines.append(line)

    lines.append(
        "To recall: search with path=DIR, then read DIR/<chunk> around the line it found."
    )
    return "\n".join(lines)


def chat_limits(config: HarnessConfig, context_length: int | None) -> tuple[int, int]:
    """Return from how many tokens on a chat is long, and how short it gets then.

    What the user chose counts, but a chat is always shortened before the context of the model is
    full. A quarter of it stays free for the next message and the answer.
    """
    long_from = config.soft_token_cap
    if isinstance(context_length, int) and context_length > 512:
        long_from = min(long_from, context_length * 3 // 4)
    return long_from, min(config.rollover_floor_tokens, long_from * 2 // 3)


class ChunkArchiver:
    """Deterministic <10ms rollover and /checkpoint context compression manager."""

    def __init__(self, *, config: HarnessConfig, store: SessionStore) -> None:
        self.config = config
        self.store = store

    def _estimate_active_tokens(
        self,
        session: SessionInfo,
        active_turns: list[StoredMessage],
        chunks: list[ArchiveChunkRecord],
        *,
        handoff_block: str = "",
        compressed_summary: str | None = None,
        active_turn_index: int | None = None,
        long_from: int | None = None,
    ) -> int:
        layout = WorkspaceLayout(Path(session.workspace_root), self.config.global_config_dir)
        basis = PromptAssembler.basis(self.config, layout, session)
        if compressed_summary is not None:
            basis = {**basis, "compressed_summary": compressed_summary}
        manifest = build_archive_manifest(chunks, chat_only=session.chat_only)

        def _count(turns: list[StoredMessage]) -> int:
            assembled = PromptAssembler.assemble(
                **basis,
                active_messages=[r.message for r in turns],
                archive_manifest=manifest,
                handoff_block=handoff_block,
            )
            return token_scale.correct(
                session.id, session.active_model_id, assembled.estimated_tokens
            )

        tokens = _count(active_turns)
        if session.preserve_thinking and active_turns:
            trimmed, trimmed_count = trim_stale_thinking_turns(
                active_turns,
                active_turn_index=active_turn_index,
                before_tokens=tokens,
                soft_token_cap=long_from or self.config.soft_token_cap,
            )
            if trimmed_count:
                tokens = _count(trimmed)
        return tokens

    def _write_and_index(
        self,
        *,
        layout: WorkspaceLayout,
        session: SessionInfo,
        turns_to_archive: list[StoredMessage],
        kind: Literal["rollover", "checkpoint"],
        chunk_name: str,
        note: str = "",
    ) -> tuple[ArchiveChunkRecord, list[tuple[int, int, str, str]]]:
        paths = layout.session_paths(session.id)
        turn_start = turns_to_archive[0].turn_index
        turn_end = turns_to_archive[-1].turn_index
        meta = extract_chunk_metadata(turns_to_archive)
        topic = str(meta.get("topic") or "Task context")
        summary = f"{topic[:72]}"
        if note.strip():
            summary = f"{SecretScrubber.scrub(note.strip())[:72]} ({topic[:40]})"

        md_text, fts_rows = format_turns_markdown(
            turns_to_archive,
            kind=kind,
            chunk_name=chunk_name,
            turn_start=turn_start,
            turn_end=turn_end,
            metadata=meta,
            note=note,
        )
        chunk_path = paths.archive_dir / chunk_name
        chunk_path.write_text(md_text, encoding="utf-8")
        line_count = len(md_text.splitlines())

        record = ArchiveChunkRecord(
            session_id=session.id,
            chunk_name=chunk_name,
            kind=kind,
            turn_start=turn_start,
            turn_end=turn_end,
            file_path=str(chunk_path),
            line_count=line_count,
            summary=summary,
            metadata=meta,
        )
        return record, fts_rows

    def _update_handoff_for_checkpoint(
        self,
        layout: WorkspaceLayout,
        record: ArchiveChunkRecord,
        note: str,
    ) -> None:
        layout.ensure_initialized()
        existing = (
            layout.handoff_path.read_text(encoding="utf-8")
            if layout.handoff_path.exists()
            else "# Workspace Model Handoff\n"
        )
        marker = "\n## Last saved step\n"
        # Notes of an earlier version have the older heading, which this one replaces
        base = existing.split(marker, 1)[0].split("\n## Latest Subtask Checkpoint\n", 1)[0].rstrip()
        meta = record.metadata or {}
        lines = [
            base,
            marker.strip("\n"),
            f"- **Saved messages:** `{record.file_path}` (Turns {record.turn_start}-{record.turn_end}, {record.line_count} lines)",
            f"- **Summary:** {record.summary}",
        ]
        if note.strip():
            lines.append(f"- **Checkpoint Note:** {SecretScrubber.scrub(note.strip())}")
        if meta.get("files"):
            lines.append(f"- **Files:** {', '.join(meta['files'])}")
        if meta.get("errors"):
            lines.append(f"- **Captured Errors:** {' | '.join(meta['errors'])}")
        lines.append("")
        layout.handoff_path.write_text("\n".join(lines), encoding="utf-8")

    async def _offload_oversized_messages(
        self,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        protect_latest_user_id: int | None = None,
    ) -> tuple[int, ArchiveChunkRecord | None]:
        """Offload oversized active messages (>1,500 tokens) to disk + FTS5 via `compact_content`."""
        raw_turns = await self.store.get_active_turns(session.id, use_compact=False)
        compact_turns = await self.store.get_active_turns(session.id, use_compact=True)
        already_compacted = {
            c.id for r, c in zip(raw_turns, compact_turns, strict=False) if r.message.content != c.message.content
        }

        offloaded = 0
        last_saved: ArchiveChunkRecord | None = None
        paths = layout.session_paths(session.id)
        paths.archive_dir.mkdir(parents=True, exist_ok=True)

        for row in raw_turns:
            if row.id in already_compacted or row.id == protect_latest_user_id:
                continue
            body = row.message.content or ""
            if estimate_tokens(body) < OVERSIZED_MSG_TOKENS:
                continue
            seq = await self.store.next_archive_sequence(session.id, kind="offload")
            chunk_name = f"large_{seq:03d}_t{row.turn_index:03d}_m{row.id}.md"
            meta = extract_chunk_metadata([row])
            md_text, fts_rows = format_turns_markdown(
                [row],
                kind="rollover",
                chunk_name=chunk_name,
                turn_start=row.turn_index,
                turn_end=row.turn_index,
                metadata=meta,
                note="Oversized message offloaded cleanly",
            )
            chunk_path = paths.archive_dir / chunk_name
            chunk_path.write_text(md_text, encoding="utf-8")
            line_count = len(md_text.splitlines())
            record = ArchiveChunkRecord(
                session_id=session.id,
                chunk_name=chunk_name,
                kind="offload",
                turn_start=row.turn_index,
                turn_end=row.turn_index,
                file_path=str(chunk_path),
                line_count=line_count,
                summary=f"Offloaded {row.message.role} message ({line_count}L)",
                metadata=meta,
            )
            last_saved = await self.store.save_archive_chunk(record)
            await self.store.index_archive_lines(
                session.id, last_saved.chunk_name, last_saved.file_path, fts_rows
            )
            content_start = next((ln_no for ln_no, _, r_tag, _ in fts_rows if r_tag != "meta"), 1)
            stub = compact_oversized_text(
                body,
                chunk_rel_path=_shown(chunk_path),
                start_line=content_start,
                end_line=line_count,
            )
            await self.store.set_message_compact_content(session.id, row.id, stub)
            offloaded += 1

        return offloaded, last_saved

    async def archive_turns(
        self,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        force: bool = False,
        all_turns: bool = False,
        protect_turn_index: int | None = None,
        keep_recent_turns: int | None = None,
        preserve_handoff_note: bool = False,
        context_length: int | None = None,
    ) -> tuple[RolloverOutcome, list[StoredMessage]]:
        """Losslessly archive older (or all) turns + offload oversized messages.

        Returns `(outcome, raw_turns_affected)` so callers like `/fast-compress` and `/compress`
        can summarize the exact turns that were moved out of hot context.
        """
        long_from, floor = chat_limits(self.config, context_length)
        active_turns = await self.store.get_active_turns(session.id, use_compact=True)
        raw_active_turns = await self.store.get_active_turns(session.id, use_compact=False)
        raw_by_id = {r.id: r for r in raw_active_turns}
        chunks = await self.store.list_archive_chunks(session.id)
        before_tokens = self._estimate_active_tokens(
            session,
            active_turns,
            chunks,
            handoff_block=session.active_handoff_note,
            active_turn_index=protect_turn_index,
            long_from=long_from,
        )

        if not active_turns:
            return (
                RolloverOutcome(
                    triggered=False,
                    kind="none",
                    reason="No active messages to archive.",
                    before_tokens=before_tokens,
                    after_tokens=before_tokens,
                    manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
                ),
                [],
            )

        if not force and before_tokens <= long_from:
            return (
                RolloverOutcome(
                    triggered=False,
                    kind="none",
                    reason="Hot prompt is within soft token cap.",
                    before_tokens=before_tokens,
                    after_tokens=before_tokens,
                    manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
                ),
                [],
            )

        if not force and session.rollover_mode == RolloverMode.OFF:
            return (
                RolloverOutcome(
                    triggered=False,
                    kind="none",
                    reason="Auto-rollover is OFF.",
                    before_tokens=before_tokens,
                    after_tokens=before_tokens,
                    manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
                ),
                [],
            )

        if not force and session.rollover_mode == RolloverMode.ASK:
            return (
                RolloverOutcome(
                    triggered=False,
                    kind="suggested",
                    reason=(
                        f"Hot prompt (~{before_tokens:,} tokens) exceeded soft cap "
                        f"({long_from:,}); awaiting user confirmation to compress."
                    ),
                    before_tokens=before_tokens,
                    after_tokens=before_tokens,
                    manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
                ),
                [],
            )

        groups = group_turns(active_turns)
        keep_n = (
            0
            if all_turns
            else (
                keep_recent_turns
                if keep_recent_turns is not None
                else self.config.rollover_keep_recent_turns
            )
        )

        if all_turns:
            cand_groups = list(groups)
            protected_groups: list[tuple[int, list[StoredMessage]]] = []
        elif protect_turn_index is not None:
            cand_groups = [(t, ms) for t, ms in groups if t < protect_turn_index]
            protected_groups = [(t, ms) for t, ms in groups if t >= protect_turn_index]
            if len(cand_groups) > keep_n:
                extra_keep = max(0, keep_n - len(protected_groups))
                if extra_keep > 0:
                    protected_groups = cand_groups[-extra_keep:] + protected_groups
                    cand_groups = cand_groups[:-extra_keep]
        else:
            if len(groups) <= 1:
                cand_groups = []
                protected_groups = groups
            else:
                eff_keep = min(keep_n, len(groups) - 1)
                cand_groups = groups[:-eff_keep] if eff_keep > 0 else groups
                protected_groups = groups[-eff_keep:] if eff_keep > 0 else []

        archived_raw: list[StoredMessage] = []
        saved_chunk: ArchiveChunkRecord | None = None
        t_start: int | None = None
        t_end: int | None = None

        if cand_groups:
            keep_msgs = [r for _, ms in protected_groups for r in ms]
            to_archive_groups: list[tuple[int, list[StoredMessage]]] = []
            if all_turns or force:
                to_archive_groups = list(cand_groups)
            else:
                rem_candidates = list(cand_groups)
                while rem_candidates:
                    candidate_hot = [r for _, ms in rem_candidates for r in ms] + keep_msgs
                    est_hot = self._estimate_active_tokens(
                        session,
                        candidate_hot,
                        chunks,
                        handoff_block=session.active_handoff_note,
                        active_turn_index=protect_turn_index,
                    )
                    if est_hot <= floor and to_archive_groups:
                        break
                    to_archive_groups.append(rem_candidates.pop(0))
                if not to_archive_groups:
                    to_archive_groups = list(cand_groups)

            turns_flat = [r for _, ms in to_archive_groups for r in ms]
            archived_raw = [raw_by_id.get(r.id, r) for r in turns_flat]
            seq = await self.store.next_archive_sequence(session.id, kind="rollover")
            t_start = archived_raw[0].turn_index
            t_end = archived_raw[-1].turn_index
            chunk_name = f"chunk_{seq:03d}_t{t_start:03d}-t{t_end:03d}.md"

            record, fts_rows = self._write_and_index(
                layout=layout,
                session=session,
                turns_to_archive=archived_raw,
                kind="rollover",
                chunk_name=chunk_name,
            )
            saved_chunk = await self.store.save_archive_chunk(record)
            await self.store.index_archive_lines(
                session.id, saved_chunk.chunk_name, saved_chunk.file_path, fts_rows
            )
            await self.store.mark_messages_archived(session.id, [r.id for r in archived_raw])
            paths = layout.session_paths(session.id)
            TranscriptLogger.append_marker(
                paths.transcript_path,
                "rollover",
                {
                    "chunk_name": saved_chunk.chunk_name,
                    "turn_start": t_start,
                    "turn_end": t_end,
                    "archived_messages": len(archived_raw),
                },
            )

        # Also offload any oversized message still sitting in kept turns (e.g. a 1-turn huge paste!)
        protect_user_id: int | None = None
        if protect_turn_index is not None:
            for r in reversed(active_turns):
                if r.turn_index == protect_turn_index and r.message.role == "user":
                    protect_user_id = r.id
                    break
        offloaded_count = 0
        offloaded_chunk: ArchiveChunkRecord | None = None
        cur_active = await self.store.get_active_turns(session.id, use_compact=True)
        cur_chunks = await self.store.list_archive_chunks(session.id)
        cur_tokens = self._estimate_active_tokens(
            session,
            cur_active,
            cur_chunks,
            handoff_block=session.active_handoff_note,
            active_turn_index=protect_turn_index,
        )
        if not archived_raw or cur_tokens > floor:
            offloaded_count, offloaded_chunk = await self._offload_oversized_messages(
                session=session,
                layout=layout,
                protect_latest_user_id=protect_user_id,
            )

        if not archived_raw and offloaded_count == 0:
            return (
                RolloverOutcome(
                    triggered=False,
                    kind="none",
                    reason="Too few completed older turns to archive safely.",
                    before_tokens=before_tokens,
                    after_tokens=before_tokens,
                    manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
                ),
                [],
            )

        update_kwargs: dict[str, Any] = {
            "last_prefix_hash": "",
            "last_prefix_len": 0,
        }
        if not preserve_handoff_note:
            update_kwargs["active_handoff_note"] = ""
        await self.store.update_session_settings(session.id, **update_kwargs)
        SessionStart.forget(layout, session.id)

        new_active = await self.store.get_active_turns(session.id, use_compact=True)
        new_chunks = await self.store.list_archive_chunks(session.id)
        after_tokens = self._estimate_active_tokens(
            session,
            new_active,
            new_chunks,
            handoff_block=session.active_handoff_note if preserve_handoff_note else "",
            active_turn_index=protect_turn_index,
        )
        manifest = build_archive_manifest(new_chunks, chat_only=session.chat_only)
        primary_chunk = saved_chunk or offloaded_chunk
        reason_parts: list[str] = []
        if saved_chunk is not None and t_start is not None and t_end is not None:
            reason_parts.append(f"Archived turns {t_start}-{t_end} to `{saved_chunk.chunk_name}`.")
        if offloaded_count:
            reason_parts.append(f"Offloaded {offloaded_count} oversized message(s) to disk.")
        affected_for_summary = archived_raw or raw_active_turns
        return (
            RolloverOutcome(
                triggered=True,
                kind="rollover",
                reason=" ".join(reason_parts),
                archived_messages=len(archived_raw),
                offloaded_messages=offloaded_count,
                turn_start=t_start,
                turn_end=t_end,
                before_tokens=before_tokens,
                after_tokens=after_tokens,
                chunk=primary_chunk,
                manifest=manifest,
            ),
            affected_for_summary,
        )

    async def fast_compress(
        self,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        focus: str = "",
        all_turns: bool = False,
        keep_recent_turns: int | None = None,
        protect_turn_index: int | None = None,
        preserve_handoff_note: bool = False,
        context_length: int | None = None,
    ) -> RolloverOutcome:
        """Option A (`/fast-compress`): 0-LLM deterministic State Card + lossless archive."""
        raw_before = await self.store.get_active_turns(session.id, use_compact=False)
        if not raw_before and not session.compressed_summary:
            chunks = await self.store.list_archive_chunks(session.id)
            toks = self._estimate_active_tokens(session, [], chunks)
            return RolloverOutcome(
                triggered=False,
                kind="none",
                reason="No active messages to compress.",
                before_tokens=toks,
                after_tokens=toks,
                manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
            )

        chunks_before = await self.store.list_archive_chunks(session.id)
        active_compact_before = await self.store.get_active_turns(session.id, use_compact=True)
        before_tokens = self._estimate_active_tokens(
            session,
            active_compact_before,
            chunks_before,
            handoff_block=session.active_handoff_note,
            active_turn_index=protect_turn_index,
        )

        arch_out, affected_turns = await self.archive_turns(
            session=session,
            layout=layout,
            force=True,
            all_turns=all_turns,
            protect_turn_index=protect_turn_index,
            keep_recent_turns=keep_recent_turns,
            preserve_handoff_note=preserve_handoff_note,
            context_length=context_length,
        )
        turns_to_summarize = affected_turns or raw_before
        summary = build_fast_summary(
            turns_to_summarize,
            previous_summary=session.compressed_summary,
            focus=focus,
            chat_only=session.chat_only,
        )
        now_iso = utc_now_iso()
        updated_session = await self.store.update_session_settings(
            session.id,
            compressed_summary=summary,
            compressed_summary_mode="fast",
            compressed_summary_updated_at=now_iso,
            last_prefix_hash="",
            last_prefix_len=0,
        )
        SessionStart.forget(layout, session.id)
        new_active = await self.store.get_active_turns(session.id, use_compact=True)
        new_chunks = await self.store.list_archive_chunks(session.id)
        after_tokens = self._estimate_active_tokens(
            updated_session,
            new_active,
            new_chunks,
            handoff_block=updated_session.active_handoff_note if preserve_handoff_note else "",
            compressed_summary=summary,
            active_turn_index=protect_turn_index,
        )
        manifest = build_archive_manifest(new_chunks, chat_only=session.chat_only)
        base_reason = arch_out.reason if arch_out.triggered else "Built 0-LLM State Card for active chat."
        return RolloverOutcome(
            triggered=True,
            kind="fast_compress",
            reason=f"Fast-compressed session (0 LLM). {base_reason}".strip(),
            archived_messages=arch_out.archived_messages,
            offloaded_messages=arch_out.offloaded_messages,
            turn_start=arch_out.turn_start,
            turn_end=arch_out.turn_end,
            before_tokens=before_tokens,
            after_tokens=after_tokens,
            chunk=arch_out.chunk,
            manifest=manifest,
            summary=summary,
            summary_mode="fast",
        )

    async def llm_compress(
        self,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        adapter: BaseProviderAdapter | None,
        focus: str = "",
        all_turns: bool = False,
        keep_recent_turns: int | None = None,
        context_length: int | None = None,
    ) -> RolloverOutcome:
        """Option B (`/compress`): 2-Stage Hybrid low-budget LLM summary + lossless archive."""
        raw_before = await self.store.get_active_turns(session.id, use_compact=False)
        if not raw_before and not session.compressed_summary:
            chunks = await self.store.list_archive_chunks(session.id)
            toks = self._estimate_active_tokens(session, [], chunks)
            return RolloverOutcome(
                triggered=False,
                kind="none",
                reason="No active messages to compress.",
                before_tokens=toks,
                after_tokens=toks,
                manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
            )

        chunks_before = await self.store.list_archive_chunks(session.id)
        active_compact_before = await self.store.get_active_turns(session.id, use_compact=True)
        before_tokens = self._estimate_active_tokens(
            session,
            active_compact_before,
            chunks_before,
            handoff_block=session.active_handoff_note,
        )

        arch_out, affected_turns = await self.archive_turns(
            session=session,
            layout=layout,
            force=True,
            all_turns=all_turns,
            keep_recent_turns=keep_recent_turns,
            context_length=context_length,
        )
        turns_to_summarize = affected_turns or raw_before
        summary, mode_used, fallback_note = await synthesize_summary_llm(
            adapter,
            model_id=session.active_model_id,
            turns=turns_to_summarize,
            previous_summary=session.compressed_summary,
            focus=focus,
            chat_only=session.chat_only,
            # A model on this computer reads 1,800 tokens and writes 450 in one to two minutes
            timeout_s=45.0 if session.provider == ProviderType.OPENAI_COMPAT else 180.0,
            session_id=session.id,
        )
        now_iso = utc_now_iso()
        updated_session = await self.store.update_session_settings(
            session.id,
            compressed_summary=summary,
            compressed_summary_mode=mode_used,
            compressed_summary_updated_at=now_iso,
            last_prefix_hash="",
            last_prefix_len=0,
        )
        SessionStart.forget(layout, session.id)
        new_active = await self.store.get_active_turns(session.id, use_compact=True)
        new_chunks = await self.store.list_archive_chunks(session.id)
        after_tokens = self._estimate_active_tokens(
            updated_session,
            new_active,
            new_chunks,
            compressed_summary=summary,
        )
        manifest = build_archive_manifest(new_chunks, chat_only=session.chat_only)
        kind_out: Literal["compress", "fast_compress"] = "compress" if mode_used == "llm" else "fast_compress"
        label = "Smart-compressed session." if mode_used == "llm" else "Compressed session (fast fallback)."
        base_reason = arch_out.reason if arch_out.triggered else ""
        return RolloverOutcome(
            triggered=True,
            kind=kind_out,
            reason=" ".join(p for p in (label, base_reason, fallback_note) if p),
            archived_messages=arch_out.archived_messages,
            offloaded_messages=arch_out.offloaded_messages,
            turn_start=arch_out.turn_start,
            turn_end=arch_out.turn_end,
            before_tokens=before_tokens,
            after_tokens=after_tokens,
            chunk=arch_out.chunk,
            manifest=manifest,
            summary=summary,
            summary_mode=mode_used,
            fallback_note=fallback_note,
        )

    async def compress_turns(
        self,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        force: bool = False,
        protect_turn_index: int | None = None,
        keep_recent_turns: int | None = None,
        preserve_handoff_note: bool = False,
        context_length: int | None = None,
    ) -> RolloverOutcome:
        """Archive oldest active turn groups down toward `rollover_floor_tokens` (~2.8k).

        When triggered automatically (`force=False`) and `auto_rollover_strategy == 'fast_compress'`,
        also updates the deterministic 0-LLM State Card.
        """
        if not force and self.config.auto_rollover_strategy == "fast_compress":
            long_from, _ = chat_limits(self.config, context_length)
            active_turns = await self.store.get_active_turns(session.id, use_compact=True)
            chunks = await self.store.list_archive_chunks(session.id)
            est = self._estimate_active_tokens(
                session,
                active_turns,
                chunks,
                handoff_block=session.active_handoff_note,
                active_turn_index=protect_turn_index,
                long_from=long_from,
            )
            if active_turns and est > long_from and session.rollover_mode == RolloverMode.AUTO:
                return await self.fast_compress(
                    session=session,
                    layout=layout,
                    keep_recent_turns=keep_recent_turns,
                    protect_turn_index=protect_turn_index,
                    preserve_handoff_note=preserve_handoff_note,
                    context_length=context_length,
                )
        outcome, _ = await self.archive_turns(
            session=session,
            layout=layout,
            force=force,
            protect_turn_index=protect_turn_index,
            keep_recent_turns=keep_recent_turns,
            preserve_handoff_note=preserve_handoff_note,
            context_length=context_length,
        )
        return outcome

    async def checkpoint(
        self,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        note: str = "",
    ) -> RolloverOutcome:
        """Archive completed subtask turns cleanly into `task_NNN.md` and reset hot prompt."""
        active_turns = await self.store.get_active_turns(session.id)
        chunks = await self.store.list_archive_chunks(session.id)
        before_tokens = self._estimate_active_tokens(
            session,
            active_turns,
            chunks,
            handoff_block=session.active_handoff_note,
        )

        if not active_turns:
            return RolloverOutcome(
                triggered=False,
                kind="none",
                reason="No active turns to checkpoint.",
                before_tokens=before_tokens,
                after_tokens=before_tokens,
                manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
            )

        seq = await self.store.next_archive_sequence(session.id, kind="checkpoint")
        t_start = active_turns[0].turn_index
        t_end = active_turns[-1].turn_index
        chunk_name = f"task_{seq:03d}_t{t_start:03d}-t{t_end:03d}.md"

        record, fts_rows = self._write_and_index(
            layout=layout,
            session=session,
            turns_to_archive=active_turns,
            kind="checkpoint",
            chunk_name=chunk_name,
            note=note,
        )
        saved = await self.store.save_archive_chunk(record)
        await self.store.index_archive_lines(
            session.id, saved.chunk_name, saved.file_path, fts_rows
        )
        await self.store.mark_messages_archived(session.id, [r.id for r in active_turns])
        self._update_handoff_for_checkpoint(layout, saved, note)
        await self.store.update_session_settings(
            session.id,
            active_handoff_note="",
            last_prefix_hash="",
            last_prefix_len=0,
        )

        SessionStart.forget(layout, session.id)
        paths = layout.session_paths(session.id)
        TranscriptLogger.append_marker(
            paths.transcript_path,
            "checkpoint",
            {
                "chunk_name": saved.chunk_name,
                "turn_start": t_start,
                "turn_end": t_end,
                "note": note,
            },
        )

        new_chunks = await self.store.list_archive_chunks(session.id)
        after_tokens = self._estimate_active_tokens(
            session, [], new_chunks
        )
        manifest = build_archive_manifest(new_chunks, chat_only=session.chat_only)
        return RolloverOutcome(
            triggered=True,
            kind="checkpoint",
            reason=f"Checkpointed turns {t_start}-{t_end} into `{saved.chunk_name}`.",
            archived_messages=len(active_turns),
            turn_start=t_start,
            turn_end=t_end,
            before_tokens=before_tokens,
            after_tokens=after_tokens,
            chunk=saved,
            manifest=manifest,
        )


def trim_stale_thinking_turns(
    turns: list[StoredMessage],
    *,
    active_turn_index: int | None,
    before_tokens: int,
    soft_token_cap: int,
    threshold_ratio: float = 0.80,
) -> tuple[list[StoredMessage], int]:
    """Strip thinking traces from older completed turns once hot prompt nears soft cap."""
    trigger_tokens = int(soft_token_cap * threshold_ratio)
    if before_tokens <= trigger_tokens or not turns:
        return turns, 0
    cutoff_turn = (
        active_turn_index
        if active_turn_index is not None
        else max(r.turn_index for r in turns)
    )
    trimmed_count = 0
    out: list[StoredMessage] = []
    for row in turns:
        if (
            row.turn_index < cutoff_turn
            and row.message.role == "assistant"
            and row.message.thinking.strip()
        ):
            out.append(
                row.model_copy(
                    update={"message": row.message.model_copy(update={"thinking": ""})}
                )
            )
            trimmed_count += 1
        else:
            out.append(row)
    return (out if trimmed_count else turns), trimmed_count


def _prune_key(index: int, msg: ChatMessage) -> str:
    return msg.tool_call_id or f"idx_{index}"


def apply_pruned_tool_stubs(
    messages: list[ChatMessage],
    pruned_stubs: dict[str, str],
) -> list[ChatMessage]:
    """Return message list with previously pruned tool results swapped for compact stubs."""
    if not pruned_stubs:
        return messages
    out: list[ChatMessage] = []
    for idx, msg in enumerate(messages):
        if msg.role == "tool":
            key = _prune_key(idx, msg)
            stub = pruned_stubs.get(key)
            if stub is not None:
                out.append(msg.model_copy(update={"content": stub}))
                continue
        out.append(msg)
    return out


def prune_intra_turn_tool_outputs(
    *,
    messages: list[ChatMessage],
    pruned_stubs: dict[str, str],
    scratch_dir: Path,
    turn_index: int,
    before_tokens: int,
    soft_token_cap: int,
    target_floor_tokens: int,
    keep_recent_tools: int = 2,
) -> tuple[list[ChatMessage], RolloverOutcome | None]:
    """Offload older oversized tool results within an active multi-step turn to scratch."""
    if before_tokens <= soft_token_cap:
        return messages, None

    tool_indices = [i for i, m in enumerate(messages) if m.role == "tool"]
    if len(tool_indices) <= keep_recent_tools:
        return messages, None

    protect_from = tool_indices[-keep_recent_tools]
    candidates: list[int] = []
    for i in tool_indices:
        if i >= protect_from:
            break
        key = _prune_key(i, messages[i])
        if key not in pruned_stubs and len(messages[i].content or "") > 350:
            candidates.append(i)

    if not candidates:
        return messages, None

    scratch_path = scratch_dir / f"turn_{turn_index:03d}_tool_cache.md"
    scratch_path.parent.mkdir(parents=True, exist_ok=True)
    existing_lines = (
        len(scratch_path.read_text(encoding="utf-8").splitlines())
        if scratch_path.exists()
        else 0
    )
    cursor_line = existing_lines + 1
    appended_blocks: list[str] = []
    est_tokens = before_tokens
    pruned_count = 0

    for i in candidates:
        msg = messages[i]
        raw_body = SecretScrubber.scrub(msg.content or "")
        raw_lines = raw_body.splitlines() or [""]
        header = f"## {msg.name or 'tool'} ({_prune_key(i, msg)})"
        block_lines = [header, *raw_lines, ""]
        content_start = cursor_line + 1
        content_end = content_start + len(raw_lines) - 1
        cursor_line += len(block_lines)
        appended_blocks.append("\n".join(block_lines))

        stub = (
            f"[Pruned {msg.name or 'tool'} ({len(raw_body):,} chars, {len(raw_lines)}L) "
            f"-> {_shown(scratch_path)} lines {content_start}-{content_end}; read it if needed]"
        )
        key = _prune_key(i, msg)
        pruned_stubs[key] = stub
        pruned_count += 1
        saved_tok = max(0, estimate_tokens(msg.content) - estimate_tokens(stub))
        est_tokens = max(0, est_tokens - saved_tok)
        if est_tokens <= target_floor_tokens:
            break

    if not pruned_count:
        return messages, None

    with scratch_path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(appended_blocks))

    updated_msgs = apply_pruned_tool_stubs(messages, pruned_stubs)
    outcome = RolloverOutcome(
        triggered=True,
        kind="rollover",
        reason=(
            f"Pruned {pruned_count} earlier tool output(s) in current turn to `{scratch_path.name}`."
        ),
        archived_messages=pruned_count,
        turn_start=turn_index,
        turn_end=turn_index,
        before_tokens=before_tokens,
        after_tokens=est_tokens,
    )
    return updated_msgs, outcome
