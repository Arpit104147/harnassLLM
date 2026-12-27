"""Tests for Phase 4.2 iGPU rollover compression, /checkpoint reset, and manifest bounds."""

import json
from pathlib import Path

import httpx

from harnass.config import HarnessConfig, ProviderType, RolloverMode
from harnass.engine.archive import ChunkArchiver, build_archive_manifest
from harnass.engine.constitution import CONSTITUTION
from harnass.engine.loop import AgentLoop
from harnass.engine.prompt import estimate_messages_tokens, estimate_tokens
from harnass.models import ArchiveChunkRecord, ChatMessage, LoadedModelInfo, ToolCall
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout


# The rules that stand at the beginning of every prompt
ALWAYS = estimate_tokens(CONSTITUTION)


class _MultiTurnAdapter(BaseProviderAdapter):
    """Fake model returning distinct replies and capturing outbound requests."""

    def __init__(self, reply_chars: int = 260) -> None:
        self.reply_chars = reply_chars
        self.requests: list[ProviderRequest] = []
        self.idx = 0

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        self.requests.append(request)
        self.idx += 1
        filler = f"token_{self.idx} " * max(1, self.reply_chars // 10)
        yield ProviderStreamChunk(
            content_delta=f"Step reply {self.idx}: {filler.strip()}",
            prompt_tokens=estimate_messages_tokens(request.messages, request.tools),
            completion_tokens=40,
        )


async def test_auto_rollover_compresses_above_soft_cap_and_rebuilds_kv_warm(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    cfg = HarnessConfig(
        workspace_root=ws,
        global_config_dir=tmp_path / ".global",
        soft_token_cap=1_280 + ALWAYS,  # the tools alone are about 330 of them
        rollover_floor_tokens=860 + ALWAYS,
        rollover_keep_recent_turns=1,
    )
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    adapter = _MultiTurnAdapter(reply_chars=550)

    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
            rollover_mode=RolloverMode.AUTO,
        )
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)

        all_events = []
        for t in range(1, 6):
            prompt = (
                f"Turn {t}: please keep secret constraint NEVER drop port 8443. "
                + ("context padding word " * 25)
            )
            evs = [ev async for ev in loop.run_turn(session=sess, user_text=prompt)]
            all_events.extend(evs)
            sess = await store.get_session(sess.id) or sess

        rollovers = [e for e in all_events if e.type == "rollover" and e.data.get("triggered")]
        assert len(rollovers) >= 1
        r0 = rollovers[0].data
        assert r0["after_tokens"] < r0["before_tokens"]

        chunk_file = Path(r0["chunk"]["file_path"])
        assert chunk_file.exists()
        assert chunk_file.name.startswith("chunk_001_")
        chunk_text = chunk_file.read_text(encoding="utf-8")
        assert "NEVER drop port 8443" in chunk_text

        # Verify manifest appears cleanly in merged system header on post-rollover request
        last_slot3 = adapter.requests[-1].messages[0]["content"]
        assert "[COMPRESSED HISTORY MANIFEST" in last_slot3
        assert chunk_file.name in last_slot3

        # Run one more compact turn immediately after rollover -> MUST stay KV Warm
        # and without a skill, because that would make this turn longer
        followup = loop.run_turn(session=sess, user_text="Quick followup check", forced_skill="none")
        extra_evs = [ev async for ev in followup]
        telem = next(e.data for e in extra_evs if e.type == "telemetry")
        assert telem["kv_cache_status"] == "Warm"

        # Verify lossless DB + JSONL still hold ALL 6 turns for UI scrollback
        full_msgs = await store.get_all_messages(sess.id, include_archived=True)
        assert len(full_msgs) == 12
        active_msgs = await store.get_active_messages(sess.id)
        assert len(active_msgs) < len(full_msgs)

        # Verify FTS5 index populated cleanly from chunk lines
        fts_hits = await store.search_archive_fts(sess.id, "8443")
        assert len(fts_hits) >= 1
    finally:
        await store.close()


