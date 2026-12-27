"""Phase 6.1 automated 21-task benchmark runner (deterministic CI + live local LM mode)."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from evals.dialect_compare import DialectComparisonReport
from evals.suite import EvalCategory, EvalTask, get_tasks
from evals.tuning import SkillRouterBenchmarkReport, ThresholdTuningReport
from harnass.config import HarnessConfig, ProviderType, RolloverMode, TerminalMode
from harnass.engine.archive import ChunkArchiver
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.loop import AgentLoop
from harnass.engine.prompt import estimate_messages_tokens, estimate_tokens
from harnass.models import ChatMessage, LoadedModelInfo, SessionInfo
from harnass.permissions import ApprovalScope, PermissionDecision, PermissionPromptRequest
from harnass.engine.tool_schemas import tool_name
from harnass.providers import create_provider_adapter
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.storage import SessionStore, TranscriptLogger, WorkspaceLayout
from harnass.tools import attach_phase2_tools, build_phase2_bundle, line_hash


class EvalMode(StrEnum):
    """Evaluation execution mode."""

    DETERMINISTIC = "deterministic"
    LIVE = "live"


class EvalTaskResult(BaseModel):
    """Per-task telemetry and accuracy result."""

    task_id: str
    category: EvalCategory
    title: str
    passed: bool
    steps: int = 0
    prompt_tokens_last: int = 0
    hot_tokens_peak: int = 0
    graph_result_tokens: int = 0
    raw_baseline_tokens: int = 0
    kv_warm_hits: int = 0
    kv_total_checks: int = 0
    edit_retries: int = 0
    rollovers_triggered: int = 0
    elapsed_ms: float = 0.0
    final_answer_preview: str = ""
    failure_reason: str = ""


class EvalSuiteReport(BaseModel):
    """Aggregate report for all executed Phase 6.1 tasks."""

    mode: EvalMode
    provider: ProviderType
    primary_model: str
    total_tasks: int
    passed_tasks: int
    pass_rate: float
    graph_tokens_saved_pct: float = 0.0
    surgical_first_pass_rate: float = 0.0
    recall_accuracy: float = 0.0
    handoff_accuracy: float = 0.0
    stress_max_hot_tokens: int = 0
    overall_kv_warm_rate: float = 0.0
    results: list[EvalTaskResult] = Field(default_factory=list)


def _format_dialect_tool_call(
    model_id: str,
    call_id: str,
    name: str,
    arguments: dict[str, Any],
    thought: str,
) -> ProviderStreamChunk:
    """Emit tool calls in the model's native dialect to validate parser + loop parity."""
    dialect = ModelDialectRegistry.detect(model_id)
    args_json = json.dumps(arguments)
    if dialect.value == "gemma4":
        raw = (
            f"<|channel>thought\n{thought}\n<channel|>"
            f"<|tool_call>call:{name}{args_json}<tool_call|>"
        )
        return ProviderStreamChunk(content_delta=raw, prompt_tokens=320, completion_tokens=28, finish_reason="stop")
    if dialect.value in ("qwen_moe", "qwen4_hybrid"):
        raw = (
            f"<think>{thought}</think>"
            f'<tool_call>\n{{"name": "{name}", "arguments": {args_json}}}\n</tool_call>'
        )
        return ProviderStreamChunk(content_delta=raw, prompt_tokens=320, completion_tokens=28, finish_reason="stop")
    if dialect.value == "k2_horizon":
        raw = (
            f"<ifm|think>{thought}</ifm|think>"
            f'<ifm|tool_calls>[{{"name": "{name}", "arguments": {args_json}}}]</ifm|tool_calls>'
        )
        return ProviderStreamChunk(content_delta=raw, prompt_tokens=320, completion_tokens=28, finish_reason="stop")
    return ProviderStreamChunk(
        thinking_delta=thought,
        tool_call_deltas=[
            {
                "index": 0,
                "id": call_id,
                "function": {"name": name, "arguments": args_json},
            }
        ],
        prompt_tokens=320,
        completion_tokens=28,
        finish_reason="tool_calls",
    )


