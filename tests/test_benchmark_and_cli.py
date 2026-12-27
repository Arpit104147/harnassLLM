"""Unit tests for headless `harnassllm run`, OpenAI env vars, `--benchmark-mode`, and Harbor adapter."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import patch

import pytest

from benchmarks.harbor_agent import build_run_command, trajectory_to_atif, write_atif_jsonl
from harnass import cli
from harnass.config import (
    BENCHMARK_MAX_STEPS,
    BENCHMARK_SOFT_TOKEN_CAP,
    HarnessConfig,
    ProviderType,
    TerminalMode,
)
from harnass.models import LoadedModelInfo, SessionInfo, ToolCall
from harnass.permissions.broker import PermissionManager
from harnass.providers.base import BaseProviderAdapter, ProviderError, ProviderRequest, ProviderStreamChunk
from harnass.storage import WorkspaceLayout
from harnass.tools.fs import FileSystemTools
from harnass.tools.snapshots import SnapshotManager


class _FakeAdapter(BaseProviderAdapter):
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    async def list_models(self) -> list[LoadedModelInfo]:
        return [
            LoadedModelInfo(
                model_id="demo-model",
                provider=ProviderType.OPENAI_COMPAT,
                context_length=65_536,
                is_loaded=True,
            )
        ]

    async def health_check(self) -> bool:
        return not self.fail

    async def stream_chat(
        self, request: ProviderRequest, cancel_event: asyncio.Event | None = None
    ) -> AsyncIterator[ProviderStreamChunk]:
        self.calls += 1
        if self.fail:
            raise ProviderError("Simulated provider failure")
        if self.calls == 1:
            yield ProviderStreamChunk(
                tool_call_deltas=[
                    {
                        "index": 0,
                        "id": "call_1",
                        "function": {
                            "name": "edit",
                            "arguments": json.dumps({"path": "hello.txt", "old": "", "new": "done\n"}),
                        },
                    }
                ],
                prompt_tokens=120,
                completion_tokens=20,
                finish_reason="tool_calls",
            )
            return
        yield ProviderStreamChunk(
            content_delta="Created hello.txt successfully.",
            prompt_tokens=220,
            completion_tokens=10,
            finish_reason="stop",
        )


def test_normal_vs_benchmark_mode_config_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HARNASS_BENCHMARK_MODE", raising=False)
    normal = HarnessConfig.load_with_user_settings(workspace_root=tmp_path, global_config_dir=tmp_path / "cfg")
    assert normal.benchmark_mode is False
    assert normal.max_steps_per_turn == 60
    assert normal.soft_token_cap == 10_000
    assert normal.test_after_answer is False
    assert normal.verify_after_edit is True
    assert normal.explore_tool is True

    # HARNASS_BENCHMARK_MODE=1 enables overrides without touching settings.json
    monkeypatch.setenv("HARNASS_BENCHMARK_MODE", "1")
    bench = HarnessConfig.load_with_user_settings(workspace_root=tmp_path, global_config_dir=tmp_path / "cfg")
    assert bench.benchmark_mode is True
    assert bench.max_steps_per_turn == BENCHMARK_MAX_STEPS == 1_000
    assert bench.soft_token_cap == BENCHMARK_SOFT_TOKEN_CAP == 40_000
    assert bench.test_after_answer is True
    assert bench.verify_after_edit is True
    assert bench.explore_tool is True

    # Explicit overrides take precedence over benchmark defaults
    custom = bench.with_benchmark_overrides(
        benchmark_mode=True,
        max_steps=95,
        soft_token_cap=32_000,
        test_after_answer=False,
        verify_after_edit=False,
        explore_tool=False,
    )
    assert custom.max_steps_per_turn == 95
    assert custom.soft_token_cap == 32_000
    assert custom.test_after_answer is False
    assert custom.verify_after_edit is False
    assert custom.explore_tool is False

    # Persisting user settings must NOT save benchmark_mode
    saved_path = bench.save_user_settings()
    saved = json.loads(saved_path.read_text(encoding="utf-8"))
    assert "benchmark_mode" not in saved


def test_openai_env_resolution_and_cli_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "cfg")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    unchanged, provider = cfg.with_openai_env()
    assert provider == ProviderType.LLAMA_CPP
    assert unchanged.custom_url == cfg.custom_url

    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9999/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-secret")
    env_cfg, env_provider = cfg.with_openai_env()
    assert env_provider == ProviderType.OPENAI_COMPAT
    assert env_cfg.custom_url == "http://127.0.0.1:9999/v1"
    assert env_cfg.custom_api_key == "sk-env-secret"

    cli_cfg, cli_provider = cfg.with_openai_env(
        base_url="http://10.0.0.5:8000", api_key="sk-cli", provider="openai_compat"
    )
    assert cli_provider == ProviderType.OPENAI_COMPAT
    assert cli_cfg.custom_url == "http://10.0.0.5:8000"
    assert cli_cfg.custom_api_key == "sk-cli"


async def _make_fs_tools(tmp_path: Path, *, benchmark_mode: bool) -> tuple[FileSystemTools, SessionInfo, PermissionManager]:
    cfg = HarnessConfig(
        workspace_root=tmp_path,
        global_config_dir=tmp_path / "cfg",
        benchmark_mode=benchmark_mode,
    )
    layout = WorkspaceLayout(tmp_path, cfg.global_config_dir)
    layout.ensure_initialized()
    perms = PermissionManager(
        layout.global_config_dir / "permissions.db",
        auto_allow_workspace_reads=True,
        auto_allow_workspace_edits=True,
    )
    await perms.initialize()
    snaps = SnapshotManager(layout)
    fs = FileSystemTools(config=cfg, permissions=perms, snapshots=snaps)
    session = SessionInfo(
        id="s1",
        title="test",
        workspace_root=str(tmp_path),
        provider=ProviderType.OPENAI_COMPAT,
        active_model_id="demo",
        terminal_mode=TerminalMode.BYPASS,
    )
    return fs, session, perms


async def test_large_overwrite_hard_blocks_in_normal_mode(tmp_path: Path) -> None:
    target = tmp_path / "module.py"
    original = "\n".join(f"line_{i} = {i}" for i in range(1, 21)) + "\n"
    target.write_text(original, encoding="utf-8")

    fs, session, perms = await _make_fs_tools(tmp_path, benchmark_mode=False)
    try:
        read_res = await fs.fs_read(session, ToolCall(id="r1", name="read", arguments={"path": "module.py", "limit": 100}))
        assert read_res.ok

        # Both first and second attempts MUST remain hard-blocked in normal mode
        for call_id in ("e1", "e2"):
            res = await fs.fs_edit(
                session,
                ToolCall(id=call_id, name="edit", arguments={"path": "module.py", "old": "", "new": "x = 1\n"}),
            )
            assert not res.ok
            assert "would be gone" in (res.error or "")
        assert target.read_text(encoding="utf-8") == original
    finally:
        await perms.close()


async def test_large_overwrite_warns_once_then_allows_in_benchmark_mode(tmp_path: Path) -> None:
    target = tmp_path / "module.py"
    original = "\n".join(f"line_{i} = {i}" for i in range(1, 21)) + "\n"
    target.write_text(original, encoding="utf-8")

    fs, session, perms = await _make_fs_tools(tmp_path, benchmark_mode=True)
    try:
        read_res = await fs.fs_read(session, ToolCall(id="r1", name="read", arguments={"path": "module.py", "limit": 100}))
        assert read_res.ok

        first = await fs.fs_edit(
            session,
            ToolCall(id="e1", name="edit", arguments={"path": "module.py", "old": "", "new": "x = 1\n"}),
        )
        assert not first.ok
        assert "Warning:" in (first.error or "")
        assert ">70%" in (first.error or "")
        assert "retry" in (first.error or "").lower()
        assert target.read_text(encoding="utf-8") == original

        # Retry on the same file proceeds cleanly
        second = await fs.fs_edit(
            session,
            ToolCall(id="e2", name="edit", arguments={"path": "module.py", "old": "", "new": "x = 1\n"}),
        )
        assert second.ok, second.error
        assert target.read_text(encoding="utf-8") == "x = 1\n"
    finally:
        await perms.close()


async def test_cli_run_non_interactive_success_and_trajectory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    prompt_file = tmp_path / "instruction.md"
    prompt_file.write_text("Create hello.txt with 'done'.", encoding="utf-8")
    traj_path = tmp_path / "logs" / "trajectory.json"
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / "cfg")
    parser = cli._build_parser()
    args = parser.parse_args(
        [
            "run",
            "--workspace",
            str(ws),
            "--prompt-file",
            str(prompt_file),
            "--full-access",
            "--benchmark-mode",
            "--no-graph",
            "--model",
            "demo-model",
            "--base-url",
            "http://127.0.0.1:8000/v1",
            "--trajectory-out",
            str(traj_path),
        ]
    )
    fake = _FakeAdapter()
    monkeypatch.setattr("builtins.input", lambda *a, **k: (_ for _ in ()).throw(AssertionError("input() called!")))
    with patch("harnass.cli.create_provider_adapter", return_value=fake):
        code = await cli._cmd_run(args, cfg)

    assert code == 0
    assert (ws / "hello.txt").read_text(encoding="utf-8") == "done\n"
    data = json.loads(traj_path.read_text(encoding="utf-8"))
    assert data["status"] == "completed"
    assert data["exit_code"] == 0
    assert data["benchmark_mode"] is True
    assert data["max_steps_per_turn"] == 1_000
    assert data["soft_token_cap"] == 40_000
    assert data["prompt_tokens"] == 220
    assert data["completion_tokens"] == 30


async def test_cli_run_returns_nonzero_on_provider_error(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    traj_path = tmp_path / "err_traj.json"
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / "cfg")
    parser = cli._build_parser()
    args = parser.parse_args(
        [
            "run",
            "--workspace",
            str(ws),
            "--prompt",
            "Do something",
            "--full-access",
            "--no-graph",
            "--model",
            "demo-model",
            "--base-url",
            "http://127.0.0.1:8000/v1",
            "--trajectory-out",
            str(traj_path),
        ]
    )
    with patch("harnass.cli.create_provider_adapter", return_value=_FakeAdapter(fail=True)):
        code = await cli._cmd_run(args, cfg)

    assert code == 1
    data = json.loads(traj_path.read_text(encoding="utf-8"))
    assert data["status"] == "error"
    assert "Simulated provider failure" in data["error"]


def test_harbor_adapter_helpers(tmp_path: Path) -> None:
    cmd = build_run_command(
        "Fix bug in foo.py",
        model_name="openai/qwen-coder",
        workspace="/testbed",
        logs_dir="/logs/agent",
        benchmark_mode=True,
    )
    assert "--full-access" in cmd
    assert "--benchmark-mode" in cmd
    assert "--no-graph" not in cmd
    assert "--model qwen-coder" in cmd
    assert "--workspace /testbed" in cmd
    assert "--prompt 'Fix bug in foo.py'" in cmd

    no_graph_cmd = build_run_command("Check", no_graph=True)
    assert "--no-graph" in no_graph_cmd

    traj = {
        "prompt": "Fix bug",
        "model": "qwen-coder",
        "benchmark_mode": True,
        "events": [
            {"type": "tool_call", "id": "c1", "name": "read", "arguments": {"path": "foo.py"}},
            {"type": "tool_result", "tool_call_id": "c1", "tool_name": "read", "ok": True, "output": "x = 1"},
            {"type": "test_check", "good": False, "for_user": "1 test fails"},
            {"type": "verify_nudge", "files": ["foo.py"]},
        ],
        "final_response": "Fixed.",
        "prompt_tokens": 500,
        "completion_tokens": 40,
        "thinking_tokens": 10,
        "steps": 1,
        "status": "completed",
        "exit_code": 0,
    }
    atif = trajectory_to_atif(traj)
    assert [r["source"] for r in atif] == [
        "user",
        "agent",
        "observation",
        "observation",
        "observation",
        "agent",
    ]
    assert atif[3]["event"] == "test_check"
    assert atif[4]["event"] == "verify_nudge"
    assert atif[-1]["metrics"]["prompt_tokens"] == 500

    traj_path = tmp_path / "trajectory.json"
    out_path = tmp_path / "trajectory.atif.jsonl"
    traj_path.write_text(json.dumps(traj), encoding="utf-8")
    write_atif_jsonl(traj_path, out_path)
    lines = [json.loads(ln) for ln in out_path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 6