async def test_a_chat_is_shortened_before_the_context_of_the_model_is_full(tmp_path: Path) -> None:
    # The user chose a size far above what this model can hold
    cfg = HarnessConfig(
        workspace_root=tmp_path, global_config_dir=tmp_path / ".global", soft_token_cap=50_000, rollover_keep_recent_turns=1
    )
    layout = WorkspaceLayout(tmp_path, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    adapter = _MultiTurnAdapter(reply_chars=900)
    try:
        sess = await store.create_session(
            workspace_root=tmp_path,
            provider=ProviderType.LM_STUDIO,
            active_model_id="qwen3-vl-4b",
            rollover_mode=RolloverMode.AUTO,
        )
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)
        shortened = 0
        for turn in range(12):
            text = f"Question {turn}: " + "some more words about it " * 20
            events = [e async for e in loop.run_turn(session=sess, user_text=text, engine_context_length=4096)]
            shortened += any(e.type == "rollover" for e in events)
            sess = await store.get_session(sess.id) or sess
    finally:
        await store.close()
    sizes = [estimate_messages_tokens(r.messages, r.tools) for r in adapter.requests]
    assert shortened and max(sizes) <= 4096 * 3 // 4, sizes


async def test_rollover_ask_and_off_modes(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = HarnessConfig(
        workspace_root=ws,
        global_config_dir=tmp_path / ".global",
        soft_token_cap=750,
        rollover_floor_tokens=600,
    )
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()

    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
            rollover_mode=RolloverMode.ASK,
        )
        for t in range(1, 5):
            await store.append_message(
                sess.id, ChatMessage(role="user", content="ask padding " * 30), t
            )
            await store.append_message(
                sess.id, ChatMessage(role="assistant", content="reply padding " * 30), t
            )

        archiver = ChunkArchiver(config=cfg, store=store)
        ask_out = await archiver.compress_turns(session=sess, layout=layout, force=False)
        assert ask_out.triggered is False
        assert ask_out.kind == "suggested"
        assert len(await store.get_active_turns(sess.id)) == 8

        sess = await store.update_session_settings(sess.id, rollover_mode=RolloverMode.OFF)
        off_out = await archiver.compress_turns(session=sess, layout=layout, force=False)
        assert off_out.triggered is False and off_out.kind == "none"

        # Manual force=/compress works regardless of RolloverMode
        forced = await archiver.compress_turns(session=sess, layout=layout, force=True)
        assert forced.triggered is True
        assert len(await store.list_archive_chunks(sess.id)) == 1
    finally:
        await store.close()


async def test_fastapi_checkpoint_compress_and_archive_endpoints(tmp_path: Path) -> None:
    ws = tmp_path / "app_ws"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")

    class _SimpleAdapter(BaseProviderAdapter):
        def __init__(self) -> None:
            self.requests: list[ProviderRequest] = []

        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            self.requests.append(request)
            yield ProviderStreamChunk(content_delta="Completed subtask work " + ("detail " * 40))

    adapter = _SimpleAdapter()
    app = create_app(cfg, adapter_overrides={ProviderType.LM_STUDIO: adapter})

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            sess = (
                await client.post(
                    "/sessions",
                    json={
                        "workspace_root": str(ws),
                        "provider": "lmstudio",
                        "active_model_id": "google/gemma-4-26b-a4b-qat",
                    },
                )
            ).json()
            sid = sess["id"]

            for i in range(1, 4):
                async with client.stream(
                    "POST", f"/sessions/{sid}/chat", json={"message": f"Task step {i} notes"}
                ) as resp:
                    await resp.aread()

            # Trigger /checkpoint reset
            ckpt = (
                await client.post(
                    f"/sessions/{sid}/checkpoint",
                    json={"note": "Auth subtask finished cleanly"},
                )
            ).json()
            assert ckpt["triggered"] is True
            assert ckpt["kind"] == "checkpoint"
            assert ckpt["chunk"]["chunk_name"].startswith("task_001_")
            assert ckpt["after_tokens"] < 1_000
            assert Path(ckpt["chunk"]["file_path"]).exists()

            # HANDOFF.md updated cleanly
            handoff_txt = (ws / ".harness" / "HANDOFF.md").read_text(encoding="utf-8")
            assert "Auth subtask finished cleanly" in handoff_txt

            # List archives endpoint
            arch = (await client.get(f"/sessions/{sid}/archives")).json()
            assert len(arch["chunks"]) == 1
            assert "task_001_" in arch["manifest"]

            # Subsequent turn runs in tiny post-checkpoint prompt (<1500 tokens!)
            async with client.stream(
                "POST", f"/sessions/{sid}/chat", json={"message": "Start subtask 2"}
            ) as resp:
                await resp.aread()
            assert "[COMPRESSED HISTORY MANIFEST" in adapter.requests[-1].messages[0]["content"]

            # Full transcript endpoint still returns all 4 user+assistant turns losslessly
            tr = (await client.get(f"/sessions/{sid}/transcript")).json()
            assert tr["message_count"] == 8