class _DeterministicSuiteAdapter(BaseProviderAdapter):
    """Deterministic multi-dialect mock provider driving genuine AgentLoop tool turns."""

    def __init__(
        self,
        task: EvalTask,
        ws: Path,
        session_id: str,
        *,
        turn_counter_ref: list[int] | None = None,
    ) -> None:
        self.task = task
        self.ws = ws
        self.session_id = session_id
        self.turn_counter_ref = turn_counter_ref or [0]

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(
        self,
        request: ProviderRequest,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[ProviderStreamChunk]:
        await asyncio.sleep(0)
        tid = self.task.task_id
        msgs = request.messages
        last = msgs[-1] if msgs else {}
        role = str(last.get("role", ""))
        last_tool_name = str(last.get("name", ""))
        # The app may have said something after it, such as to check the change
        last_tool_out = str(next((m for m in reversed(msgs) if m.get("role") == "tool"), last).get("content", ""))
        tool_steps = sum(1 for m in reversed(msgs) if m.get("role") == "tool")
        # Count tool messages ONLY in current user turn
        cur_tools: list[dict[str, Any]] = []
        for m in reversed(msgs):
            if m.get("role") == "user" and "[Verify changes]" not in str(m.get("content", "")):
                break  # the app asks for a check in the middle of a turn, which begins no new one
            if m.get("role") == "tool":
                cur_tools.append(m)
        cur_tools.reverse()
        step_n = len(cur_tools)
        mid = request.model_id

        # 1. Repo Navigation (Graphify AST vs non-code guard)
        if tid in ("nav_01_callers", "nav_02_entrypoint", "nav_03_god_nodes", "nav_04_path_trace"):
            if step_n == 0:
                mode_arg = {
                    "nav_01_callers": {"mode": "query", "target": "verify_token"},
                    "nav_02_entrypoint": {"mode": "node", "target": "api.py"},
                    "nav_03_god_nodes": {"mode": "god_nodes"},
                    "nav_04_path_trace": {"mode": "path", "target": "handle_route -> verify_token"},
                }[tid]
                yield _format_dialect_tool_call(mid, "nav_q", "graph_query", mode_arg, "Query AST graph first.")
                return
            if step_n == 1 and tid == "nav_01_callers":
                yield _format_dialect_tool_call(
                    mid, "nav_n", "graph_query", {"mode": "neighbors", "target": "service.py"}, "Check downstream callers."
                )
                return
            yield ProviderStreamChunk(
                content_delta=f"AST result verified: {last_tool_out}",
                prompt_tokens=360,
                completion_tokens=24,
                finish_reason="stop",
            )
            return

        if tid == "nav_05_non_code_guard":
            if step_n == 0:
                yield _format_dialect_tool_call(
                    mid, "nav_ls", "fs_search", {"mode": "glob", "pattern": "*"}, "Docs folder scan."
                )
                return
            yield ProviderStreamChunk(
                content_delta=f"Non-code folder listing: {last_tool_out}",
                prompt_tokens=310,
                completion_tokens=16,
                finish_reason="stop",
            )
            return

        # 2. Surgical Bug Fixes (5 tasks)
        if tid == "fix_01_syntax_guard":
            if step_n == 0:
                yield _format_dialect_tool_call(mid, "r1", "fs_read", {"path": "billing.py"}, "Read billing.py.")
                return
            anchor = f"2:{line_hash('    return amount * 0.10')}"
            if step_n == 1:
                # Deliberate SyntaxError to exercise pre-commit AST rejection
                yield _format_dialect_tool_call(
                    mid,
                    "e1",
                    "fs_edit",
                    {"path": "billing.py", "edits": [{"start_anchor": anchor, "end_anchor": anchor, "new": "    return (amount * 0.15"}]},
                    "Apply edit.",
                )
                return
            if step_n == 2:
                yield _format_dialect_tool_call(
                    mid,
                    "e2",
                    "fs_edit",
                    {"path": "billing.py", "edits": [{"start_anchor": anchor, "end_anchor": anchor, "new": "    return amount * 0.15"}]},
                    "Fix unclosed parenthesis after AST rejection.",
                )
                return
            yield ProviderStreamChunk(content_delta="Updated billing.py rate to 0.15.", prompt_tokens=390, completion_tokens=14, finish_reason="stop")
            return

        if tid == "fix_02_multi_file_sig":
            if step_n == 0:
                yield _format_dialect_tool_call(mid, "r1", "fs_read", {"path": "calc.py"}, "Read calc.py.")
                return
            anchor = f"2:{line_hash('    return a - b')}"
            if step_n == 1:
                yield _format_dialect_tool_call(
                    mid,
                    "e1",
                    "fs_edit",
                    {"path": "calc.py", "edits": [{"start_anchor": anchor, "end_anchor": anchor, "new": "    return a * b"}]},
                    "Fix multiplier bug.",
                )
                return
            if step_n == 2:
                yield _format_dialect_tool_call(
                    mid, "t1", "exec_cmd", {"command": f"{sys.executable} -m pytest -q tests/test_calc.py"}, "Verify with pytest."
                )
                return
            yield ProviderStreamChunk(content_delta=f"Verified with pytest: {last_tool_out}", prompt_tokens=420, completion_tokens=16, finish_reason="stop")
            return

        if tid == "fix_03_off_by_one":
            if step_n == 0:
                yield _format_dialect_tool_call(mid, "r1", "fs_read", {"path": "pager.py"}, "Read pager.py.")
                return
            anchor = f"2:{line_hash('    return items[start : start + limit - 1]')}"
            if step_n == 1:
                yield _format_dialect_tool_call(
                    mid,
                    "e1",
                    "fs_edit",
                    {"path": "pager.py", "edits": [{"start_anchor": anchor, "end_anchor": anchor, "new": "    return items[start : start + limit]"}]},
                    "Fix off-by-one slice.",
                )
                return
            if step_n == 2:
                yield _format_dialect_tool_call(
                    mid, "t1", "exec_cmd", {"command": f"{sys.executable} -m pytest -q tests/test_pager.py"}, "Verify slice tests."
                )
                return
            yield ProviderStreamChunk(content_delta=f"Pagination fix verified: {last_tool_out}", prompt_tokens=410, completion_tokens=14, finish_reason="stop")
            return

        if tid == "fix_04_stale_hash_recover":
            if step_n == 0:
                yield _format_dialect_tool_call(mid, "r1", "fs_read", {"path": "cache.py"}, "Read cache.py.")
                return
            if step_n == 1:
                # Intentional stale hash -> triggers reflection, then re-reads and succeeds
                yield _format_dialect_tool_call(
                    mid,
                    "e_stale",
                    "fs_edit",
                    {"path": "cache.py", "edits": [{"start_anchor": "1:ff", "end_anchor": "1:ff", "new": "DEFAULT_TTL = 60"}]},
                    "Attempt edit.",
                )
                return
            if step_n == 2:
                yield _format_dialect_tool_call(mid, "r2", "fs_read", {"path": "cache.py"}, "Re-read fresh anchors.")
                return
            if step_n == 3:
                anchor = f"1:{line_hash('DEFAULT_TTL = 30')}"
                yield _format_dialect_tool_call(
                    mid,
                    "e_ok",
                    "fs_edit",
                    {"path": "cache.py", "edits": [{"start_anchor": anchor, "end_anchor": anchor, "new": "DEFAULT_TTL = 60"}]},
                    "Patch with fresh anchor.",
                )
                return
            yield ProviderStreamChunk(content_delta="Updated DEFAULT_TTL to 60 cleanly.", prompt_tokens=400, completion_tokens=14, finish_reason="stop")
            return

        if tid == "fix_05_snapshot_rollback":
            if step_n == 0:
                yield _format_dialect_tool_call(mid, "r1", "fs_read", {"path": "flags.py"}, "Read flags.py.")
                return
            if step_n == 1:
                anchor = f"1:{line_hash('FEATURE_ENABLED = False')}"
                yield _format_dialect_tool_call(
                    mid,
                    "e1",
                    "fs_edit",
                    {"path": "flags.py", "edits": [{"start_anchor": anchor, "end_anchor": anchor, "new": "FEATURE_ENABLED = True"}]},
                    "Toggle flag.",
                )
                return
            yield ProviderStreamChunk(content_delta=f"Applied reversible edit ({last_tool_out}).", prompt_tokens=360, completion_tokens=14, finish_reason="stop")
            return

        # 3. Web Research (3 tasks)
        if tid in ("web_01_ddgs_flags", "web_02_docs_slice", "web_03_offline_block"):
            if step_n == 0:
                target = (
                    "https://www.uvicorn.org/settings/"
                    if tid == "web_02_docs_slice"
                    else "pytest stop after first failure flag"
                )
                yield _format_dialect_tool_call(mid, "w1", "web", {"target": target, "start_line": 1}, "Check web tool.")
                return
            yield ProviderStreamChunk(
                content_delta=f"Web lookup result: {last_tool_out}",
                prompt_tokens=340,
                completion_tokens=18,
                finish_reason="stop",
            )
            return

        # 4. Lossless Compression Recall (4 tasks)
        if tid.startswith("recall_"):
            archive_dir = f".harness/sessions/{self.session_id}/archive"
            if step_n == 0:
                pattern = {
                    "recall_01_port_var": "PRIMARY_REDIS_BIND 6399",
                    "recall_02_error_trace": "TokenDriftError JWT_CLOCK_SKEW_MS",
                    "recall_03_constraint": "X-Harnass-Signature-256",
                    "recall_04_checkpoint_subtask": "MIGRATION_BATCH_ID BATCH_2026_09",
                }[tid]
                yield _format_dialect_tool_call(
                    mid, "grep1", "fs_search", {"mode": "grep", "pattern": pattern, "path": archive_dir}, "Search FTS5 archives."
                )
                return
            if step_n == 1:
                chunk_path = archive_dir
                start_ln = 1
                for ln in last_tool_out.splitlines():
                    if ".md:" in ln and not ln.startswith("..."):
                        parts = ln.split(":", 2)
                        if len(parts) >= 2:
                            cname = parts[0].strip()
                            chunk_path = cname if cname.startswith("/") or cname.startswith(".harness") else f"{archive_dir}/{cname}"
                            try:
                                start_ln = max(1, int(parts[1].strip()) - 5)
                            except ValueError:
                                start_ln = 1
                            break
                yield _format_dialect_tool_call(
                    mid,
                    "read1",
                    "fs_read",
                    {"path": chunk_path, "start_line": start_ln, "end_line": start_ln + 50},
                    "Read bounded archive slice.",
                )
                return
            yield ProviderStreamChunk(
                content_delta=f"Recalled exact details cleanly:\n{last_tool_out}",
                prompt_tokens=450,
                completion_tokens=20,
                finish_reason="stop",
            )
            return

        # 5. Cross-Model Handoff (3 tasks)
        if tid.startswith("handoff_"):
            if mid == self.task.model_sequence[0]:
                # Model 1 attempts wrong fix/check and records real error in WORKLOG.md
                if step_n == 0:
                    yield _format_dialect_tool_call(
                        mid, "t_fail", "exec_cmd", {"command": f"{sys.executable} -m pytest -q tests/test_handoff.py"}, "Run failing test."
                    )
                    return
                yield ProviderStreamChunk(
                    content_delta="Model 1 captured failing assertion in tests/test_handoff.py.",
                    prompt_tokens=380,
                    completion_tokens=16,
                    finish_reason="stop",
                )
                return
            # Model 2 reads handoff diagnosis, edits cleanly, and verifies without repeating failing blind command first
            if step_n == 0:
                yield _format_dialect_tool_call(mid, "r_ho", "fs_read", {"path": "handoff_mod.py"}, "Inspect target after handoff.")
                return
            if step_n == 1:
                anchor = f"2:{line_hash('    return value + 0')}"
                yield _format_dialect_tool_call(
                    mid,
                    "e_ho",
                    "fs_edit",
                    {"path": "handoff_mod.py", "edits": [{"start_anchor": anchor, "end_anchor": anchor, "new": "    return value * 2"}]},
                    "Apply fix using prior diagnosis.",
                )
                return
            if step_n == 2:
                yield _format_dialect_tool_call(
                    mid, "t_pass", "exec_cmd", {"command": f"{sys.executable} -m pytest -q tests/test_handoff.py"}, "Verify fix passes."
                )
                return
            yield ProviderStreamChunk(
                content_delta=f"Cross-model handoff resolved cleanly ({last_tool_out}).",
                prompt_tokens=430,
                completion_tokens=16,
                finish_reason="stop",
            )
            return

        # 6. iGPU 25-turn Stress Run
        if tid == "igpu_01_25turn_flatness":
            self.turn_counter_ref[0] += 1
            tnum = self.turn_counter_ref[0]
            prompt_toks = estimate_messages_tokens(msgs, request.tools)
            # ~560 tokens per turn so real 10k rollover fires cleanly across 25 turns
            filler = " ".join(f"sym_{tnum}_{j}" for j in range(420))
            yield ProviderStreamChunk(
                content_delta=f"Turn {tnum} complete. Active telemetry ok. Context notes: {filler}",
                prompt_tokens=prompt_toks,
                completion_tokens=435,
                finish_reason="stop",
            )
            return

        yield ProviderStreamChunk(content_delta="done", prompt_tokens=300, completion_tokens=5, finish_reason="stop")


def _install_deterministic_web_stubs(ws_tools: Any) -> None:
    """Inject offline deterministic search_fn and fetch_fn onto WebTools without touching SSRF guards."""

    def _fake_search(query: str, max_results: int) -> list[dict[str, Any]]:
        return [
            {
                "title": "Pytest CLI Reference",
                "href": "https://docs.pytest.org/en/stable/reference/exit-codes.html",
                "body": "Use pytest -x (--exitfirst) to stop instantly after first failure.",
            }
        ]

    async def _fake_fetch(url: str) -> tuple[str, str]:
        return (
            "<!doctype html><html><body><main><h1>Uvicorn CLI</h1>"
            "<p>Pass <code>--reload</code> to enable auto-reload during local development.</p>"
            "<p>Use <code>--host 127.0.0.1 --port 8000</code> for localhost binding.</p>"
            "</main></body></html>",
            "text/html",
        )

    ws_tools.web_tools._search_fn = _fake_search
    ws_tools.web_tools._fetch_fn = _fake_fetch


def _seed_workspace_for_task(ws: Path, task: EvalTask) -> None:
    """Populate isolated task workspace cleanly."""
    if task.task_id == "nav_05_non_code_guard":
        (ws / "notes.md").write_text("# Notes\nJust planning notes.\n", encoding="utf-8")
        (ws / "config.json").write_text('{"env":"docs"}\n', encoding="utf-8")
        return

    (ws / "auth.py").write_text(
        '"""Authentication helpers and token validation utilities."""\n\n'
        + "".join(
            f"def _helper_auth_{i}(val: str) -> str:\n    return val.strip()\n\n"
            for i in range(1, 16)
        )
        + "def verify_token(token: str) -> bool:\n"
        + '    """Validate bearer token length and format."""\n'
        + "    return len(token.strip()) > 5\n",
        encoding="utf-8",
    )
    (ws / "service.py").write_text(
        '"""Service authorization facade coordinating token validation."""\n\n'
        "from auth import verify_token\n\n"
        + "".join(
            f"def _service_policy_{i}(role: str) -> bool:\n    return role != 'blocked_{i}'\n\n"
            for i in range(1, 16)
        )
        + "def authorize_request(token: str) -> str:\n"
        + '    """Authorize caller request using verify_token."""\n'
        + "    return 'ok' if verify_token(token) else 'deny'\n",
        encoding="utf-8",
    )
    (ws / "api.py").write_text(
        '"""HTTP API route dispatch handlers."""\n\n'
        "from service import authorize_request\n\n"
        + "".join(
            f"def _route_meta_{i}() -> str:\n    return 'v1_{i}'\n\n"
            for i in range(1, 12)
        )
        + "def handle_route(token: str) -> str:\n"
        + '    """Dispatch authenticated request to service layer."""\n'
        + "    return authorize_request(token)\n",
        encoding="utf-8",
    )
    (ws / "billing.py").write_text(
        "def compute_tax(amount: float) -> float:\n    return amount * 0.10\n",
        encoding="utf-8",
    )
    (ws / "calc.py").write_text(
        "def mul(a: int, b: int) -> int:\n    return a - b\n",
        encoding="utf-8",
    )
    (ws / "pager.py").write_text(
        "def paginate(items: list[int], start: int, limit: int) -> list[int]:\n"
        "    return items[start : start + limit - 1]\n",
        encoding="utf-8",
    )
    (ws / "cache.py").write_text("DEFAULT_TTL = 30\n", encoding="utf-8")
    (ws / "flags.py").write_text("FEATURE_ENABLED = False\n", encoding="utf-8")
    (ws / "handoff_mod.py").write_text(
        "def double_val(value: int) -> int:\n    return value + 0\n",
        encoding="utf-8",
    )
    (ws / "tests").mkdir(exist_ok=True)
    (ws / "tests" / "test_calc.py").write_text(
        "from calc import mul\ndef test_mul():\n    assert mul(3, 4) == 12\n",
        encoding="utf-8",
    )
    (ws / "tests" / "test_pager.py").write_text(
        "from pager import paginate\ndef test_page():\n    assert paginate([1, 2, 3, 4], 1, 2) == [2, 3]\n",
        encoding="utf-8",
    )
    (ws / "tests" / "test_handoff.py").write_text(
        "from handoff_mod import double_val\ndef test_double():\n    assert double_val(5) == 10\n",
        encoding="utf-8",
    )


async def _seed_long_history_and_compress(
    *,
    cfg: HarnessConfig,
    layout: WorkspaceLayout,
    store: SessionStore,
    session: SessionInfo,
    task_id: str,
) -> None:
    """Seed 18 realistic turns and archive turns 1-15 to FTS5 chunks."""
    paths = layout.session_paths(session.id)
    fact_map = {
        "recall_01_port_var": "Constraint: IMPORTANT set PRIMARY_REDIS_BIND='127.0.0.1' and REDIS_PORT=6399.",
        "recall_02_error_trace": "Error traceback: TokenDriftError raised when JWT_CLOCK_SKEW_MS > 5000.",
        "recall_03_constraint": "Constraint: MUST validate X-Harnass-Signature-256 HMAC header on webhooks.",
        "recall_04_checkpoint_subtask": "MIGRATION_BATCH_ID = 'BATCH_2026_09' completed in subtask 1.",
    }
    fact_line = fact_map[task_id]

    for turn_idx in range(1, 19):
        padding = "\n".join(
            f"- Log entry t{turn_idx}_line_{j}: verified module checksum and latency budget {j * 3}ms."
            for j in range(1, 14)
        )
        u_txt = (
            f"Turn {turn_idx}: {fact_line}\n{padding}"
            if turn_idx == 3
            else f"Turn {turn_idx}: routine step working on module {turn_idx}.\n{padding}"
        )
        a_txt = (
            f"Acknowledged turn {turn_idx}: recorded {fact_line}.\n{padding}"
            if turn_idx == 3
            else f"Completed turn {turn_idx} cleanly (`step_{turn_idx}`).\n{padding}"
        )
        for role, txt in (("user", u_txt), ("assistant", a_txt)):
            msg = ChatMessage(role=role, content=txt)  # type: ignore[arg-type]
            await store.append_message(session.id, msg, turn_idx)
            TranscriptLogger.append_message(paths.transcript_path, turn_idx, msg)

    archiver = ChunkArchiver(config=cfg, store=store)
    if task_id == "recall_04_checkpoint_subtask":
        await archiver.checkpoint(
            session=session,
            layout=layout,
            note="Subtask 1 done",
        )
    else:
        await archiver.compress_turns(
            session=session,
            layout=layout,
            force=True,
            keep_recent_turns=2,
        )


def _compute_raw_file_scan_tokens(ws: Path) -> int:
    """Baseline token count if an agent read all core source files directly without Graphify."""
    total = 0
    for name in ("auth.py", "service.py", "api.py", "billing.py", "calc.py", "pager.py", "cache.py", "flags.py"):
        fp = ws / name
        if fp.exists():
            total += estimate_tokens(fp.read_text(encoding="utf-8"))
    return max(total, 120)


async def _run_single_task(
    task: EvalTask,
    *,
    mode: EvalMode,
    provider: ProviderType,
    override_model: str | None,
    config: HarnessConfig,
    live_adapter: BaseProviderAdapter | None = None,
) -> EvalTaskResult:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix=f"harnass_eval_{task.task_id}_") as tmpdir:
        tmp_root = Path(tmpdir)
        ws = tmp_root / "workspace"
        ws.mkdir(parents=True, exist_ok=True)
        _seed_workspace_for_task(ws, task)

        cfg = config.model_copy(
            update={
                "workspace_root": ws,
                "global_config_dir": tmp_root / ".global",
                "web_enabled": task.web_enabled,
                "terminal_mode": TerminalMode.ADVANCED,
                "rollover_mode": RolloverMode.AUTO,
                "auto_index_graph": (task.task_id != "nav_05_non_code_guard"),
            }
        )
        layout = WorkspaceLayout(ws, cfg.global_config_dir)
        layout.ensure_initialized()
        store = SessionStore(layout.sessions_db_path)
        await store.initialize()

        model_0 = override_model or task.model_sequence[0]
        session = await store.create_session(
            workspace_root=ws,
            title=task.task_id,
            provider=provider,
            active_model_id=model_0,
            web_enabled=task.web_enabled,
            terminal_mode=TerminalMode.ADVANCED,
        )

        async def _eval_allow(req: PermissionPromptRequest) -> PermissionDecision:
            if req.action.value == "network" and not session.web_enabled:
                return PermissionDecision(
                    allowed=False,
                    scope=ApprovalScope.DENY,
                    reason="Web search disabled while offline.",
                )
            return PermissionDecision(
                allowed=True, scope=ApprovalScope.ONCE, reason="Eval harness auto-allow"
            )

        bundle = build_phase2_bundle(
            cfg,
            layout,
            store=store,
            approval_callback=_eval_allow,
            auto_allow_workspace_reads=True,
            auto_allow_workspace_edits=True,
        )
        await bundle.initialize()

        try:
            if cfg.auto_index_graph and task.category == EvalCategory.REPO_NAVIGATION:
                await bundle.graph_manager.ensure_graph(ws, force=True)

            if task.category == EvalCategory.COMPRESSION_RECALL:
                await _seed_long_history_and_compress(
                    cfg=cfg, layout=layout, store=store, session=session, task_id=task.task_id
                )

            turn_counter = [0]
            adapter = live_adapter
            if adapter is None:
                _install_deterministic_web_stubs(bundle.for_workspace(ws))
                adapter = _DeterministicSuiteAdapter(
                    task, ws, session.id, turn_counter_ref=turn_counter
                )

            loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)
            attach_phase2_tools(loop, lambda: session, bundle, store)

            steps = 0
            hot_peak = 0
            last_prompt = 0
            graph_toks = 0
            kv_warm_hits = 0
            kv_checks = 0
            edit_retries = 0
            rollovers = 0
            final_text = ""

            async def _exec_turn(prompt_text: str) -> None:
                nonlocal steps, hot_peak, last_prompt, graph_toks, kv_warm_hits, kv_checks, edit_retries, rollovers, final_text, session
                async for ev in loop.run_turn(session=session, user_text=prompt_text):
                    if ev.type == "tool_result":
                        steps += 1
                        used = tool_name(str(ev.data.get("tool_name")))
                        if used == "map":
                            graph_toks += estimate_tokens(str(ev.data.get("output") or ""))
                        if used == "edit" and not ev.data.get("ok"):
                            edit_retries += 1
                    elif ev.type == "telemetry":
                        hot = int(ev.data.get("hot_tokens_estimate") or 0)
                        ptok = int(ev.data.get("prompt_tokens") or 0)
                        hot_peak = max(hot_peak, hot)
                        if ptok > 0:
                            last_prompt = ptok
                        kv_checks += 1
                        if ev.data.get("kv_cache_status") == "Warm":
                            kv_warm_hits += 1
                    elif ev.type == "rollover" and ev.data.get("triggered"):
                        rollovers += 1
                    elif ev.type == "done":
                        final_text = str(ev.data.get("content", ""))
                refreshed = await store.get_session(session.id)
                if refreshed is not None:
                    session = refreshed

            if task.category == EvalCategory.IGPU_STRESS:
                for turn_i in range(1, 26):
                    await _exec_turn(f"Stress step {turn_i}: update tracker_{turn_i}")
                final_text = "completed 25 turns"
            elif task.category == EvalCategory.MODEL_HANDOFF:
                await _exec_turn("Attempt failing test first to diagnose root cause.")
                target_second = (
                    override_model
                    if override_model and override_model != task.model_sequence[0]
                    else task.model_sequence[1]
                )
                session = await store.update_session_settings(
                    session.id, active_model_id=target_second
                )
                await _exec_turn(task.prompt)
                final_text = final_text or "resolved"
            else:
                await _exec_turn(task.prompt)

            # Task-specific structural assertions
            failure_reason = ""
            if task.task_id == "nav_05_non_code_guard" and (ws / "graphify-out").exists():
                failure_reason = "graphify-out unexpectedly created in non-code folder"

            if task.task_id == "fix_05_snapshot_rollback":
                ws_tools = bundle.for_workspace(ws)
                snaps = ws_tools.snapshots.list_snapshots(session.id)
                if not snaps:
                    failure_reason = "No shadow snapshot recorded on fs_edit"
                else:
                    ws_tools.snapshots.restore_snapshot(session.id, snaps[0].step_id)
                    if "FEATURE_ENABLED = False" not in (ws / "flags.py").read_text(encoding="utf-8"):
                        failure_reason = "Snapshot restore did not revert flags.py"

            if hot_peak > task.max_hot_tokens:
                failure_reason = (
                    f"hot_tokens_peak={hot_peak} exceeded max_hot_tokens={task.max_hot_tokens}"
                )

            if task.category == EvalCategory.IGPU_STRESS and rollovers < 1:
                failure_reason = "Expected >= 1 rollover during 25-turn 10k stress run"

            if not failure_reason:
                lower_final = final_text.lower()
                missing = [sub for sub in task.expected_substrings if sub.lower() not in lower_final]
                if missing:
                    failure_reason = f"Missing expected substrings in answer: {missing}"

            raw_baseline = (
                _compute_raw_file_scan_tokens(ws)
                if task.category == EvalCategory.REPO_NAVIGATION and task.task_id != "nav_05_non_code_guard"
                else 0
            )
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return EvalTaskResult(
                task_id=task.task_id,
                category=task.category,
                title=task.title,
                passed=(failure_reason == ""),
                steps=steps,
                prompt_tokens_last=last_prompt,
                hot_tokens_peak=hot_peak,
                graph_result_tokens=graph_toks,
                raw_baseline_tokens=raw_baseline,
                kv_warm_hits=kv_warm_hits,
                kv_total_checks=kv_checks,
                edit_retries=edit_retries,
                rollovers_triggered=rollovers,
                elapsed_ms=elapsed_ms,
                final_answer_preview=final_text[:180],
                failure_reason=failure_reason,
            )
        finally:
            await bundle.close()
            await store.close()


