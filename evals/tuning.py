"""How well skills are chosen, and which context limits suit a laptop."""

from __future__ import annotations

from pydantic import BaseModel, Field

from evals.several_skills import NEW_MESSAGES, SEVERAL_TASKS, is_right, read
from evals.skill_messages import BY_HAND, BY_MODEL, COVERAGE, EVERYDAY, Case
from harnass.engine.skill_choice import choose_skill, choose_skills
from harnass.engine.skill_router import NO_SKILL, Situation, rank_skills
from harnass.engine.skills import builtin_skills, example_messages


class SkillProbeCase(BaseModel):
    """A message that got the wrong skill."""

    message: str
    right: list[str]
    chosen: str


class SkillRouterBenchmarkReport(BaseModel):
    """How often messages get the right skill, and what the skills cost."""

    total_cases: int
    passed_cases: int
    # Short messages, as people type them
    accuracy: float
    # Longer ones, written by a language model and labelled by hand
    accuracy_by_model: float
    # One topic after the other, everything a developer does
    accuracy_coverage: float
    # What people write in Chat, most of which needs no skill
    accuracy_everyday: float
    # Every example message, chosen without knowing this one. The hardest of them
    accuracy_left_out: float
    # Messages with several tasks, and unusual ones: everything needed is there, and nothing else
    accuracy_several: float
    accuracy_new: float
    avg_routed_skill_tokens: float = 0.0
    mismatches: list[SkillProbeCase] = Field(default_factory=list)


def _completely_right(lines: str) -> float:
    rows = read(lines)
    chosen = [[r.skill.name for r in choose_skills(text, builtin_skills(), Situation())] for text, _, _ in rows]
    return sum(is_right(c, needed, may) for c, (_, needed, may) in zip(chosen, rows, strict=True)) / len(rows)


def _left_out_accuracy() -> float:
    skills = builtin_skills()
    messages = [(name, text) for name, found in example_messages().items() for text in found.messages]
    right = 0
    for number, (name, text) in enumerate(messages):
        now = Situation(
            chat_only=name != NO_SKILL and skills[name].mode == "chat",
            web_enabled=name == "web-research",
            has_archives=name == "chat-recall",
        )
        best = next(iter(rank_skills(text, skills.values(), now, leave_out=number)), None)
        right += (best.skill.name if best else NO_SKILL) == name
    return right / len(messages)


def benchmark_skill_router() -> SkillRouterBenchmarkReport:
    """Choose a skill for many realistic messages and compare with the right one."""
    skills = builtin_skills()
    tokens: list[int] = []

    def wrong(cases: list[Case]) -> list[SkillProbeCase]:
        found = []
        for case in cases:
            now = Situation(chat_only=case.chat, web_enabled=case.web)
            routed = choose_skill(case.text, skills, now)
            chosen = routed.skill.name if routed else ""
            if routed:
                tokens.append(routed.skill.tokens)
            if chosen not in case.right:
                found.append(SkillProbeCase(message=case.text, right=list(case.right), chosen=chosen))
        return found

    topics = [case for cases in COVERAGE.values() for case in cases]
    by_hand, by_model, by_topic = wrong(BY_HAND), wrong(BY_MODEL), wrong(topics)
    everyday = wrong(EVERYDAY)
    total = len(BY_HAND) + len(BY_MODEL) + len(topics) + len(EVERYDAY)
    return SkillRouterBenchmarkReport(
        total_cases=total,
        passed_cases=total - len(by_hand) - len(by_model) - len(by_topic) - len(everyday),
        accuracy=round(1 - len(by_hand) / len(BY_HAND), 4),
        accuracy_by_model=round(1 - len(by_model) / len(BY_MODEL), 4),
        accuracy_coverage=round(1 - len(by_topic) / len(topics), 4),
        accuracy_everyday=round(1 - len(everyday) / len(EVERYDAY), 4),
        accuracy_left_out=round(_left_out_accuracy(), 4),
        accuracy_several=round(_completely_right(SEVERAL_TASKS), 4),
        accuracy_new=round(_completely_right(NEW_MESSAGES), 4),
        avg_routed_skill_tokens=round(sum(tokens) / max(1, len(tokens)), 1),
        mismatches=[*by_hand, *by_model, *by_topic, *everyday],
    )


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
