"""Tests for Linux PTY runner, scratch offloading, and Phase 2 loop + SSE integration."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType, TerminalMode
from harnass.engine.loop import AgentLoop
from harnass.models import LoadedModelInfo, SessionInfo, ToolCall
from harnass.permissions import ApprovalScope, PermissionDecision, PermissionManager
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import (
    PtyTerminalRunner,
    attach_phase2_tools,
    build_phase2_bundle,
    line_hash,
)


class _ScriptedPhase2Adapter(BaseProviderAdapter):
    """Deterministic fake model driving multi-step Phase 2 tool turns."""

    def __init__(self, turns: list[list[ProviderStreamChunk]]) -> None:
        self.turns = list(turns)
        self.requests: list[ProviderRequest] = []

    async def list_models(self) -> list[LoadedModelInfo]:
        return [LoadedModelInfo(model_id="google/gemma-4-26b-a4b-qat", context_length=16384)]

    async def health_check(self) -> bool:
        return True

    async def stream_chat(
        self, request: ProviderRequest, cancel_event: asyncio.Event | None = None
    ):
        self.requests.append(request)
        chunks = self.turns.pop(0)
        for ch in chunks:
            if cancel_event is not None and cancel_event.is_set():
                return
            await asyncio.sleep(0)
            yield ch


async def test_pty_env_scrubbing_ansi_scratch_timeout_and_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-value-999999")
    monkeypatch.setenv("MY_CUSTOM_TOKEN", "tok-abc-1234567890")

    cfg = HarnessConfig(
        workspace_root=ws,
        global_config_dir=tmp_path / ".global",
        scratch_line_cap=25,
        scratch_char_cap=500,
    )
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()

    async def _allow(_req) -> PermissionDecision:
        return PermissionDecision(allowed=True, scope=ApprovalScope.ONCE)

    perms = PermissionManager(layout.global_config_dir / "permissions.db", approval_callback=_allow)
    await perms.initialize()
    runner = PtyTerminalRunner(config=cfg, layout=layout, permissions=perms)

    try:
        # 1. BASIC mode runs safe command without shell and blocks shell chaining
        s_basic = SessionInfo(
            id="s_basic",
            workspace_root=str(ws),
            title="basic",
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
            terminal_mode=TerminalMode.BASIC,
        )
        ok_pwd = await runner.exec_cmd(
            s_basic, ToolCall(id="1", name="exec_cmd", arguments={"command": "pwd"})
        )
        assert ok_pwd.ok is True
        assert str(ws) in ok_pwd.output

        bad_chain = await runner.exec_cmd(
            s_basic, ToolCall(id="2", name="exec_cmd", arguments={"command": "pwd && ls"})
        )
        assert bad_chain.ok is False
        assert "Basic mode" in (bad_chain.error or "")

        # 2. ADVANCED mode scrubs sensitive env vars + strips ANSI + redacts printed tokens
        s_adv = s_basic.model_copy(update={"id": "s_adv", "terminal_mode": TerminalMode.ADVANCED})
        env_check = await runner.exec_cmd(
            s_adv,
            ToolCall(
                id="3",
                name="exec_cmd",
                arguments={
                    "command": (
                        "python3 -c \"import os; "
                        "print('OPENAI=' + os.environ.get('OPENAI_API_KEY', 'MISSING')); "
                        "print('TOK=' + os.environ.get('MY_CUSTOM_TOKEN', 'MISSING')); "
                        "print('\\x1b[31mANSI_OK\\x1b[0m'); "
                        "print('LEAK=sk-proj-1234567890abcdef')\""
                    )
                },
            ),
        )
        assert env_check.ok is True
        assert "OPENAI=MISSING" in env_check.output
        assert "TOK=MISSING" in env_check.output
        assert "\x1b[" not in env_check.output
        assert "ANSI_OK" in env_check.output
        assert "sk-proj-1234567890abcdef" not in env_check.output
        assert "[REDACTED_API_KEY]" in env_check.output

        # 3. Scratch offload when output exceeds line cap (25 lines)
        big_out = await runner.exec_cmd(
            s_adv,
            ToolCall(
                id="4",
                name="exec_cmd",
                arguments={"command": "python3 -c \"print('\\n'.join(f'row_{i}' for i in range(60)))\""},
            ),
        )
        assert big_out.ok is True
        assert big_out.scratch_path is not None
        scratch_file = Path(big_out.scratch_path)
        assert scratch_file.exists() and scratch_file.name == "cmd_001.log"
        assert "row_0" in big_out.output and "row_59" in big_out.output
        assert "row_30" not in big_out.output
        assert len(scratch_file.read_text(encoding="utf-8").splitlines()) == 60

        # Non-zero exit preserves bounded output + scratch path cleanly
        fail_out = await runner.exec_cmd(
            s_adv,
            ToolCall(
                id="5",
                name="exec_cmd",
                arguments={"command": "python3 -c \"import sys; print('boom trace'); sys.exit(2)\""},
            ),
        )
        assert fail_out.ok is False
        assert fail_out.exit_code == 2
        assert "boom trace" in fail_out.output

        # 4. Timeout terminates process group promptly
        timed_out = await runner.exec_cmd(
            s_adv,
            ToolCall(id="6", name="exec_cmd", arguments={"command": "sleep 15", "timeout_s": 1}),
        )
        assert timed_out.ok is False
        assert "timed out" in (timed_out.error or "").lower()

        # 5. User cancel event aborts running subprocess
        cancel_ev = asyncio.Event()

        async def _trigger_cancel() -> None:
            await asyncio.sleep(0.2)
            cancel_ev.set()

        asyncio.create_task(_trigger_cancel())
        aborted = await runner.exec_cmd(
            s_adv,
            ToolCall(id="7", name="exec_cmd", arguments={"command": "sleep 15", "timeout_s": 10}),
            cancel_event=cancel_ev,
        )
        assert aborted.ok is False
        assert "aborted" in (aborted.error or "").lower()

        # 6. BYPASS mode retains environment variables (while still keeping harmful block)
        s_byp = s_basic.model_copy(update={"id": "s_byp", "terminal_mode": TerminalMode.BYPASS})
        byp_env = await runner.exec_cmd(
            s_byp,
            ToolCall(
                id="8",
                name="exec_cmd",
                arguments={"command": "python3 -c \"import os; print('HAS_KEY=' + str(bool(os.environ.get('OPENAI_API_KEY'))))\""},
            ),
        )
        assert byp_env.ok is True
        assert "HAS_KEY=True" in byp_env.output

        # 7. Slow async on_output callbacks are awaited before exec_cmd returns
        streamed_deltas: list[str] = []

        async def _slow_cb(delta: str) -> None:
            await asyncio.sleep(0.05)
            streamed_deltas.append(delta)

        cb_res = await runner.exec_cmd(
            s_adv,
            ToolCall(
                id="9",
                name="exec_cmd",
                arguments={"command": "python3 -c \"print('FLUSH_OK_TOKEN')\""},
            ),
            on_output=_slow_cb,
        )
        assert cb_res.ok is True
        assert "FLUSH_OK_TOKEN" in "".join(streamed_deltas)
    finally:
        await perms.close()


async def test_phase2_agent_loop_end_to_end_edit_and_verify(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    target = ws / "greet.py"
    target.write_text("def greet():\n    return 'old'\n", encoding="utf-8")
    l2_hash = line_hash("    return 'old'")
    l2_anchor = f"2:{l2_hash}"

    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()

    bundle = build_phase2_bundle(cfg, layout, auto_allow_workspace_edits=True)
    await bundle.initialize()

    adapter = _ScriptedPhase2Adapter(
        [
            [
                ProviderStreamChunk(
                    content_delta="",
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "call_r",
                            "function": {"name": "fs_read", "arguments": '{"path":"greet.py"}'},
                        }
                    ],
                )
            ],
            [
                ProviderStreamChunk(
                    content_delta="",
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "call_e",
                            "function": {
                                "name": "fs_edit",
                                "arguments": json.dumps(
                                    {
                                        "path": "greet.py",
                                        "edits": [
                                            {
                                                "start_anchor": l2_anchor,
                                                "end_anchor": l2_anchor,
                                                "new": "    return 'new'",
                                            }
                                        ],
                                    }
                                ),
                            },
                        }
                    ],
                )
            ],
            [
                ProviderStreamChunk(
                    content_delta="",
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "call_x",
                            "function": {
                                "name": "exec_cmd",
                                "arguments": json.dumps(
                                    {
                                        "command": "python3 -c \"import greet; assert greet.greet() == 'new'; print('VERIFIED')\""
                                    }
                                ),
                            },
                        }
                    ],
                )
            ],
            [ProviderStreamChunk(content_delta="Updated and verified greet().")],
        ]
    )

    try:
        # Use BYPASS or allow exec_cmd in test? In ADVANCED mode mutating command would ask approval;
        # pass auto-approve callback via test bundle or BYPASS mode to verify full loop seamlessly.
        bundle.permissions.approval_callback = lambda _r: asyncio.sleep(0, result=PermissionDecision(allowed=True, scope=ApprovalScope.ONCE))  # type: ignore[assignment]
        session = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
            terminal_mode=TerminalMode.ADVANCED,
        )
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)
        attach_phase2_tools(loop, session, bundle, store)

        events = [ev async for ev in loop.run_turn(session=session, user_text="Update greet")]
        types = [e.type for e in events]
        assert "worklog_appended" in types
        assert "done" in types
        assert "VERIFIED" in next(
            e.data["output"]
            for e in events
            if e.type == "tool_result" and e.data["tool_name"] == "exec_cmd"
        )
        assert "return 'new'" in target.read_text(encoding="utf-8")

        # Verify WORKLOG recorded all 3 steps and snapshot can undo
        worklog_text = layout.session_paths(session.id).worklog_path.read_text(encoding="utf-8")
        assert "`fs_read`" in worklog_text
        assert "`fs_edit`" in worklog_text
        assert "`exec_cmd`" in worklog_text

        snaps = bundle.for_workspace(ws).snapshots.list_snapshots(session.id)
        assert len(snaps) == 1
        bundle.for_workspace(ws).snapshots.restore_snapshot(session.id, snaps[0].step_id)
        assert "return 'old'" in target.read_text(encoding="utf-8")
    finally:
        await bundle.close()
        await store.close()


async def test_fastapi_interactive_sse_permission_and_snapshot_endpoints(tmp_path: Path) -> None:
    ws = tmp_path / "app_ws"
    ws.mkdir()
    (ws / "hello.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    l2_anchor = f"2:{line_hash('beta')}"

    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")
    adapter = _ScriptedPhase2Adapter(
        [
            [
                ProviderStreamChunk(
                    content_delta="",
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "r1",
                            "function": {"name": "fs_read", "arguments": '{"path":"hello.txt"}'},
                        }
                    ],
                )
            ],
            [
                ProviderStreamChunk(
                    content_delta="",
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "e1",
                            "function": {
                                "name": "fs_edit",
                                "arguments": json.dumps(
                                    {
                                        "path": "hello.txt",
                                        "edits": [
                                            {
                                                "start_anchor": l2_anchor,
                                                "end_anchor": l2_anchor,
                                                "new": "gamma",
                                            }
                                        ],
                                    }
                                ),
                            },
                        }
                    ],
                )
            ],
            [ProviderStreamChunk(content_delta="Edited hello.txt after user approval.")],
        ]
    )

    app = create_app(
        cfg,
        adapter_overrides={ProviderType.LM_STUDIO: adapter},
        auto_allow_workspace_edits=False,
    )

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

            async def _approve_pending_prompt() -> None:
                for _ in range(100):
                    pending = (await client.get(f"/sessions/{sid}/permissions")).json()
                    if pending:
                        req_id = pending[0]["request_id"]
                        res_perm = await client.post(
                            f"/sessions/{sid}/permissions/{req_id}",
                            json={"scope": "always"},
                        )
                        assert res_perm.status_code == 200
                        assert res_perm.json()["allowed"] is True
                        return
                    await asyncio.sleep(0.01)
                raise AssertionError("Timed out waiting for pending permission prompt")

            approver = asyncio.create_task(_approve_pending_prompt())
            async with client.stream(
                "POST", f"/sessions/{sid}/chat", json={"message": "Change beta to gamma"}
            ) as resp:
                assert resp.status_code == 200
                raw_sse = (await resp.aread()).decode("utf-8")
            await approver

            assert "event: permission_request" in raw_sse
            assert "event: done" in raw_sse
            assert (ws / "hello.txt").read_text(encoding="utf-8") == "alpha\ngamma\n"

            # Verify persisted ALWAYS rule endpoint and deletion
            rules = (await client.get("/permissions/rules")).json()
            assert len(rules) == 1
            rule_id = rules[0]["id"]
            del_resp = await client.delete(f"/permissions/rules/{rule_id}")
            assert del_resp.status_code == 200
            assert (await client.get("/permissions/rules")).json() == []

            # Verify snapshot list and restore endpoints
            snaps = (await client.get(f"/sessions/{sid}/snapshots")).json()
            assert len(snaps) == 1
            step_id = snaps[0]["step_id"]
            restored = await client.post(f"/sessions/{sid}/snapshots/{step_id}/restore")
            assert restored.status_code == 200
            assert (ws / "hello.txt").read_text(encoding="utf-8") == "alpha\nbeta\n"
