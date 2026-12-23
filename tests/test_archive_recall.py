"""Tests for Phase 4.3 FTS5 search-then-slice archive recall & 80-line recall guard."""

import json
from pathlib import Path

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.archive import ChunkArchiver
from harnass.engine.loop import AgentLoop
from harnass.models import ChatMessage, LoadedModelInfo, ToolCall
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import attach_phase2_tools, build_phase2_bundle


async def test_fts5_archive_search_and_80_line_recall_cap(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    cfg = HarnessConfig(
        workspace_root=ws,
        global_config_dir=tmp_path / ".global",
        fs_read_line_cap=180,
        recall_line_cap=80,
    )
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    bundle = build_phase2_bundle(cfg, layout, store=store, auto_allow_workspace_edits=True)
    await bundle.initialize()

    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
        )
        # Create ~160 lines of multi-turn content, hiding exact constraint in turn 2
        await store.append_message(sess.id, ChatMessage(role="user", content="Turn 1 kickoff"), 1)
        await store.append_message(sess.id, ChatMessage(role="assistant", content="\n".join(f"noise_a_{i}" for i in range(60))), 1)
        await store.append_message(
            sess.id,
            ChatMessage(role="user", content="Important constraint: REDIS_SENTINEL_PORT is 26379."),
            2,
        )
        await store.append_message(
            sess.id,
            ChatMessage(role="assistant", content="Understood, configured 26379 cleanly."),
            2,
        )
        await store.append_message(sess.id, ChatMessage(role="user", content="Turn 3 work"), 3)
        await store.append_message(sess.id, ChatMessage(role="assistant", content="\n".join(f"noise_b_{i}" for i in range(65))), 3)

        ckpt = await ChunkArchiver(config=cfg, store=store).checkpoint(
            session=sess, layout=layout, note="Redis setup"
        )
        assert ckpt.triggered is True
        assert ckpt.chunk is not None and ckpt.chunk.line_count > 130

        fs_tools = bundle.for_workspace(ws).fs_tools
        paths = layout.session_paths(sess.id)

        # 1. fs_search routes archive grep via SQLite FTS5 ranking
        search_res = await fs_tools.fs_search(
            sess,
            ToolCall(
                id="sr1",
                name="fs_search",
                arguments={
                    "mode": "grep",
                    "pattern": "REDIS_SENTINEL_PORT 26379",
                    "path": f".harness/sessions/{sess.id}/archive",
                },
            ),
        )
        assert search_res.ok is True
        assert "FTS5 archive hits" in search_res.output
        assert "26379" in search_res.output
        # Extract hit line number from `<chunk>:<line_no>: ...`
        first_line = search_res.output.splitlines()[0]
        hit_line = int(first_line.split(":")[1])

        # 2. fs_read enforces 80-line recall cap inside archive even when end_line=999
        read_res = await fs_tools.fs_read(
            sess,
            ToolCall(
                id="rd1",
                name="fs_read",
                arguments={
                    "path": ckpt.chunk.file_path,
                    "start_line": max(1, hit_line - 5),
                    "end_line": 999,
                },
            ),
        )
        assert read_res.ok is True
        assert "archive recall cap=80L" in read_res.output
        # Should contain at most 80 compact line-numbered lines (without :hash overhead)
        hash_lines = [ln for ln in read_res.output.splitlines() if "| " in ln]
        assert len(hash_lines) <= 80
        assert not any(ln.split("| ", 1)[0].count(":") == 1 for ln in hash_lines)
        assert "26379" in read_res.output
        assert paths.archive_dir.exists()

        # 3. Lines with only some of the words are named as such
        miss_res = await fs_tools.fs_search(
            sess,
            ToolCall(
                id="sr_miss",
                name="fs_search",
                arguments={
                    "mode": "grep",
                    "pattern": "REDIS_SENTINEL_PORT definitely_missing_token",
                    "path": f".harness/sessions/{sess.id}/archive",
                },
            ),
        )
        assert miss_res.ok is True
        assert miss_res.output.startswith("(No line has all of this. The closest ones:)")
        assert "26379" in miss_res.output

        regex_res = await fs_tools.fs_search(
            sess,
            ToolCall(
                id="sr_rx",
                name="fs_search",
                arguments={
                    "mode": "grep",
                    "pattern": r"REDIS_SENTINEL_PORT\s+is\s+\d+",
                    "path": f".harness/sessions/{sess.id}/archive",
                },
            ),
        )
        assert regex_res.ok is True
        assert "26379" in regex_res.output
    finally:
        await bundle.close()
        await store.close()


async def test_agent_loop_end_to_end_recall_after_rollover(tmp_path: Path) -> None:
    ws = tmp_path / "loop_ws"
    ws.mkdir()
    cfg = HarnessConfig(
        workspace_root=ws,
        global_config_dir=tmp_path / ".global",
        soft_token_cap=1_200,
        rollover_floor_tokens=750,
        rollover_keep_recent_turns=1,
        recall_line_cap=50,
    )
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    bundle = build_phase2_bundle(cfg, layout, store=store, auto_allow_workspace_edits=True)
    await bundle.initialize()

    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
        )
        # Seed 3 archived/rollover candidate turns directly
        await store.append_message(sess.id, ChatMessage(role="user", content="Turn 1: secret db port is 55432."), 1)
        await store.append_message(sess.id, ChatMessage(role="assistant", content="Noted db port 55432. " + ("ok " * 90)), 1)
        await store.append_message(sess.id, ChatMessage(role="user", content="Turn 2: build api " + ("pad " * 90)), 2)
        await store.append_message(sess.id, ChatMessage(role="assistant", content="Built api " + ("pad " * 90)), 2)

        roll = await ChunkArchiver(config=cfg, store=store).compress_turns(
            session=sess, layout=layout, force=True, keep_recent_turns=1
        )
        assert roll.triggered is True
        chunk_file = roll.chunk.file_path  # type: ignore[union-attr]

        class _RecallModelAdapter(BaseProviderAdapter):
            def __init__(self) -> None:
                self.step = 0

            async def list_models(self) -> list[LoadedModelInfo]:
                return []

            async def health_check(self) -> bool:
                return True

            async def stream_chat(self, request: ProviderRequest, cancel_event=None):
                self.step += 1
                if self.step == 1:
                    yield ProviderStreamChunk(
                        content_delta="",
                        tool_call_deltas=[
                            {
                                "index": 0,
                                "id": "rec_s",
                                "function": {
                                    "name": "fs_search",
                                    "arguments": json.dumps(
                                        {
                                            "mode": "grep",
                                            "pattern": "55432",
                                            "path": f".harness/sessions/{sess.id}/archive",
                                        }
                                    ),
                                },
                            }
                        ],
                    )
                elif self.step == 2:
                    yield ProviderStreamChunk(
                        content_delta="",
                        tool_call_deltas=[
                            {
                                "index": 0,
                                "id": "rec_r",
                                "function": {
                                    "name": "fs_read",
                                    "arguments": json.dumps(
                                        {"path": chunk_file, "start_line": 1, "end_line": 60}
                                    ),
                                },
                            }
                        ],
                    )
                else:
                    yield ProviderStreamChunk(
                        content_delta="The secret DB port from turn 1 is 55432."
                    )

        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=_RecallModelAdapter())
        attach_phase2_tools(loop, sess, bundle, store)

        events = [
            ev
            async for ev in loop.run_turn(
                session=sess, user_text="What secret db port was set in turn 1?"
            )
        ]
        done_ev = next(e for e in events if e.type == "done")
        assert "55432" in done_ev.data["content"]
    finally:
        await bundle.close()
        await store.close()
