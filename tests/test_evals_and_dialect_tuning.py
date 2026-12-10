"""Tests for Phase 6 21-task eval suite, OpenAI vs Anthropic dialect comparison, and tuning."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from evals import (
    EVAL_TASKS,
    FIVE_USER_MODELS,
    EvalMode,
    benchmark_igpu_thresholds,
    benchmark_skill_router,
    format_markdown_report,
    run_dialect_comparison,
    run_eval_suite,
)
from harnass.config import HarnessConfig
from harnass.engine.parser import parse_model_output
from harnass.models import ModelDialect
from harnass.providers._streaming import build_anthropic_payload
from harnass.providers.base import ProviderRequest


async def test_phase6_21_task_eval_suite_deterministic(tmp_path: Path) -> None:
    assert len(EVAL_TASKS) == 21
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global")
    report = await run_eval_suite(mode=EvalMode.DETERMINISTIC, config=cfg)

    failures = [f"{r.task_id}: {r.failure_reason}" for r in report.results if not r.passed]
    assert failures == [], f"Eval failures: {failures}"
    assert report.total_tasks == 21
    assert report.passed_tasks == 21
    assert report.pass_rate == 1.0
    assert report.graph_tokens_saved_pct >= 50.0
    assert report.surgical_first_pass_rate == 1.0
    assert report.recall_accuracy == 1.0
    assert report.handoff_accuracy == 1.0
    assert report.stress_max_hot_tokens <= 10_000
    assert report.overall_kv_warm_rate >= 0.70
    stress_row = next(r for r in report.results if r.task_id == "igpu_01_25turn_flatness")
    assert stress_row.kv_warm_hits / stress_row.kv_total_checks >= 0.80


async def test_phase6_dialect_compare_and_parser_fixes() -> None:
    # 1. Anthropic payload batches parallel `role: "tool"` turns into one user turn
    req = ProviderRequest(
        model_id="google/gemma-4-26b-a4b-qat",
        messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "read 2 files"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "c1", "function": {"name": "fs_read", "arguments": '{"path":"a.py"}'}},
                    {"id": "c2", "function": {"name": "fs_read", "arguments": '{"path":"b.py"}'}},
                ],
            },
            {"role": "tool", "tool_call_id": "c1", "name": "fs_read", "content": "a"},
            {"role": "tool", "tool_call_id": "c2", "name": "fs_read", "content": "b"},
        ],
    )
    ant = build_anthropic_payload(req)
    assert [m["role"] for m in ant["messages"]] == ["user", "assistant", "user"]
    assert len(ant["messages"][-1]["content"]) == 2

    # 2. Gemma 4 `<|"|>` special tokens & Qwen `<function=><parameter=>` XML recovery
    gemma_parsed = parse_model_output(
        '<|tool_call>call:fs_read{path: <|"|>src/app.py<|"|>, start_line: 10}<tool_call|>',
        dialect=ModelDialect.GEMMA4,
    )
    assert gemma_parsed.tool_calls[0].name == "fs_read"
    assert gemma_parsed.tool_calls[0].arguments == {"path": "src/app.py", "start_line": 10}

    qwen_xml = parse_model_output(
        "<tool_call><function=fs_read><parameter=path>src/api.py</parameter>"
        "<parameter=line_cap>40</parameter></function></tool_call>",
        dialect=ModelDialect.QWEN4_HYBRID,
    )
    assert qwen_xml.tool_calls[0].name == "fs_read"
    assert qwen_xml.tool_calls[0].arguments == {"path": "src/api.py", "line_cap": 40}

    # 3. Full OpenAI vs Anthropic comparison across all 5 MoE models
    comp = await run_dialect_comparison(mode="deterministic")
    assert comp.models_tested == list(FIVE_USER_MODELS)
    assert comp.openai_pass_rate == 1.0
    assert comp.anthropic_pass_rate == 1.0
    assert all(c.parallel_batch_valid for c in comp.cases)


def test_phase6_skill_router_precision_and_igpu_threshold_tuning(tmp_path: Path) -> None:
    skill_rep = benchmark_skill_router(tmp_path)
    assert skill_rep.mismatches == []
    assert skill_rep.accuracy == 1.0
    assert skill_rep.static_prompt_tokens == 0
    assert skill_rep.avg_routed_skill_tokens <= 120

    thresh_rep = benchmark_igpu_thresholds()
    assert thresh_rep.recommended.soft_token_cap == 10_000
    assert thresh_rep.recommended.rollover_floor_tokens == 2_800
    assert thresh_rep.recommended.scratch_line_cap == 100
    assert thresh_rep.recommended.peak_hot_tokens <= 10_000
    cliff = next(r for r in thresh_rep.candidates if r.label == "uncompressed_baseline_cliff")
    assert thresh_rep.recommended.estimated_total_prefill_s < cliff.estimated_total_prefill_s


async def test_cli_eval_deterministic_writes_json_and_md(tmp_path: Path) -> None:
    out_json = tmp_path / "reports" / "eval.json"
    out_md = tmp_path / "reports" / "eval.md"
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "harnass.cli",
        "eval",
        "--mode",
        "deterministic",
        "--dialect-compare",
        "--tune",
        "--out-json",
        str(out_json),
        "--out-md",
        str(out_md),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, "HOME": str(tmp_path)},
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60.0)
    assert proc.returncode == 0, stderr.decode("utf-8", errors="replace")
    assert "21/21" in stdout.decode("utf-8", errors="replace")
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["suite"]["passed_tasks"] == 21
    assert data["dialect_compare"]["openai_pass_rate"] == 1.0
    assert data["skill_router"]["accuracy"] == 1.0
    assert "Phase 6.2" in out_md.read_text(encoding="utf-8")