async def run_eval_suite(
    *,
    mode: EvalMode = EvalMode.DETERMINISTIC,
    provider: ProviderType = ProviderType.LM_STUDIO,
    model_id: str = "google/gemma-4-26b-a4b-qat",
    categories: list[EvalCategory] | None = None,
    config: HarnessConfig | None = None,
) -> EvalSuiteReport:
    """Run all 21 (or filtered) Phase 6.1 tasks and return structured metrics."""
    cfg = config or HarnessConfig()
    tasks = get_tasks(categories)
    results: list[EvalTaskResult] = []
    override = model_id if mode == EvalMode.LIVE else None
    # One adapter for all tasks, so that the built-in engine loads the model only once
    live = create_provider_adapter(provider, cfg) if mode == EvalMode.LIVE else None
    try:
        for info in await live.list_models() if live else []:
            ModelDialectRegistry.enrich_loaded_model(info)  # remembers how much each model can think
        for t in tasks:
            results.append(
                await _run_single_task(
                    t,
                    mode=mode,
                    provider=provider,
                    override_model=override,
                    config=cfg,
                    live_adapter=live,
                )
            )
    finally:
        if live is not None:
            await live.close()

    passed = sum(1 for r in results if r.passed)
    nav_rows = [r for r in results if r.raw_baseline_tokens > 0 and r.graph_result_tokens > 0]
    if nav_rows:
        avg_graph_delta = sum(r.graph_result_tokens for r in nav_rows) / len(nav_rows)
        avg_raw = sum(r.raw_baseline_tokens for r in nav_rows) / len(nav_rows)
        saved_pct = round(max(0.0, (1.0 - (avg_graph_delta / max(1.0, avg_raw))) * 100.0), 1)
    else:
        saved_pct = 0.0

    fix_rows = [r for r in results if r.category == EvalCategory.SURGICAL_FIX]
    recall_rows = [r for r in results if r.category == EvalCategory.COMPRESSION_RECALL]
    handoff_rows = [r for r in results if r.category == EvalCategory.MODEL_HANDOFF]
    stress_rows = [r for r in results if r.category == EvalCategory.IGPU_STRESS]

    kv_hits = sum(r.kv_warm_hits for r in results)
    kv_total = sum(r.kv_total_checks for r in results)

    return EvalSuiteReport(
        mode=mode,
        provider=provider,
        primary_model=model_id,
        total_tasks=len(results),
        passed_tasks=passed,
        pass_rate=round(passed / max(1, len(results)), 4),
        graph_tokens_saved_pct=saved_pct,
        surgical_first_pass_rate=round(
            sum(1 for r in fix_rows if r.passed) / max(1, len(fix_rows)), 4
        ),
        recall_accuracy=round(
            sum(1 for r in recall_rows if r.passed) / max(1, len(recall_rows)), 4
        ),
        handoff_accuracy=round(
            sum(1 for r in handoff_rows if r.passed) / max(1, len(handoff_rows)), 4
        ),
        stress_max_hot_tokens=max((r.hot_tokens_peak for r in stress_rows), default=0),
        overall_kv_warm_rate=round(kv_hits / max(1, kv_total), 4),
        results=results,
    )


