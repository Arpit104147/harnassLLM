"""Zero-token iGPU 10k->3k chunk rollover, /checkpoint reset, and archive manifest builder."""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from pathlib import Path
from typing import Any, Literal

from harnass.config import HarnessConfig, RolloverMode
from harnass.engine import token_scale
from harnass.engine.prompt import PromptAssembler, estimate_tokens
from harnass.engine.session_start import SessionStart
from harnass.models import (
    ACT_NOW,
    CRAFT_REVIEW,
    JOB_CHECK,
    JOB_GOAL,
    JOB_TASK,
    TEST_CHECK,
    ArchiveChunkRecord,
    ChatMessage,
    RolloverOutcome,
    SessionInfo,
    StoredMessage,
)
from harnass.scrubber import SecretScrubber
from harnass.storage import SessionStore, TranscriptLogger, WorkspaceLayout


_CONSTRAINT_RE = re.compile(
    r"\b(?:must|never|always|constraint|important|port|deadline|rule|avoid)\b",
    re.IGNORECASE,
)


def group_turns(rows: list[StoredMessage]) -> list[tuple[int, list[StoredMessage]]]:
    """Group StoredMessage rows cleanly by integer `turn_index` without splitting pairs."""
    grouped: OrderedDict[int, list[StoredMessage]] = OrderedDict()
    for row in rows:
        grouped.setdefault(row.turn_index, []).append(row)
    return list(grouped.items())


def extract_chunk_metadata(turns: list[StoredMessage]) -> dict[str, Any]:
    """Deterministically extract topic, files, commands, errors, and pins (<2 ms, 0 LLM tokens)."""
    topic = ""
    files: list[str] = []
    seen_files: set[str] = set()
    commands: list[str] = []
    seen_cmds: set[str] = set()
    errors: list[str] = []
    seen_errs: set[str] = set()
    pins: list[str] = []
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
                if s and _CONSTRAINT_RE.search(s) and len(pins) < 4 and s[:110] not in pins:
                    pins.append(s[:110])

        for tc in msg.tool_calls:
            p = tc.arguments.get("path")
            if p and str(p) not in seen_files and len(files) < 10:
                seen_files.add(str(p))
                files.append(str(p))
            cmd = tc.arguments.get("command")
            if cmd and str(cmd) not in seen_cmds and len(commands) < 6:
                seen_cmds.add(str(cmd))
                commands.append(str(cmd).replace("\n", " ")[:64])

        if msg.role == "tool" and cleaned.startswith("ERROR:"):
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
            of_app = msg.name in (JOB_TASK, JOB_CHECK, TEST_CHECK, CRAFT_REVIEW, ACT_NOW) or (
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
    topics = [t for ch in chunks for t in (ch.metadata or {}).get("topics") or [ch.summary]]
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
        active_turn_index: int | None = None,
        long_from: int | None = None,
    ) -> int:
        layout = WorkspaceLayout(Path(session.workspace_root), self.config.global_config_dir)
        basis = PromptAssembler.basis(self.config, layout, session)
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
        """Archive oldest active turn groups down toward `rollover_floor_tokens` (~2.8k)."""
        long_from, floor = chat_limits(self.config, context_length)
        active_turns = await self.store.get_active_turns(session.id)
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
            return RolloverOutcome(
                triggered=False,
                kind="none",
                reason="No active messages to compress.",
                before_tokens=before_tokens,
                after_tokens=before_tokens,
                manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
            )

        if not force and before_tokens <= long_from:
            return RolloverOutcome(
                triggered=False,
                kind="none",
                reason="Hot prompt is within soft token cap.",
                before_tokens=before_tokens,
                after_tokens=before_tokens,
                manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
            )

        if not force and session.rollover_mode == RolloverMode.OFF:
            return RolloverOutcome(
                triggered=False,
                kind="none",
                reason="Auto-rollover is OFF.",
                before_tokens=before_tokens,
                after_tokens=before_tokens,
                manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
            )

        if not force and session.rollover_mode == RolloverMode.ASK:
            return RolloverOutcome(
                triggered=False,
                kind="suggested",
                reason=(
                    f"Hot prompt (~{before_tokens:,} tokens) exceeded soft cap "
                    f"({long_from:,}); awaiting user confirmation to compress."
                ),
                before_tokens=before_tokens,
                after_tokens=before_tokens,
                manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
            )

        groups = group_turns(active_turns)
        keep_n = (
            keep_recent_turns
            if keep_recent_turns is not None
            else self.config.rollover_keep_recent_turns
        )
        # Partition into archivable prefix vs protected recent tail
        if protect_turn_index is not None:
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
                cand_groups = groups[:-eff_keep] if eff_keep > 0 else groups[:-1]
                protected_groups = groups[-eff_keep:] if eff_keep > 0 else groups[-1:]

        if not cand_groups:
            return RolloverOutcome(
                triggered=False,
                kind="none",
                reason="Too few completed older turns to archive safely.",
                before_tokens=before_tokens,
                after_tokens=before_tokens,
                manifest=build_archive_manifest(chunks, chat_only=session.chat_only),
            )

        # Estimate base token overhead with current manifest + kept groups
        keep_msgs = [r for _, ms in protected_groups for r in ms]
        to_archive_groups: list[tuple[int, list[StoredMessage]]] = []

        # Greedily move oldest candidate groups to archive until remaining <= floor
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
        seq = await self.store.next_archive_sequence(session.id, kind="rollover")
        t_start = turns_flat[0].turn_index
        t_end = turns_flat[-1].turn_index
        chunk_name = f"chunk_{seq:03d}_t{t_start:03d}-t{t_end:03d}.md"

        record, fts_rows = self._write_and_index(
            layout=layout,
            session=session,
            turns_to_archive=turns_flat,
            kind="rollover",
            chunk_name=chunk_name,
        )
        saved = await self.store.save_archive_chunk(record)
        await self.store.index_archive_lines(
            session.id, saved.chunk_name, saved.file_path, fts_rows
        )
        await self.store.mark_messages_archived(session.id, [r.id for r in turns_flat])
        update_kwargs: dict[str, Any] = {
            "last_prefix_hash": "",
            "last_prefix_len": 0,
        }
        if not preserve_handoff_note:
            update_kwargs["active_handoff_note"] = ""
        await self.store.update_session_settings(session.id, **update_kwargs)

        # The engine reads everything again anyway, so newer project notes can take effect
        SessionStart.forget(layout, session.id)
        paths = layout.session_paths(session.id)
        TranscriptLogger.append_marker(
            paths.transcript_path,
            "rollover",
            {
                "chunk_name": saved.chunk_name,
                "turn_start": t_start,
                "turn_end": t_end,
                "archived_messages": len(turns_flat),
            },
        )

        new_active = await self.store.get_active_turns(session.id)
        new_chunks = await self.store.list_archive_chunks(session.id)
        after_tokens = self._estimate_active_tokens(
            session,
            new_active,
            new_chunks,
            handoff_block=session.active_handoff_note if preserve_handoff_note else "",
            active_turn_index=protect_turn_index,
        )
        manifest = build_archive_manifest(new_chunks, chat_only=session.chat_only)
        return RolloverOutcome(
            triggered=True,
            kind="rollover",
            reason=f"Archived turns {t_start}-{t_end} to `{saved.chunk_name}`.",
            archived_messages=len(turns_flat),
            turn_start=t_start,
            turn_end=t_end,
            before_tokens=before_tokens,
            after_tokens=after_tokens,
            chunk=saved,
            manifest=manifest,
        )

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
