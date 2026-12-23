"""Tests for Phase 4.5 cross-model handoff stability, Fast/Think toggle, and 25-turn rollover stress."""

import json
from pathlib import Path

import httpx

from harnass.config import HarnessConfig, ProviderType, ReasoningMode, RolloverMode
from harnass.engine.loop import AgentLoop
from harnass.engine.prompt import estimate_messages_tokens
from harnass.models import LoadedModelInfo, ToolCall, ToolExecutionResult
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import SessionStore, TranscriptLogger, WorkspaceLayout


class _MultiDialectAdapter(BaseProviderAdapter):
    """Captures every outbound request payload across dialect switches."""

    def __init__(self) -> None:
        self.requests: list[ProviderRequest] = []
        self.turn = 0

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        self.requests.append(request)
        self.turn += 1
        yield ProviderStreamChunk(
            content_delta=f"Ack #{self.turn} ({request.model_id}): " + ("context note " * 22),
            prompt_tokens=estimate_messages_tokens(request.messages, request.tools),
            completion_tokens=25,
        )


async def test_cross_model_handoff_stays_kv_warm_and_preserves_errors(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()

    class _HandoffAdapter(BaseProviderAdapter):
        def __init__(self) -> None:
            self.requests: list[ProviderRequest] = []
            self.calls = 0

        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            self.requests.append(request)
            self.calls += 1
            if self.calls == 1:
                yield ProviderStreamChunk(
                    content_delta="",
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "t_fail",
                            "function": {"name": "exec_cmd", "arguments": '{"command":"pytest -q"}'},
                        }
                    ],
                )
            elif self.calls == 2:
                yield ProviderStreamChunk(content_delta="Tests failed with AssertionError 401 != 200.")
            else:
                yield ProviderStreamChunk(content_delta=f"Resumed cleanly on {request.model_id}.")

    adapter = _HandoffAdapter()
    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
            reasoning_mode=ReasoningMode.FAST,
        )

        async def failing_exec(tc: ToolCall) -> ToolExecutionResult:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="AssertionError: assert 401 == 200",
                error="Command exited with code 1",
                is_mutating=True,
            )

        loop = AgentLoop(
            config=cfg,
            layout=layout,
            store=store,
            adapter=adapter,
            tool_handlers={"exec_cmd": failing_exec},
        )

        # Turn 1 on Gemma4: captures failing step into WORKLOG + HANDOFF
        [ev async for ev in loop.run_turn(session=sess, user_text="Run pytest and check auth")]
        sess = await store.get_session(sess.id) or sess

        # Switch to Qwen4 -> MUST trigger Re-prefilled + handoff block + model-handoff skill
        sess = await store.update_session_settings(
            sess.id,
            active_model_id="qwen/qwen4-35b-a3b",
            reasoning_mode=ReasoningMode.THINK,
        )
        ev_switch = [ev async for ev in loop.run_turn(session=sess, user_text="Fix the failing assertion")]
        sess = await store.get_session(sess.id) or sess
        tele_switch = next(e.data for e in ev_switch if e.type == "telemetry")
        assert tele_switch["kv_cache_status"] == "Re-prefilled"
        assert "MODEL HANDOFF FROM `google/gemma-4-26b-a4b-qat`" in adapter.requests[-1].messages[0]["content"]
        assert "AssertionError" in adapter.requests[-1].messages[0]["content"]
        assert adapter.requests[-1].extra_body == {
            "reasoning_effort": "high",
            "chat_template_kwargs": {"enable_thinking": True, "reasoning_effort": "high"},
        }
        assert any(
            e.type == "skill_routed" and e.data["name"] == "model-handoff"
            for e in ev_switch
        )

        # Turn 3 staying on Qwen4 -> Slot 3 handoff stays stable so KV cache MUST be Warm!
        ev_cont = [ev async for ev in loop.run_turn(session=sess, user_text="Now add regression test")]
        sess = await store.get_session(sess.id) or sess
        tele_cont = next(e.data for e in ev_cont if e.type == "telemetry")
        assert tele_cont["kv_cache_status"] == "Warm"

        # Switch to K2 Horizon with FAST -> Think toggle works per dialect
        sess = await store.update_session_settings(
            sess.id,
            active_model_id="IFM/k2-horizon-mova-36b-a4b",
            reasoning_mode=ReasoningMode.FAST,
        )
        ev_k2 = [ev async for ev in loop.run_turn(session=sess, user_text="Verify final diff")]
        assert next(e.data for e in ev_k2 if e.type == "telemetry")["kv_cache_status"] == "Re-prefilled"
        assert adapter.requests[-1].extra_body["reasoning_effort"] == "low"
    finally:
        await store.close()