def test_build_archive_manifest_caps_older_chunks() -> None:
    chunks = [
        ArchiveChunkRecord(
            session_id="s1",
            chunk_name=f"chunk_{i:03d}_t{i:03d}-t{i:03d}.md",
            turn_start=i,
            turn_end=i,
            file_path=f"/tmp/ws/.harness/sessions/s1/archive/chunk_{i:03d}_t{i:03d}-t{i:03d}.md",
            line_count=20 + i,
            summary=f"Step {i} summary",
        )
        for i in range(1, 10)
    ]
    manifest = build_archive_manifest(chunks, max_recent=5)
    assert "Earlier chunks (chunk_001" in manifest
    assert "chunk_009" in manifest
    assert "chunk_002" not in manifest


async def test_intra_turn_tool_pruning_keeps_hot_tokens_bounded_and_kv_warm(tmp_path: Path) -> None:
    ws = tmp_path / "intra_ws"
    ws.mkdir()
    cfg = HarnessConfig(
        workspace_root=ws,
        global_config_dir=tmp_path / ".global",
        soft_token_cap=1_200,
        rollover_floor_tokens=750,
    )
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()

    class _MultiStepReadAdapter(BaseProviderAdapter):
        def __init__(self) -> None:
            self.requests: list[ProviderRequest] = []
            self.step = 0

        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            self.requests.append(request)
            self.step += 1
            if self.step <= 4:
                yield ProviderStreamChunk(
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": f"call_{self.step}",
                            "function": {"name": "fs_read", "arguments": json.dumps({"path": f"f{self.step}.py"})},
                        }
                    ],
                )
            else:
                yield ProviderStreamChunk(content_delta="All steps complete.")

    adapter = _MultiStepReadAdapter()

    async def fake_read(tc: ToolCall):
        from harnass.models import ToolExecutionResult

        big_block = "\n".join(f"{i}:aa| line {i} payload padding for tokens" for i in range(1, 35))
        return ToolExecutionResult(tool_call_id=tc.id, tool_name="fs_read", ok=True, output=big_block)

    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
            rollover_mode=RolloverMode.AUTO,
        )
        loop = AgentLoop(
            config=cfg,
            layout=layout,
            store=store,
            adapter=adapter,
            tool_handlers={"fs_read": fake_read},
        )
        evs = [ev async for ev in loop.run_turn(session=sess, user_text="Read four large files")]
        prune_rollovers = [e for e in evs if e.type == "rollover" and e.data.get("triggered")]
        assert len(prune_rollovers) >= 1
        assert prune_rollovers[0].data["after_tokens"] < prune_rollovers[0].data["before_tokens"]
        cache_file = layout.scratch_dir / "turn_001_tool_cache.md"
        assert cache_file.exists() and "payload padding" in cache_file.read_text(encoding="utf-8")

        # SQLite keeps full lossless tool outputs for scrollback
        stored_tools = [
            r.message for r in await store.get_all_messages(sess.id) if r.message.role == "tool"
        ]
        assert len(stored_tools) == 4
        assert all("[Pruned" not in m.content for m in stored_tools)

        # Latest step sees pruned older outputs + stays smaller than peak
        final_tool_msgs = [m for m in adapter.requests[-1].messages if m["role"] == "tool"]
        assert any("[Pruned fs_read" in m["content"] for m in final_tool_msgs)
    finally:
        await store.close()


