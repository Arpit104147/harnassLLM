"""Tests for v0.6.2 upgraded `/archive` (all 5 gaps), `/fast-compress` (0-LLM), and `/compress` (2-stage hybrid)."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace

import httpx

from harnass.config import HarnessConfig, ProviderType, ReasoningMode
from harnass.engine.archive import ChunkArchiver
from harnass.engine.compress import build_pre_shrink_digest
from harnass.engine.loop import AgentLoop
from harnass.engine.constitution import CONSTITUTION
from harnass.engine.prompt import CHAT_SYSTEM_PROMPT, SYSTEM_PROMPT, PromptAssembler, estimate_messages_tokens
from harnass.engine.recall import find_earlier
from harnass.models import ChatMessage, LoadedModelInfo, ToolCall
from harnass.providers.base import BaseProviderAdapter, ProviderError, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout


class _RecordingSummaryAdapter(BaseProviderAdapter):
    """Fake model recording summary requests and optionally failing or emitting <think> blocks."""

    def __init__(self, *, healthy: bool = True, fail: bool = False, reply: str = "") -> None:
        self.healthy = healthy
        self.fail = fail
        self.reply = reply or (
            "<think>internal scratchpad</think>\n"
            "Goal:\n- Ship v0.6.2 authentication & Redis migration.\n\n"
            "Decisions & Constraints:\n- Use SQLite FTS5 instead of external vector DB; keep port 8443.\n\n"
            "Key Facts / Code State:\n- Edited `src/auth.py` and verified pytest green.\n\n"
            "Open / Next:\n- Ready for final integration review."
        )
        self.requests: list[ProviderRequest] = []

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return self.healthy

    async def stream_chat(
        self, request: ProviderRequest, cancel_event=None
    ) -> AsyncIterator[ProviderStreamChunk]:
        self.requests.append(request)
        if self.fail:
            raise ProviderError("Upstream inference server busy")
        yield ProviderStreamChunk(
            content_delta=self.reply,
            prompt_tokens=estimate_messages_tokens(request.messages, request.tools),
            completion_tokens=60,
        )


async def _make_env(tmp_path: Path, **cfg_kwargs) -> tuple[HarnessConfig, WorkspaceLayout, SessionStore]:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global", **cfg_kwargs)
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    return cfg, layout, store


async def test_gap1_oversized_single_turn_paste_offloads_losslessly(tmp_path: Path) -> None:
    cfg, layout, store = await _make_env(tmp_path, soft_token_cap=5_000)
    try:
        sess = await store.create_session(
            workspace_root=cfg.workspace_root,
            provider=ProviderType.LM_STUDIO,
            active_model_id="demo-model",
            chat_only=True,
        )
        giant_paste = "\n".join(
            [f"Log entry {i}: worker_pool status nominal, latency={i % 17}ms" for i in range(1, 260)]
            + ["CRITICAL_NEEDLE: sentinel failover port is 46379 on node-7"]
            + [f"Log tail {i}: retry backoff completed cleanly" for i in range(261, 420)]
        )
        await store.append_message(sess.id, ChatMessage(role="user", content=giant_paste), 1)
        await store.append_message(sess.id, ChatMessage(role="assistant", content="I see the logs."), 1)

        archiver = ChunkArchiver(config=cfg, store=store)
        # A manual command keeps the initial request verbatim and explains why it cannot fit.
        manual, _ = await archiver.archive_turns(session=sess, layout=layout, force=True)
        assert not manual.triggered and "last 2 messages" in manual.kept_reason
        assert (await store.get_active_messages(sess.id))[0].content == giant_paste

        # Automatic rollover still offloads oversized pastes on a local model.
        outcome, _ = await archiver.archive_turns(session=sess, layout=layout)

        assert outcome.triggered is True
        assert outcome.offloaded_messages == 1
        assert outcome.after_tokens < outcome.before_tokens * 0.45

        # Lossless UI scrollback (`get_all_messages`) keeps 100% verbatim paste
        all_msgs = await store.get_all_messages(sess.id, include_archived=True)
        assert all_msgs[0].message.content == giant_paste

        # Active prompt (`get_active_messages`) gets compact head+tail+pointer
        active_msgs = await store.get_active_messages(sess.id)
        assert "Offloaded long message" in active_msgs[0].content
        assert len(active_msgs[0].content) < len(giant_paste) // 3

        # Offloaded lines are indexed in FTS5 and automatically recalled!
        recalled = await find_earlier(store, sess.id, "What is the sentinel failover port on node-7?")
        assert "46379" in recalled
    finally:
        await store.close()


async def test_gap2_gap3_gap4_gap5_universal_recall_and_archive_all(tmp_path: Path) -> None:
    cfg, layout, store = await _make_env(tmp_path)
    try:
        sess = await store.create_session(
            workspace_root=cfg.workspace_root,
            provider=ProviderType.LM_STUDIO,
            active_model_id="demo-model",
            chat_only=True,
        )
        await store.append_message(
            sess.id,
            ChatMessage(role="user", content="We migrated the billing database to schema_v4_ledger on port 59432."),
            1,
        )
        await store.append_message(
            sess.id,
            ChatMessage(role="assistant", content="Confirmed: we must never drop schema_v4_ledger tables."),
            1,
        )
        await store.append_message(
            sess.id,
            ChatMessage(
                role="tool",
                name="run_command",
                tool_call_id="c1",
                content="Kernel release: 6.14.0-custom-zen4 | free_ram_mb=24512",
            ),
            2,
        )
        await store.append_message(
            sess.id,
            ChatMessage(role="user", content="हमारा मुख्य सर्वर कोड 88771 पर चलता है।"),
            3,
        )
        await store.append_message(
            sess.id,
            ChatMessage(role="assistant", content="ठीक है, कोड 88771 याद रखा जाएगा।"),
            3,
        )

        # Gap 5: `/archive all` archives every turn even in Chat mode
        archiver = ChunkArchiver(config=cfg, store=store)
        out, _ = await archiver.archive_turns(session=sess, layout=layout, force=True, all_turns=True)
        assert out.triggered is True
        assert await store.get_active_turns(sess.id) == []

        # Gap 2: Long (>40 non-stopword) detailed follow-up prompt still recalls!
        long_followup = (
            "I am preparing the deployment checklist for tomorrow morning across staging, canary, "
            "and production clusters with observability dashboards, alerting thresholds, backup "
            "retention policies, rollback scripts, healthchecks, TLS certificates, connection "
            "pooling limits, firewall ingress rules, ReplicaSet scaling budgets, and audit logs — "
            "which port was used when we did the billing database migration for schema_v4_ledger?"
        )
        found_long = await find_earlier(store, sess.id, long_followup, include_tool_results=True)
        assert "59432" in found_long

        # Unrelated >40-word prose still stays silent
        unrelated_long = " ".join(f"Paragraphword{i} fillercontext{i}" for i in range(1, 30))
        assert await find_earlier(store, sess.id, unrelated_long, include_tool_results=True) == ""

        # Gap 3a: Porter-stemmed word form (`migration` matching `migrated`) is NOT dropped
        found_stem = await find_earlier(store, sess.id, "Tell me about the billing migration", include_tool_results=True)
        assert "migrated" in found_stem and "59432" in found_stem

        # Gap 3b: Hindi / Indic vowel signs match cleanly in `turns_fts`
        found_hindi = await find_earlier(store, sess.id, "हमारा मुख्य सर्वर कोड क्या है?", include_tool_results=True)
        assert "88771" in found_hindi

        # Gap 4a: Chat-mode tool results (`run_command` / `web_search`) are recallable in Chat, excluded in Code
        found_tool_chat = await find_earlier(store, sess.id, "What was the kernel release zen4?", include_tool_results=True)
        assert "6.14.0-custom-zen4" in found_tool_chat
        found_tool_code = await find_earlier(store, sess.id, "What was the kernel release zen4?", include_tool_results=False)
        assert found_tool_code == ""

        # Gap 4b: Broad recap prompt returns digest, while specific unfound noun returns empty
        recap = await find_earlier(store, sess.id, "Can you recap what we decided earlier?", include_tool_results=True)
        assert "From earlier in this chat" in recap
        assert "schema_v4_ledger" in recap
        assert await find_earlier(store, sess.id, "What did I say earlier about my submarine?", include_tool_results=True) == ""
    finally:
        await store.close()


async def test_legacy_sqlite_db_migrates_turns_fts_and_new_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_sessions.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            workspace_root TEXT NOT NULL,
            title TEXT NOT NULL,
            provider TEXT NOT NULL,
            active_model_id TEXT NOT NULL,
            web_enabled INTEGER NOT NULL DEFAULT 0,
            chat_only INTEGER NOT NULL DEFAULT 0,
            research INTEGER NOT NULL DEFAULT 0,
            terminal_mode TEXT NOT NULL DEFAULT 'advanced',
            reasoning_mode TEXT NOT NULL DEFAULT 'fast',
            rollover_mode TEXT NOT NULL DEFAULT 'auto',
            active_handoff_note TEXT NOT NULL DEFAULT '',
            last_prompt_tokens INTEGER NOT NULL DEFAULT 0,
            last_prefix_hash TEXT NOT NULL DEFAULT '',
            last_prefix_len INTEGER NOT NULL DEFAULT 0,
            pinned INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            turn_index INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            thinking TEXT NOT NULL DEFAULT '',
            tool_calls_json TEXT NOT NULL DEFAULT '[]',
            tool_call_id TEXT,
            tool_name TEXT,
            model_id TEXT,
            attachments_json TEXT NOT NULL DEFAULT '[]',
            timing_json TEXT,
            diff TEXT NOT NULL DEFAULT '',
            sources_json TEXT NOT NULL DEFAULT '[]',
            is_archived INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE turns_fts USING fts5(
            session_id UNINDEXED,
            chunk_name UNINDEXED,
            file_path UNINDEXED,
            line_no UNINDEXED,
            turn_index UNINDEXED,
            role UNINDEXED,
            content,
            tokenize = 'porter unicode61'
        );
        INSERT INTO turns_fts VALUES ('s_old', 'chunk_001.md', '/tmp/chunk_001.md', 5, 1, 'user', 'Migrated Kraków server port 31337');
        """
    )
    conn.commit()
    conn.close()

    store = SessionStore(db_path)
    await store.initialize()
    try:
        hits = await store.search_archive_fts("s_old", "Krakow migration")
        assert len(hits) == 1
        assert "31337" in hits[0].snippet
    finally:
        await store.close()


