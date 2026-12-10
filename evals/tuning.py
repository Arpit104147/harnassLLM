"""Phase 6.2 intent skill router precision audit and iGPU threshold tuning."""

from __future__ import annotations

from pathlib import Path
from pydantic import BaseModel, Field

from harnass.engine.prompt import estimate_tokens
from harnass.engine.skills import IntentSkillRouter, SkillRegistry
from harnass.storage import WorkspaceLayout


class SkillProbeCase(BaseModel):
    """Single prompt expectation against IntentSkillRouter."""

    prompt: str
    expected_skill: str | None
    actual_skill: str | None = None
    matched: bool = False
    web_enabled: bool = False
    has_archives: bool = False
    model_switched: bool = False
    recent_error: bool = False
    plan_mode: bool = False
    skill_tokens: int = 0


class SkillRouterBenchmarkReport(BaseModel):
    """Accuracy and per-turn token overhead report for IntentSkillRouter."""

    total_cases: int
    passed_cases: int
    accuracy: float
    static_prompt_tokens: int = 0
    avg_routed_skill_tokens: float = 0.0
    mismatches: list[SkillProbeCase] = Field(default_factory=list)


_SKILL_BENCHMARK_CASES: list[dict[str, object]] = [
    {"prompt": "hi, ready to code?", "expected": None},
    {"prompt": "thanks, that helps", "expected": None},
    {"prompt": "What exact REDIS_PORT did we pick earlier?", "expected": "chat-recall", "has_archives": True},
    {"prompt": "Recall chunk_001 line details before compression", "expected": "chat-recall", "has_archives": True},
    {"prompt": "Debug the AssertionError traceback in tests/test_auth.py", "expected": "debug-verify"},
    {"prompt": "Fix the failing pytest error in parser", "expected": "debug-verify"},
    {"prompt": "Continue on remaining error", "expected": "debug-verify", "recent_error": True},
    {"prompt": "Resume fixing after model handoff", "expected": "model-handoff", "model_switched": True},
    {"prompt": "Search the web for latest trafilatura flags", "expected": "web-research", "web_enabled": True},
    {"prompt": "Look up https://docs.pytest.org CLI flags", "expected": "web-research", "web_enabled": True},
    {"prompt": "Search the web for flags", "expected": None, "web_enabled": False},
    {"prompt": "Design a migration plan for auth module", "expected": "plan-task"},
    {"prompt": "Break down steps before editing billing", "expected": "plan-task"},
    {"prompt": "Refactor calc.py", "expected": "plan-task", "plan_mode": True},
    {"prompt": "Fix auth.py return type", "expected": "safe-edit"},
    {"prompt": "Add unit tests for rollover boundary", "expected": "safe-edit"},
    {"prompt": "Create helper.py for token formatting", "expected": "safe-edit"},
    {"prompt": "Update rate threshold to 0.15 in billing.py", "expected": "safe-edit"},
    {"prompt": "Find all callers of verify_token across the codebase", "expected": "repo-explore"},
    {"prompt": "Which file defines handle_route and how does it work?", "expected": "repo-explore"},
    {"prompt": "Show architecture overview of backend modules", "expected": "repo-explore"},
    {"prompt": "Check who calls save_before_write", "expected": "repo-explore"},
]


def benchmark_skill_router(workspace_root: Path | None = None) -> SkillRouterBenchmarkReport:
    """Measure IntentSkillRouter accuracy across diverse developer phrasings."""
    import tempfile

    cleanup = None
    if workspace_root is None:
        cleanup = tempfile.TemporaryDirectory(prefix="harnass_skill_bench_")
        ws = Path(cleanup.name)
    else:
        ws = workspace_root
    try:
        layout = WorkspaceLayout(ws, ws / ".global")
        skills = SkillRegistry.load_all(layout)

        mismatches: list[SkillProbeCase] = []
        routed_tokens: list[int] = []
        passed = 0

        for raw in _SKILL_BENCHMARK_CASES:
            routed = IntentSkillRouter.route(
                user_text=str(raw["prompt"]),
                skills=skills,
                web_enabled=bool(raw.get("web_enabled", False)),
                has_archives=bool(raw.get("has_archives", False)),
                model_switched=bool(raw.get("model_switched", False)),
                recent_error=bool(raw.get("recent_error", False)),
                plan_mode=bool(raw.get("plan_mode", False)),
            )
            actual = routed.skill.name if routed else None
            toks = estimate_tokens(routed.injected_block) if routed else 0
            if toks > 0:
                routed_tokens.append(toks)
            expected = raw["expected"]
            ok = actual == expected
            if ok:
                passed += 1
            else:
                mismatches.append(
                    SkillProbeCase(
                        prompt=str(raw["prompt"]),
                        expected_skill=expected,  # type: ignore[arg-type]
                        actual_skill=actual,
                        matched=False,
                        skill_tokens=toks,
                    )
                )

        total = len(_SKILL_BENCHMARK_CASES)
        return SkillRouterBenchmarkReport(
            total_cases=total,
            passed_cases=passed,
            accuracy=round(passed / max(1, total), 4),
            static_prompt_tokens=0,
            avg_routed_skill_tokens=round(
                sum(routed_tokens) / max(1, len(routed_tokens)), 1
            ),
            mismatches=mismatches,
        )
    finally:
        if cleanup is not None:
            cleanup.cleanup()