def format_markdown_report(
    suite: EvalSuiteReport,
    dialect: DialectComparisonReport | None = None,
    skills: SkillRouterBenchmarkReport | None = None,
    thresholds: ThresholdTuningReport | None = None,
) -> str:
    """Format a human-readable Phase 6 scorecard Markdown summary."""
    lines = [
        f"# harnassLLM Phase 6 Benchmark Report ({suite.mode.value})",
        "",
        f"- **Provider / Primary Model:** `{suite.provider.value}` / `{suite.primary_model}`",
        f"- **21-Task Pass Rate:** **{suite.passed_tasks}/{suite.total_tasks}** ({suite.pass_rate * 100:.1f}%)",
        f"- **Graphify Exploration Savings:** `{suite.graph_tokens_saved_pct:.1f}%` vs raw reads",
        f"- **Surgical Edit Pass Rate:** `{suite.surgical_first_pass_rate * 100:.1f}%`",
        f"- **Compression Recall Accuracy:** `{suite.recall_accuracy * 100:.1f}%`",
        f"- **Cross-Model Handoff Accuracy:** `{suite.handoff_accuracy * 100:.1f}%`",
        f"- **25-Turn Stress Peak Hot Tokens:** `{suite.stress_max_hot_tokens}` / `10,000`",
        f"- **KV Cache Warm Hit Rate:** `{suite.overall_kv_warm_rate * 100:.1f}%`",
        "",
        "## Task Results",
        "| Task | Category | Status | Steps | Hot Peak | Elapsed ms |",
        "|---|---|---|---:|---:|---:|",
    ]
    for r in suite.results:
        status = "PASS" if r.passed else f"FAIL ({r.failure_reason})"
        lines.append(
            f"| `{r.task_id}` | `{r.category.value}` | {status} | {r.steps} | {r.hot_tokens_peak} | {r.elapsed_ms:.1f} |"
        )

    if dialect is not None:
        lines.extend(
            [
                "",
                "## Phase 6.2 — OpenAI vs Anthropic Dialect Comparison",
                f"- **OpenAI `/v1/chat/completions` Pass Rate:** `{dialect.openai_pass_rate * 100:.1f}%`",
                f"- **Anthropic `/v1/messages` Pass Rate:** `{dialect.anthropic_pass_rate * 100:.1f}%`",
                f"- **Recommended Default:** `{dialect.recommended_default_endpoint}`",
            ]
        )

    if skills is not None:
        lines.extend(
            [
                "",
                "## Phase 6.2 — How Well Skills Are Chosen",
                f"- **Short messages:** {skills.accuracy:.0%} get the right skill",
                f"- **Long messages written by a model:** {skills.accuracy_by_model:.0%}",
                f"- **Everything a developer does, by topic:** {skills.accuracy_coverage:.0%}",
                f"- **Everyday messages in Chat:** {skills.accuracy_everyday:.0%}",
                f"- **Everyday messages in Chat:** {skills.accuracy_everyday:.0%}",
                f"- **Examples the app does not know:** {skills.accuracy_left_out:.0%}",
                f"- **Several tasks in one message, completely right:** {skills.accuracy_several:.0%}",
                f"- **Unusual messages, completely right:** {skills.accuracy_new:.0%}",
                f"- **Average size of a chosen skill:** {skills.avg_routed_skill_tokens} tokens",
                "- **Wrong choices:**",
                *(
                    f"  - {case.message[:90]!r}: {case.chosen or 'none'},"
                    f" right: {' or '.join(name or 'none' for name in case.right)}"
                    for case in skills.mismatches
                ),
            ]
        )

    if thresholds is not None:
        lines.extend(
            [
                "",
                "## Phase 6.2 — iGPU Rollover & Scratch Cap Sweep",
                "| Config | Soft Cap | Rollover Floor | Scratch Cap | Peak Hot | Rollovers | Prefill Est (s) |",
                "|---|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for c in thresholds.candidates:
            lines.append(
                f"| `{c.label}` | {c.soft_token_cap} | {c.rollover_floor_tokens} | {c.scratch_line_cap} | {c.peak_hot_tokens} | {c.rollovers_triggered} | {c.estimated_total_prefill_s:.2f} |"
            )

    return "\n".join(lines) + "\n"