async def test_fast_compress_zero_llm_rolling_merge_and_kv_warm(tmp_path: Path) -> None:
    cfg, layout, store = await _make_env(tmp_path, rollover_keep_recent_turns=1)
    adapter = _RecordingSummaryAdapter()
    try:
        sess = await store.create_session(
            workspace_root=cfg.workspace_root,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
        )
        # Seed 3 turns with a constraint, an edited file, a resolved error, and an open error
        await store.append_message(
            sess.id,
            ChatMessage(role="user", content="Build JWT login middleware. Rule: never store tokens in localStorage."),
            1,
        )
        await store.append_message(
            sess.id,
            ChatMessage(
                role="assistant",
                content="Editing auth middleware.",
                tool_calls=[ToolCall(id="tc1", name="edit", arguments={"path": "src/auth.py"})],
            ),
            1,
        )
        await store.append_message(
            sess.id,
            ChatMessage(role="tool", name="edit", tool_call_id="tc1", content="Edited `src/auth.py` (+25 -3)."),
            1,
        )
        await store.append_message(sess.id, ChatMessage(role="user", content="Run the auth unit tests."), 2)
        await store.append_message(
            sess.id,
            ChatMessage(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="tc2", name="run", arguments={"command": "pytest tests/test_auth.py"})],
            ),
            2,
        )
        await store.append_message(
            sess.id,
            ChatMessage(
                role="tool",
                name="run",
                tool_call_id="tc2",
                content="ERROR: AssertionError in test_refresh_cookie_httponly",
            ),
            2,
        )
        await store.append_message(sess.id, ChatMessage(role="user", content="Now keep focus on cookie flags."), 3)
        await store.append_message(sess.id, ChatMessage(role="assistant", content="Checking HttpOnly cookie flags."), 3)

        archiver = ChunkArchiver(config=cfg, store=store)
        out1 = await archiver.fast_compress(session=sess, layout=layout, focus="HttpOnly cookie flags")

        assert out1.triggered is True
        assert out1.kind == "fast_compress"
        assert out1.summary_mode == "fast"
        assert len(adapter.requests) == 0  # Strictly 0 LLM calls!
        assert "Goal:" in out1.summary
        assert "localStorage" in out1.summary
        assert "src/auth.py" in out1.summary
        assert "test_refresh_cookie_httponly" in out1.summary

        # Rolling merge on a 2nd fast-compress preserves earlier constraint while adding new turns
        sess = await store.get_session(sess.id) or sess
        await store.append_message(sess.id, ChatMessage(role="user", content="Also enforce SameSite=Strict."), 4)
        await store.append_message(sess.id, ChatMessage(role="assistant", content="Added SameSite=Strict."), 4)
        out2 = await archiver.fast_compress(session=sess, layout=layout, all_turns=True)
        assert "localStorage" in out2.summary
        assert "SameSite=Strict" in out2.summary

        # Verify KV cache warms up and stays Warm across consecutive turns after compression
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)
        sess = await store.get_session(sess.id) or sess
        _ = [ev async for ev in loop.run_turn(session=sess, user_text="First post-compress turn", forced_skill="none")]
        assert "[COMPRESSED SESSION SUMMARY]" in adapter.requests[-1].messages[0]["content"]

        sess = await store.get_session(sess.id) or sess
        evs2 = [ev async for ev in loop.run_turn(session=sess, user_text="Second post-compress turn", forced_skill="none")]
        telem = next(e.data for e in evs2 if e.type == "telemetry")
        assert telem["kv_cache_status"] == "Warm"
    finally:
        await store.close()