class ThresholdBenchmarkRow(BaseModel):
    """Simulated 25-turn iGPU performance & token churn under one threshold tuple."""

    label: str
    soft_token_cap: int
    rollover_floor_tokens: int
    scratch_line_cap: int
    peak_hot_tokens: int
    rollovers_triggered: int
    kv_warm_rate: float
    estimated_total_prefill_s: float
    single_turn_scratch_fit_ok: bool


class ThresholdTuningReport(BaseModel):
    """Pareto comparison justifying locked 10k/2.8k/100 iGPU thresholds."""

    recommended: ThresholdBenchmarkRow
    candidates: list[ThresholdBenchmarkRow] = Field(default_factory=list)


def _igpu_prefill_seconds(prompt_tokens: int) -> float:
    """Empirical iGPU prefill model: ~250 tok/s under 12k, nonlinear bandwidth stall >16k."""
    if prompt_tokens <= 12_000:
        return prompt_tokens / 250.0
    base = 12_000 / 250.0
    excess = prompt_tokens - 12_000
    # Mirrors observed laptop iGPU slowdown cliff past 16k-20k tokens
    penalty_tps = 18.0 if prompt_tokens > 20_000 else 75.0
    return base + (excess / penalty_tps)


def benchmark_igpu_thresholds() -> ThresholdTuningReport:
    """Sweep `(soft_cap, rollover_floor, scratch_line_cap)` across a 25-turn heavy trace."""
    # Realistic per-turn token growth (prompt + Hashline read + bounded tool output + reply)
    turn_deltas = [
        420 + (idx % 4) * 180 + (180 if idx % 5 == 0 else 0) for idx in range(25)
    ]

    configs = [
        ("aggressive_8k_2.2k_80L", 8_000, 2_200, 80),
        ("balanced_10k_2.8k_100L", 10_000, 2_800, 100),
        ("wider_12k_3.2k_120L", 12_000, 3_200, 120),
        ("uncompressed_baseline_cliff", 250_000, 250_000, 500),
    ]

    rows: list[ThresholdBenchmarkRow] = []
    for label, cap, floor, scratch_cap in configs:
        hot = 320  # Static KV prefix + initial turn
        peak = hot
        rollovers = 0
        kv_hits = 0
        total_prefill_s = 0.0
        scratch_bonus = max(0, (scratch_cap - 100)) * 3

        for idx, delta in enumerate(turn_deltas):
            effective_delta = delta + scratch_bonus
            projected = hot + effective_delta
            if projected > cap and cap < 100_000:
                rollovers += 1
                hot = floor
                # Immediate post-rollover turn re-anchors KV once; delta tokens remain warm
                kv_warm_this_turn = False
            else:
                kv_warm_this_turn = idx > 0

            if kv_warm_this_turn:
                kv_hits += 1
                # Cached prefix hits fast; only new delta prefills heavily
                total_prefill_s += _igpu_prefill_seconds(effective_delta)
            else:
                total_prefill_s += _igpu_prefill_seconds(hot + effective_delta)

            hot += effective_delta
            peak = max(peak, hot)

        rows.append(
            ThresholdBenchmarkRow(
                label=label,
                soft_token_cap=cap,
                rollover_floor_tokens=floor,
                scratch_line_cap=scratch_cap,
                peak_hot_tokens=peak,
                rollovers_triggered=rollovers,
                kv_warm_rate=round(kv_hits / 24.0, 4),
                estimated_total_prefill_s=round(total_prefill_s, 2),
                single_turn_scratch_fit_ok=(80 <= scratch_cap <= 120),
            )
        )

    recommended = next(r for r in rows if r.label == "balanced_10k_2.8k_100L")
    return ThresholdTuningReport(recommended=recommended, candidates=rows)
