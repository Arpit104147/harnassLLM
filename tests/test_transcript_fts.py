"""Tests for Phase 4.1 lossless transcript JSONL logging and SQLite FTS5 indexing."""

import asyncio
from pathlib import Path

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.loop import AgentLoop
from harnass.models import ArchiveChunkRecord, ChatMessage, LoadedModelInfo, ToolCall
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.storage import SessionStore, TranscriptLogger, WorkspaceLayout, build_fts_queries


def test_build_fts_queries_sanitizes_punctuation_and_empty_inputs() -> None:
    assert build_fts_queries("") == []
    assert build_fts_queries("!!!") == []
    assert build_fts_queries("hashline") == ['"hashline"']
    queries = build_fts_queries("auth.py -> verify_token() --port=8080")
    assert len(queries) == 2
    assert 'AND' in queries[0] and 'OR' in queries[1]
    assert '"verify_token"' in queries[0]


async def test_transcript_logger_and_agent_loop_lossless_jsonl(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()

    class _FakeAdapter(BaseProviderAdapter):
        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            yield ProviderStreamChunk(
                thinking_delta="Inspecting secret sk-proj-shouldnotleak12345",
                content_delta="Reply with sk-ant-alsosecret999999 done.",
            )

    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
        )
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=_FakeAdapter())
        events = [
            ev async for ev in loop.run_turn(session=sess, user_text="My key is ghp_abc1234567890xyz")
        ]
        assert any(e.type == "done" for e in events)

        paths = layout.session_paths(sess.id)
        raw_jsonl = paths.transcript_path.read_text(encoding="utf-8")
        assert "ghp_abc1234567890xyz" not in raw_jsonl
        assert "sk-proj-shouldnotleak12345" not in raw_jsonl
        assert "sk-ant-alsosecret999999" not in raw_jsonl

        entries = TranscriptLogger.read_entries(paths.transcript_path)
        assert [e["role"] for e in entries] == ["user", "assistant"]

        # Marker logging works too
        TranscriptLogger.append_marker(
            paths.transcript_path, "checkpoint", {"chunk": "task_001.md"}
        )
        assert len(TranscriptLogger.read_entries(paths.transcript_path)) == 3
    finally:
        await store.close()


async def test_session_store_archive_chunks_and_fts5_search(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()

    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
        )
        # Insert 3 turns of messages
        await store.append_message(sess.id, ChatMessage(role="user", content="Setup auth"), 1)
        await store.append_message(sess.id, ChatMessage(role="assistant", content="Configured JWT"), 1)
        await store.append_message(sess.id, ChatMessage(role="user", content="Fix port 8080"), 2)
        await store.append_message(sess.id, ChatMessage(role="assistant", content="Listening 8080"), 2)
        await store.append_message(sess.id, ChatMessage(role="user", content="Add tests"), 3)

        active_rows = await store.get_active_turns(sess.id)
        assert len(active_rows) == 5

        # Archive turn 1 rows
        turn1_ids = [r.id for r in active_rows if r.turn_index == 1]
        await store.mark_messages_archived(sess.id, turn1_ids)

        remaining = await store.get_active_turns(sess.id)
        assert len(remaining) == 3
        all_msgs = await store.get_all_messages(sess.id, include_archived=True)
        assert len(all_msgs) == 5

        paths = layout.session_paths(sess.id)
        chunk_path = paths.archive_dir / "chunk_001_t001-t001.md"
        chunk = ArchiveChunkRecord(
            session_id=sess.id,
            chunk_name="chunk_001_t001-t001.md",
            kind="rollover",
            turn_start=1,
            turn_end=1,
            file_path=str(chunk_path),
            line_count=12,
            summary="Configured JWT authentication",
            metadata={"files": ["src/auth.py"]},
        )
        saved = await store.save_archive_chunk(chunk)
        assert saved.id and saved.id > 0
        assert len(await store.list_archive_chunks(sess.id)) == 1

        # Index lines into SQLite FTS5
        await store.index_archive_lines(
            sess.id,
            chunk.chunk_name,
            chunk.file_path,
            [
                (1, 1, "meta", "# Archive Chunk 1 (Turns 1-1)"),
                (4, 1, "user", "Setup JWT authentication middleware on port 9001"),
                (5, 1, "assistant", "Configured RS256 verifying tokens cleanly"),
                (6, 1, "tool", "pytest ran with exit_code=0"),
            ],
        )

        # Single-line AND match
        hits_and = await store.search_archive_fts(sess.id, "JWT middleware")
        assert len(hits_and) == 1
        assert hits_and[0].line_no == 4
        assert hits_and[0].chunk_name == "chunk_001_t001-t001.md"

        # Multi-line OR fallback + Porter stemming ("verifying" matches "verify")
        hits_cross = await store.search_archive_fts(sess.id, "middleware verify")
        assert len(hits_cross) >= 2

        # Punctuation safety (must not throw FTS5 syntax error)
        hits_punct = await store.search_archive_fts(sess.id, "exit_code=0 -> RS256()")
        assert len(hits_punct) >= 1

        # Path prefix filtering
        hits_pref = await store.search_archive_fts(
            None, "JWT", path_prefix=str(paths.archive_dir)
        )
        assert len(hits_pref) == 1
    finally:
        await store.close()