async def test_hybrid_llm_compress_low_budget_and_graceful_fallbacks(tmp_path: Path) -> None:
    cfg, layout, store = await _make_env(tmp_path, rollover_keep_recent_turns=1)
    try:
        sess = await store.create_session(
            workspace_root=cfg.workspace_root,
            provider=ProviderType.LM_STUDIO,
            active_model_id="qwen4-35b-a3b",
        )
        # Seed a noisy 6-turn chat with large code blocks and thinking traces (~4,500+ raw tokens)
        big_code = "```python\ndef process_order(order_id: int) -> dict:\n" + ("    x = order_id + 1\n" * 90) + "    return {'ok': True}\n```"
        for t in range(1, 7):
            await store.append_message(
                sess.id,
                ChatMessage(
                    role="user",
                    content=f"Turn {t}: update payment webhook handler; constraint port=8443. " + ("detail " * 80),
                ),
                t,
            )
            await store.append_message(
                sess.id,
                ChatMessage(
                    role="assistant",
                    thinking="long internal chain of thought " * 120,
                    content=f"Updated turn {t}.\n{big_code}",
                ),
                t,
            )

        raw_turns = await store.get_active_turns(sess.id, use_compact=False)
        digest = build_pre_shrink_digest(raw_turns)
        assert "long internal chain of thought" not in digest
        assert "symbols: process_order" in digest

        adapter = _RecordingSummaryAdapter()
        archiver = ChunkArchiver(config=cfg, store=store)
        out = await archiver.llm_compress(
            session=sess,
            layout=layout,
            adapter=adapter,
            focus="preserve port 8443 and Redis migration",
        )

        assert out.triggered is True
        assert out.kind == "compress"
        assert out.summary_mode == "llm"
        assert out.fallback_note == ""
        assert "<think>" not in out.summary
        assert "8443" in out.summary

        # Verify Stage 2 LLM request was strictly low-budget, no-thinking, tools=[], cache_prompt=False
        assert len(adapter.requests) == 1
        req = adapter.requests[0]
        assert req.reasoning_mode == ReasoningMode.FAST
        assert req.cache_prompt is False
        assert req.max_tokens == 450
        assert req.tools == []
        sent_tokens = estimate_messages_tokens(req.messages, req.tools)
        assert sent_tokens < 2_200  # Dramatic pre-shrink vs >6,000 raw tokens!

        # With nothing new to put away, a summary would only make the chat longer
        sess = await store.get_session(sess.id) or sess
        nothing = await archiver.llm_compress(session=sess, layout=layout, adapter=adapter)
        assert nothing.triggered is False and len(adapter.requests) == 1

        async def go_on(turn: int) -> None:
            await store.append_message(sess.id, ChatMessage(role="user", content=f"Turn {turn}: go on with the refunds"), turn)
            await store.append_message(sess.id, ChatMessage(role="assistant", content=f"Did step {turn}."), turn)

        # Fallback 1: offline / failing provider -> gracefully falls back to 0-LLM fast summary
        await go_on(7)
        sess = await store.get_session(sess.id) or sess
        failing_adapter = _RecordingSummaryAdapter(fail=True)
        out_fb = await archiver.llm_compress(session=sess, layout=layout, adapter=failing_adapter)
        assert out_fb.triggered is True
        assert out_fb.summary_mode == "fast"
        assert "Used fast 0-LLM summary" in out_fb.fallback_note

        # Fallback 2: idle built-in llama.cpp manager (must NOT cold-load an unloaded model!)
        await go_on(8)
        idle_llama = _RecordingSummaryAdapter()
        idle_llama.manager = SimpleNamespace(status=lambda: SimpleNamespace(state="idle", model_id=""))  # type: ignore[attr-defined]
        sess = await store.get_session(sess.id) or sess
        out_idle = await archiver.llm_compress(session=sess, layout=layout, adapter=idle_llama)
        assert out_idle.summary_mode == "fast"
        assert "no local model currently loaded" in out_idle.fallback_note
        assert len(idle_llama.requests) == 0
    finally:
        await store.close()