async def test_25_turn_igpu_stress_rollovers_and_warm_kv_plateaus(tmp_path: Path) -> None:
    ws = tmp_path / "stress_ws"
    ws.mkdir()
    cfg = HarnessConfig(
        workspace_root=ws,
        global_config_dir=tmp_path / ".global",
        soft_token_cap=2_200,
        rollover_floor_tokens=950,
        rollover_keep_recent_turns=2,
    )
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    adapter = _MultiDialectAdapter()

    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.UNSLOTH_STUDIO,
            active_model_id="ornith-ai/ornith-1.5-35b-a3b",
            rollover_mode=RolloverMode.AUTO,
        )
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)

        rollover_count = 0
        warm_count = 0
        max_hot_seen = 0

        for turn in range(1, 26):
            prompt = f"Turn {turn} worklog check: ensure latency flat across chunk #{turn}. " + ("work " * 25)
            evs = [ev async for ev in loop.run_turn(session=sess, user_text=prompt)]
            sess = await store.get_session(sess.id) or sess

            ro = [e for e in evs if e.type == "rollover" and e.data.get("triggered")]
            rollover_count += len(ro)
            telem = next(e.data for e in evs if e.type == "telemetry")
            max_hot_seen = max(max_hot_seen, int(telem["hot_tokens_estimate"]))
            if telem["kv_cache_status"] == "Warm":
                warm_count += 1

        # Multiple rollovers should keep hot prompt bounded and most turns KV Warm
        assert rollover_count >= 2
        assert warm_count >= 18
        assert max_hot_seen < 3_000

        # All 50 messages retained losslessly in SQLite + transcript.jsonl + archive chunks
        all_msgs = await store.get_all_messages(sess.id, include_archived=True)
        assert len(all_msgs) == 50
        chunks = await store.list_archive_chunks(sess.id)
        assert len(chunks) == rollover_count

        paths = layout.session_paths(sess.id)
        entries = TranscriptLogger.read_entries(paths.transcript_path)
        assert len([e for e in entries if e["type"] == "message"]) == 50
        assert len([e for e in entries if e["type"] == "rollover"]) == rollover_count
    finally:
        await store.close()


async def test_fastapi_per_message_reasoning_mode_override(tmp_path: Path) -> None:
    ws = tmp_path / "api_ws"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")
    adapter = _MultiDialectAdapter()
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
                        "active_model_id": "IFM/k2-horizon-mova-36b-a4b",
                        "reasoning_mode": "fast",
                    },
                )
            ).json()
            sid = sess["id"]

            async with client.stream(
                "POST",
                f"/sessions/{sid}/chat",
                json={"message": "Think deeply now", "reasoning_mode": "think"},
            ) as resp:
                assert resp.status_code == 200
                await resp.aread()

            assert adapter.requests[-1].extra_body["reasoning_effort"] == "high"


async def test_handoff_note_survives_simultaneous_rollover(tmp_path: Path) -> None:
    ws = tmp_path / "handoff_rollover_ws"
    ws.mkdir()
    cfg = HarnessConfig(
        workspace_root=ws,
        global_config_dir=tmp_path / ".global",
        soft_token_cap=650,
        rollover_floor_tokens=300,
        rollover_keep_recent_turns=1,
    )
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    adapter = _MultiDialectAdapter()

    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
            rollover_mode=RolloverMode.AUTO,
        )
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)

        for idx in range(1, 3):
            [
                ev
                async for ev in loop.run_turn(
                    session=sess, user_text=f"Turn {idx}: " + ("pad " * 85)
                )
            ]
            sess = await store.get_session(sess.id) or sess

        # Switch model right when rollover threshold triggers on the new turn
        sess = await store.update_session_settings(
            sess.id, active_model_id="qwen/qwen4-35b-a3b"
        )
        evs = [
            ev
            async for ev in loop.run_turn(
                session=sess, user_text="Continue after model switch " + ("pad " * 85)
            )
        ]
        assert any(e.type == "rollover" and e.data.get("triggered") for e in evs)
        slot3 = adapter.requests[-1].messages[0]["content"]
        assert "MODEL HANDOFF FROM `google/gemma-4-26b-a4b-qat`" in slot3
    finally:
        await store.close()
