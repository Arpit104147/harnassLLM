"""Tests for v0.6.4 Code-mode accuracy upgrades and Desktop <-> Headless/Harbor parity."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import patch

import pytest


from harnass import cli
from harnass.config import HarnessConfig, ProviderType, TerminalMode
from harnass.engine.explore import run_explore
from harnass.engine.loop import AgentLoop
from harnass.engine.project_facts import find_test_command
from harnass.models import LoadedModelInfo, ToolCall, ToolExecutionResult, VERIFY_EDIT
from harnass.permissions.broker import ApprovalScope, PermissionDecision, PermissionManager
from harnass.providers.base import BaseProviderAdapter, ProviderError, ProviderRequest, ProviderStreamChunk
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools.fs import FileSystemTools
from harnass.tools.graph import GraphBuildResult, GraphManager
from harnass.tools.snapshots import SnapshotManager


class _ScriptedAdapter(BaseProviderAdapter):
    """Plays back scripted tool-call / text responses and records every request."""

    def __init__(self, script: list[dict]) -> None:
        self.script = list(script)
        self.requests: list[ProviderRequest] = []

    async def list_models(self) -> list[LoadedModelInfo]:
        return [LoadedModelInfo(model_id="demo-model", provider=ProviderType.OPENAI_COMPAT, context_length=32768)]

    async def health_check(self) -> bool:
        return True

    async def stream_chat(
        self, request: ProviderRequest, cancel_event: asyncio.Event | None = None
    ) -> AsyncIterator[ProviderStreamChunk]:
        self.requests.append(request)
        if not self.script:
            yield ProviderStreamChunk(content_delta="Done.", prompt_tokens=100, completion_tokens=5, finish_reason="stop")
            return
        step = self.script.pop(0)
        if "tool_calls" in step:
            deltas = [
                {
                    "index": idx,
                    "id": tc.get("id", f"c_{idx}"),
                    "function": {"name": tc["name"], "arguments": json.dumps(tc.get("arguments", {}))},
                }
                for idx, tc in enumerate(step["tool_calls"])
            ]
            yield ProviderStreamChunk(
                content_delta=step.get("content", ""),
                tool_call_deltas=deltas,
                prompt_tokens=step.get("prompt_tokens", 120),
                completion_tokens=step.get("completion_tokens", 12),
                thinking_tokens=step.get("thinking_tokens", 0),
                finish_reason="tool_calls",
            )
        else:
            yield ProviderStreamChunk(
                content_delta=step.get("content", "Done."),
                prompt_tokens=step.get("prompt_tokens", 140),
                completion_tokens=step.get("completion_tokens", 10),
                thinking_tokens=step.get("thinking_tokens", 0),
                finish_reason="stop",
            )


async def _make_env(tmp_path: Path, **cfg_overrides):
    ws = tmp_path / "repo"
    ws.mkdir(exist_ok=True)
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / "cfg", **cfg_overrides)
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    perms = PermissionManager(layout.global_config_dir / "permissions.db", auto_allow_workspace_edits=True)
    await perms.initialize()
    snaps = SnapshotManager(layout)
    fs = FileSystemTools(config=cfg, permissions=perms, snapshots=snaps, store=store)
    session = await store.create_session(
        workspace_root=ws,
        provider=ProviderType.OPENAI_COMPAT,
        active_model_id="demo-model",
        terminal_mode=TerminalMode.BYPASS,
        chat_only=False,
    )
    return ws, cfg, layout, store, perms, fs, session


async def test_atomic_multi_edit_succeeds_and_reports_count(tmp_path: Path) -> None:
    ws, cfg, _, store, perms, fs, session = await _make_env(tmp_path)
    try:
        target = ws / "app.py"
        target.write_text(
            "def alpha():\n    return 1\n\ndef beta():\n    return 2\n\ndef gamma():\n    return 3\n",
            encoding="utf-8",
        )
        await fs.fs_read(session, ToolCall(id="r1", name="read", arguments={"path": "app.py"}))
        res = await fs.fs_edit(
            session,
            ToolCall(
                id="e1",
                name="edit",
                arguments={
                    "path": "app.py",
                    "edits": [
                        {"old": "return 1", "new": "return 10"},
                        {"old": "return 2", "new": "return 20"},
                        {"old": "return 3", "new": "return 30"},
                    ],
                },
            ),
            step_id=7,
        )
        assert res.ok, res.error
        assert "(3 edits," in res.output
        assert "snapshot=step_7" in res.output
        updated = target.read_text(encoding="utf-8")
        assert "return 10" in updated and "return 20" in updated and "return 30" in updated
    finally:
        await perms.close()
        await store.close()


async def test_atomic_multi_edit_rolls_back_on_failing_hunk(tmp_path: Path) -> None:
    ws, _, _, store, perms, fs, session = await _make_env(tmp_path)
    try:
        target = ws / "app.py"
        original = "a = 1\nb = 2\nc = 3\n"
        target.write_text(original, encoding="utf-8")
        await fs.fs_read(session, ToolCall(id="r1", name="read", arguments={"path": "app.py"}))
        res = await fs.fs_edit(
            session,
            ToolCall(
                id="e1",
                name="edit",
                arguments={
                    "path": "app.py",
                    "edits": [
                        {"old": "a = 1", "new": "a = 100"},
                        {"old": "missing_line = 999", "new": "z = 0"},
                        {"old": "c = 3", "new": "c = 300"},
                    ],
                },
            ),
        )
        assert not res.ok
        assert "Edit 2/3 failed:" in (res.error or "")
        assert target.read_text(encoding="utf-8") == original
    finally:
        await perms.close()
        await store.close()


async def test_multi_edit_parses_json_string_and_rejects_mixed_old(tmp_path: Path) -> None:
    ws, _, _, store, perms, fs, session = await _make_env(tmp_path)
    try:
        target = ws / "m.py"
        target.write_text("x = 1\ny = 2\n", encoding="utf-8")
        await fs.fs_read(session, ToolCall(id="r1", name="read", arguments={"path": "m.py"}))

        whole = await fs.fs_edit(
            session,
            ToolCall(
                id="e_whole",
                name="edit",
                arguments={"path": "m.py", "old": "", "new": "z = 0", "edits": [{"old": "y = 2", "new": "y = 3"}]},
            ),
        )
        assert not whole.ok and "replace the whole file" in (whole.error or "")
        assert target.read_text(encoding="utf-8") == "x = 1\ny = 2\n"

        # The first change where every model looks for it, and the further ones beside it
        both = await fs.fs_edit(
            session,
            ToolCall(
                id="e_both",
                name="edit",
                arguments={"path": "m.py", "old": "x = 1", "new": "x = 5", "edits": [{"old": "y = 2", "new": "y = 6"}]},
            ),
        )
        assert both.ok and "(2 edits," in both.output, both.error
        assert target.read_text(encoding="utf-8") == "x = 5\ny = 6\n"
        target.write_text("x = 1\ny = 2\n", encoding="utf-8")
        await fs.fs_read(session, ToolCall(id="r2", name="read", arguments={"path": "m.py"}))

        encoded = json.dumps([{"old": "x = 1", "new": "x = 10"}, {"old": "y = 2", "new": "y = 20"}])
        ok_res = await fs.fs_edit(
            session,
            ToolCall(id="e_str", name="edit", arguments={"path": "m.py", "edits": encoded}),
        )
        assert ok_res.ok, ok_res.error
        assert target.read_text(encoding="utf-8") == "x = 10\ny = 20\n"
    finally:
        await perms.close()
        await store.close()


async def test_explore_is_isolated_readonly_and_synthesizes_at_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws, cfg, _, store, perms, fs, session = await _make_env(tmp_path, benchmark_mode=False, custom_url="https://api.example.com/v1")
    # 0.9.4: a helper model runs only where Multi-Agent Mode allows it, see engine/agent_policy.py
    monkeypatch.setattr("harnass.engine.agent_policy.may_use_llm_agents", lambda *_: (True, ""))
    # A model at a service explores with calls of its own. One on this computer does not, see test_retrieval.py
    try:
        (ws / "calc.py").write_text("def compute(x):\n    return x * 2\n", encoding="utf-8")
        (ws / ".env").write_text("SECRET_TOKEN=supersecret\n", encoding="utf-8")
        perms.approval_callback = lambda req: asyncio.sleep(
            0, result=PermissionDecision(allowed=False, scope=ApprovalScope.DENY, reason="blocked secret")
        )
        graph = GraphManager(cfg)
        steps_seen: list[dict] = []

        # Attempt read, disallowed edit, sensitive .env read, then hit step cap -> synthesis turn
        script = [
            {"tool_calls": [{"id": "s1", "name": "search", "arguments": {"pattern": "compute"}}], "prompt_tokens": 50, "completion_tokens": 10},
            {"tool_calls": [{"id": "r1", "name": "read", "arguments": {"path": "calc.py"}}], "prompt_tokens": 60, "completion_tokens": 10},
            {"tool_calls": [{"id": "bad", "name": "edit", "arguments": {"path": "calc.py", "old": "", "new": "wiped"}}], "prompt_tokens": 70, "completion_tokens": 10},
            {"tool_calls": [{"id": "env", "name": "read", "arguments": {"path": ".env"}}], "prompt_tokens": 70, "completion_tokens": 10},
            {"tool_calls": [{"id": "r2", "name": "read", "arguments": {"path": "calc.py"}}], "prompt_tokens": 70, "completion_tokens": 10},
            {"tool_calls": [{"id": "r3", "name": "read", "arguments": {"path": "calc.py"}}], "prompt_tokens": 70, "completion_tokens": 10},
            {"content": "calc.py:1 defines `compute(x)`.", "prompt_tokens": 90, "completion_tokens": 15, "thinking_tokens": 5},
        ]
        adapter = _ScriptedAdapter(script)
        res = await run_explore(
            adapter,
            session,
            question="Where is compute defined?",
            fs_tools=fs,
            graph_manager=graph,
            has_map=False,
            config=cfg,
            call_id="exp1",
            on_step=steps_seen.append,
        )
        assert res.ok
        assert "[Explore: 3 reads, 1 search]" in res.output
        assert "calc.py:1" in res.output
        # File remained untouched and secret never leaked
        assert (ws / "calc.py").read_text(encoding="utf-8") == "def compute(x):\n    return x * 2\n"
        assert "supersecret" not in res.output
        # Main session DB untouched and read_state unpolluted
        assert await store.get_all_messages(session.id) == []
        assert fs._read_state.get(session.id, {}) == {}
        # Sub-agent tokens aggregated across all 6 loop steps + 1 synthesis turn
        assert res.prompt_tokens == 480
        assert res.completion_tokens == 75
        assert res.thinking_tokens == 5
        assert steps_seen[-1]["done"] is True

        # When the server breaks off, it is over as well, and what was read until then counts
        class Breaks(_ScriptedAdapter):
            async def stream_chat(self, request, cancel_event=None):
                if not self.script:
                    raise ProviderError("The server is gone.")
                async for chunk in super().stream_chat(request, cancel_event):
                    yield chunk

        steps_seen.clear()
        broken = await run_explore(
            Breaks([{"tool_calls": [{"name": "read", "arguments": {"path": "calc.py"}}], "prompt_tokens": 50}]),
            session, question="Where?", fs_tools=fs, graph_manager=graph, has_map=False, config=cfg, call_id="exp2",
            on_step=steps_seen.append,
        )  # fmt: skip
        assert not broken.ok and "The server is gone." in str(broken.error)
        assert (steps_seen[-1]["done"], steps_seen[-1]["prompt_tokens"]) == (True, 50)
        # Final synthesis call had tools=[]
        assert adapter.requests[-1].tools == []
        # Disallowed `edit` error fed back clearly
        tool_msgs = [m for m in adapter.requests[3].messages if m["role"] == "tool"]
        assert any("read-only" in m["content"] for m in tool_msgs)
    finally:
        await perms.close()
        await store.close()


async def test_verify_after_edit_nudges_once_for_code_only(tmp_path: Path) -> None:
    ws, cfg, layout, store, perms, _, session = await _make_env(tmp_path, verify_after_edit=True)
    try:
        script_file = ws / "script.sh"
        script_file.write_text("#!/bin/sh\necho old\n", encoding="utf-8")
        notes_file = ws / "README.md"
        notes_file.write_text("hello\n", encoding="utf-8")

        # 1. Editing .md only -> NO verify nudge
        adapter_md = _ScriptedAdapter([{"content": "Updated README."}])
        loop_md = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter_md)
        loop_md.register_tool(
            "edit",
            lambda tc: asyncio.sleep(
                0,
                result=ToolExecutionResult(
                    tool_call_id=tc.id,
                    tool_name="edit",
                    ok=True,
                    output="Edited `README.md` (+1 -1, snapshot=step_1).",
                    diff="--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n-hello\n+hi\n",
                    is_mutating=True,
                ),
            ),
        )
        adapter_md.script.insert(
            0, {"tool_calls": [{"id": "em1", "name": "edit", "arguments": {"path": "README.md", "old": "hello", "new": "hi"}}]}
        )
        md_events = [ev async for ev in loop_md.run_turn(session=session, user_text="Update docs")]
        assert not any(ev.type == "verify_nudge" for ev in md_events)

        # 2. Editing .sh without `run` -> triggers verify_nudge EXACTLY ONCE
        adapter_sh = _ScriptedAdapter(
            [
                {"tool_calls": [{"id": "es1", "name": "edit", "arguments": {"path": "script.sh", "old": "old", "new": "new"}}]},
                {"content": "All done."},
                {"content": "Still done."},
            ]
        )
        loop_sh = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter_sh)
        loop_sh.register_tool(
            "edit",
            lambda tc: asyncio.sleep(
                0,
                result=ToolExecutionResult(
                    tool_call_id=tc.id,
                    tool_name="edit",
                    ok=True,
                    output="Edited `script.sh` (+1 -1, snapshot=step_2).",
                    diff="--- a/script.sh\n+++ b/script.sh\n@@ -1 +1 @@\n-echo old\n+echo new\n",
                    is_mutating=True,
                ),
            ),
        )
        sh_events = [ev async for ev in loop_sh.run_turn(session=session, user_text="Update script")]
        nudges = [ev for ev in sh_events if ev.type == "verify_nudge"]
        assert len(nudges) == 1
        assert nudges[0].data["files"] == ["script.sh"]
        msgs = await store.get_all_messages(session.id)
        assert any(m.message.name == VERIFY_EDIT for m in msgs)

        # 3. Editing .py followed by `run` -> NO verify nudge
        adapter_ok = _ScriptedAdapter(
            [
                {"tool_calls": [{"id": "ep1", "name": "edit", "arguments": {"path": "a.py", "old": "1", "new": "2"}}]},
                {"tool_calls": [{"id": "rr1", "name": "run", "arguments": {"command": "python3 a.py"}}]},
                {"content": "Verified."},
            ]
        )
        loop_ok = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter_ok)
        loop_ok.register_tool(
            "edit",
            lambda tc: asyncio.sleep(
                0,
                result=ToolExecutionResult(
                    tool_call_id=tc.id,
                    tool_name="edit",
                    ok=True,
                    output="Edited `a.py` (+1 -1, snapshot=step_3).",
                    diff="--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-1\n+2\n",
                    is_mutating=True,
                ),
            ),
        )
        loop_ok.register_tool(
            "run",
            lambda tc: asyncio.sleep(
                0,
                result=ToolExecutionResult(tool_call_id=tc.id, tool_name="run", ok=True, output="ok"),
            ),
        )
        ok_events = [ev async for ev in loop_ok.run_turn(session=session, user_text="Fix and run")]
        assert not any(ev.type == "verify_nudge" for ev in ok_events)
    finally:
        await perms.close()
        await store.close()


async def test_cli_benchmark_mode_wires_answer_tests_and_cleans_graph_dir(tmp_path: Path) -> None:
    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (ws / "test_calc.py").write_text("from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n", encoding="utf-8")
    # Give the project a shell wrapper invoking the real test Python (avoids pyvenv.cfg lookup in fake .venv)
    venv = ws / ".venv" / "bin"
    venv.mkdir(parents=True)
    py_wrapper = venv / "python"
    py_wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    py_wrapper.chmod(0o755)
    site_pkgs = ws / ".venv" / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages" / "pytest"
    site_pkgs.mkdir(parents=True)

    traj_path = tmp_path / "logs" / "trajectory.json"
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / "cfg")
    parser = cli._build_parser()
    args = parser.parse_args(
        [
            "run",
            "--workspace",
            str(ws),
            "--prompt",
            "Break then fix add",
            "--full-access",
            "--benchmark-mode",
            "--model",
            "demo-model",
            "--base-url",
            "http://127.0.0.1:8000/v1",
            "--trajectory-out",
            str(traj_path),
        ]
    )
    script = [
        {"tool_calls": [{"id": "r1", "name": "read", "arguments": {"path": "calc.py"}}]},
        {"tool_calls": [{"id": "e1", "name": "edit", "arguments": {"path": "calc.py", "old": "return a + b", "new": "return a - b"}}]},
        {"content": "Done."},
        {"tool_calls": [{"id": "e2", "name": "edit", "arguments": {"path": "calc.py", "old": "return a - b", "new": "return a + b"}}]},
        {"content": "Fixed."},
    ]
    fake = _ScriptedAdapter(script)

    async def _fake_ensure_graph(self, root, *, force=False):
        gd = Path(root) / "graphify-out"
        gd.mkdir(parents=True, exist_ok=True)
        (gd / "graph.json").write_text("{}", encoding="utf-8")
        return GraphBuildResult(ok=True, status="built", message="ok", graph_path=str(gd / "graph.json"))

    with (
        patch("harnass.cli.create_provider_adapter", return_value=fake),
        patch.object(GraphManager, "ensure_graph", _fake_ensure_graph),
    ):
        code = await cli._cmd_run(args, cfg)

    assert code == 0
    # graphify-out created during benchmark run was cleaned up cleanly
    assert not (ws / "graphify-out").exists()
    data = json.loads(traj_path.read_text(encoding="utf-8"))
    assert data["benchmark_mode"] is True
    assert data["test_after_answer"] is True
    assert data["verify_after_edit"] is True
    assert data["explore_tool"] is True
    assert data["test_checks"] == 2
    tc_events = [e for e in data["events"] if e["type"] == "test_check"]
    assert [e["good"] for e in tc_events] == [False, True]


def test_find_test_command_cold_cargo_and_setup_cfg(tmp_path: Path) -> None:
    rust_dir = tmp_path / "rs"
    rust_dir.mkdir()
    (rust_dir / "Cargo.toml").write_text('[package]\nname = "demo"\n', encoding="utf-8")
    src = rust_dir / "src"
    src.mkdir()
    (src / "lib.rs").write_text("#[test]\nfn it_works() {}\n", encoding="utf-8")

    # Without target/, normal desktop skips cold cargo, benchmark mode enables it
    assert find_test_command(rust_dir, allow_cold_cargo=False) == ""
    cmd = find_test_command(rust_dir, allow_cold_cargo=True)
    if cmd:  # cargo installed on host
        assert cmd == "cargo test -q"