async def test_http_archive_fast_compress_llm_compress_and_clear_endpoints(tmp_path: Path) -> None:
    ws = tmp_path / "api_ws"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global", rollover_keep_recent_turns=1)
    adapter = _RecordingSummaryAdapter()
    app = create_app(cfg, adapter_overrides={ProviderType.LM_STUDIO: adapter})

    # Base system prompts stay 100% zero-bloat
    base_code = PromptAssembler.assemble(workspace_root=ws, active_messages=[])
    base_chat = PromptAssembler.assemble(workspace_root=ws, active_messages=[], chat_only=True)
    assert "[COMPRESSED SESSION SUMMARY]" not in base_code.messages[0]["content"]
    assert base_chat.messages[0]["content"] == CHAT_SYSTEM_PROMPT
    assert len(SYSTEM_PROMPT.removeprefix(CONSTITUTION).split()) <= 30

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # Update auto_rollover_strategy setting
            patched = (await client.patch("/settings", json={"auto_rollover_strategy": "fast_compress"})).json()
            assert patched["auto_rollover_strategy"] == "fast_compress"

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
                    "POST",
                    f"/sessions/{sid}/chat",
                    json={"message": f"Turn {i}: keep Redis port 6380 active."},
                ) as resp:
                    await resp.aread()
            summary_calls_before = len(adapter.requests)

            # 1. `/archive` endpoint (0 LLM)
            arch_res = (await client.post(f"/sessions/{sid}/archive", json={})).json()
            assert arch_res["triggered"] is True
            assert arch_res["kind"] == "rollover"
            assert len(adapter.requests) == summary_calls_before

            # 2. `/fast-compress` (`mode="fast"`, 0 LLM)
            fast_res = (
                await client.post(
                    f"/sessions/{sid}/compress",
                    json={"mode": "fast", "focus": "Redis port"},
                )
            ).json()
            assert fast_res["triggered"] is True
            assert fast_res["summary_mode"] == "fast"
            assert len(adapter.requests) == summary_calls_before

            # 3. `/compress` (`mode="llm"`, 1 LLM call)
            llm_res = (
                await client.post(
                    f"/sessions/{sid}/compress",
                    json={"mode": "llm", "focus": "auth & Redis", "all_turns": True},
                )
            ).json()
            assert llm_res["triggered"] is True
            assert llm_res["summary_mode"] == "llm"
            assert len(adapter.requests) == summary_calls_before + 1

            # 4. `GET /archives` exposes compressed_summary & mode
            archives_view = (await client.get(f"/sessions/{sid}/archives")).json()
            assert archives_view["compressed_summary_mode"] == "llm"
            assert "8443" in archives_view["compressed_summary"]

            # 5. `DELETE /compressed-summary` clears summary while keeping archived chunks intact
            cleared = (await client.delete(f"/sessions/{sid}/compressed-summary")).json()
            assert cleared["compressed_summary"] == ""
            assert cleared["compressed_summary_mode"] == ""
            assert len(cleared["chunks"]) >= 1