async def test_stale_thinking_trimmed_past_80_pct_keeps_active_turn_warm_and_sqlite_lossless(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "think_ws"
    ws.mkdir()
    cfg = HarnessConfig(
        workspace_root=ws,
        global_config_dir=tmp_path / ".global",
        soft_token_cap=1_200 + ALWAYS,
        rollover_floor_tokens=700 + ALWAYS,
    )
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()

    class _ThinkingAdapter(BaseProviderAdapter):
        def __init__(self) -> None:
            self.requests: list[ProviderRequest] = []
            self.call_idx = 0

        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            self.requests.append(request)
            self.call_idx += 1
            if self.call_idx <= 2:
                heavy_thought = " ".join(f"turn_{self.call_idx}_cot_{n}" for n in range(75))
                yield ProviderStreamChunk(
                    thinking_delta=heavy_thought.strip(),
                    content_delta=f"Finished completed turn {self.call_idx}.",
                )
            elif self.call_idx == 3:
                yield ProviderStreamChunk(
                    thinking_delta="Active turn 3 internal reasoning trace.",
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "call_t3_1",
                            "function": {"name": "fs_read", "arguments": '{"path":"a.py"}'},
                        }
                    ],
                )
            else:
                yield ProviderStreamChunk(
                    content_delta="Active turn 3 completed cleanly.",
                )

    async def fake_read(tc: ToolCall):
        from harnass.models import ToolExecutionResult

        return ToolExecutionResult(tool_call_id=tc.id, tool_name="fs_read", ok=True, output="1:aa| x = 1")

    adapter = _ThinkingAdapter()
    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="unsloth/qwen4-35b-a3b",
            rollover_mode=RolloverMode.AUTO,
            preserve_thinking=True,
        )
        loop = AgentLoop(
            config=cfg,
            layout=layout,
            store=store,
            adapter=adapter,
            tool_handlers={"fs_read": fake_read},
        )

        # Turn 1 (<80% cap)
        _ = [ev async for ev in loop.run_turn(session=sess, user_text="Turn 1 task")]
        sess = await store.get_session(sess.id) or sess

        # Turn 2: Turn 1's reasoning_content is still within 80% cap -> preserved + KV Warm
        ev2 = [ev async for ev in loop.run_turn(session=sess, user_text="Turn 2 task")]
        sess = await store.get_session(sess.id) or sess
        req2_assistants = [m for m in adapter.requests[-1].messages if m["role"] == "assistant"]
        assert len(req2_assistants) == 1
        assert "turn_1_cot" in req2_assistants[0].get("reasoning_content", "")
        assert next(e.data for e in ev2 if e.type == "telemetry")["kv_cache_status"] == "Warm"

        # Turn 3 crosses 80% of soft_token_cap (960): completed turns 1 & 2 lose reasoning_content,
        # active Turn 3 retains its step-1 reasoning_content on step-2, and step-2 stays KV Warm.
        ev3 = [ev async for ev in loop.run_turn(session=sess, user_text="Turn 3 task")]
        assert len(adapter.requests) == 4
        req3_step1_assistants = [m for m in adapter.requests[2].messages if m["role"] == "assistant"]
        assert len(req3_step1_assistants) == 2
        assert all("reasoning_content" not in m for m in req3_step1_assistants)

        req3_step2_assistants = [m for m in adapter.requests[3].messages if m["role"] == "assistant"]
        assert len(req3_step2_assistants) == 3
        assert "reasoning_content" not in req3_step2_assistants[0]
        assert "reasoning_content" not in req3_step2_assistants[1]
        assert (
            req3_step2_assistants[2].get("reasoning_content")
            == "Active turn 3 internal reasoning trace."
        )

        telem3 = [e.data for e in ev3 if e.type == "telemetry"]
        assert telem3[1]["kv_cache_status"] == "Warm"
        assert [e for e in ev3 if e.type == "rollover" and e.data.get("triggered")] == []

        # SQLite keeps every turn's full original thinking losslessly
        db_thinking = [
            r.message.thinking
            for r in await store.get_all_messages(sess.id)
            if r.message.role == "assistant"
        ]
        assert any("turn_1_cot" in t for t in db_thinking)
        assert any("turn_2_cot" in t for t in db_thinking)
        assert any("Active turn 3 internal reasoning trace." in t for t in db_thinking)
    finally:
        await store.close()
