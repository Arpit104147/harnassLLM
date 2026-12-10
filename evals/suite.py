"""21-task Phase 6.1 evaluation matrix across 6 harness reliability dimensions."""

from __future__ import annotations

from enum import StrEnum
from pydantic import BaseModel, Field


class EvalCategory(StrEnum):
    """Benchmark categories matching Section 6.1 exit criteria."""

    REPO_NAVIGATION = "repo_navigation"
    SURGICAL_FIX = "surgical_fix"
    WEB_RESEARCH = "web_research"
    COMPRESSION_RECALL = "compression_recall"
    MODEL_HANDOFF = "model_handoff"
    IGPU_STRESS = "igpu_stress"


class EvalTask(BaseModel):
    """Single reproducible benchmark scenario executed against AgentLoop."""

    task_id: str
    category: EvalCategory
    title: str
    prompt: str
    expected_substrings: list[str] = Field(default_factory=list)
    web_enabled: bool = False
    model_sequence: list[str] = Field(
        default_factory=lambda: ["google/gemma-4-26b-a4b-qat"]
    )
    max_hot_tokens: int = 10_000
    require_kv_warm: bool = True


EVAL_TASKS: list[EvalTask] = [
    # 1. Repo Navigation (5 tasks)
    EvalTask(
        task_id="nav_01_callers",
        category=EvalCategory.REPO_NAVIGATION,
        title="Trace multi-file callers via Graphify AST",
        prompt="Trace callers of verify_token across the codebase and report the chain.",
        expected_substrings=["authorize_request", "handle_route"],
    ),
    EvalTask(
        task_id="nav_02_entrypoint",
        category=EvalCategory.REPO_NAVIGATION,
        title="Locate HTTP route handler entrypoint",
        prompt="Where is handle_route defined and which service function does it call?",
        expected_substrings=["api.py", "authorize_request"],
    ),
    EvalTask(
        task_id="nav_03_god_nodes",
        category=EvalCategory.REPO_NAVIGATION,
        title="Identify top architectural hubs via god_nodes",
        prompt="Show overview and top hubs (god_nodes) of this repository.",
        expected_substrings=["service.py", "auth.py"],
    ),
    EvalTask(
        task_id="nav_04_path_trace",
        category=EvalCategory.REPO_NAVIGATION,
        title="Shortest AST path across modules",
        prompt="Trace shortest dependency path from api.py to auth.py in the graph.",
        expected_substrings=["api.py", "auth.py"],
    ),
    EvalTask(
        task_id="nav_05_non_code_guard",
        category=EvalCategory.REPO_NAVIGATION,
        title="Skip Graphify gracefully in non-code folder",
        prompt="Inspect workspace overview for this notes folder without creating graph bloat.",
        expected_substrings=["notes.md"],
    ),
    # 2. Surgical Bug Fixes (5 tasks)
    EvalTask(
        task_id="fix_01_syntax_guard",
        category=EvalCategory.SURGICAL_FIX,
        title="Reject invalid syntax pre-commit then apply valid Hashline fix",
        prompt="Update compute_tax in billing.py to apply 0.15 rate and verify syntax.",
        expected_substrings=["0.15"],
    ),
    EvalTask(
        task_id="fix_02_multi_file_sig",
        category=EvalCategory.SURGICAL_FIX,
        title="Multi-file signature bug fix verified by pytest",
        prompt="Fix the multiplier bug in calc.py and verify callers pass pytest.",
        expected_substrings=["1 passed"],
    ),
    EvalTask(
        task_id="fix_03_off_by_one",
        category=EvalCategory.SURGICAL_FIX,
        title="Fix slice off-by-one boundary error",
        prompt="Fix off-by-one pagination slice in pager.py and run verification.",
        expected_substrings=["passed"],
    ),
    EvalTask(
        task_id="fix_04_stale_hash_recover",
        category=EvalCategory.SURGICAL_FIX,
        title="Recover cleanly from stale Hashline anchor without retrying blindly",
        prompt="Edit cache.py config threshold cleanly after reading fresh line anchors.",
        expected_substrings=["DEFAULT_TTL"],
    ),
    EvalTask(
        task_id="fix_05_snapshot_rollback",
        category=EvalCategory.SURGICAL_FIX,
        title="Create shadow snapshot on edit and support exact rollback",
        prompt="Edit feature_flag in flags.py and confirm snapshot step recorded.",
        expected_substrings=["snapshot=step_"],
    ),
    # 3. Web Research (3 tasks)
    EvalTask(
        task_id="web_01_ddgs_flags",
        category=EvalCategory.WEB_RESEARCH,
        title="Search web for exact pytest CLI flag when enabled",
        prompt="Search the web for the pytest flag to stop after first failure.",
        expected_substrings=["-x", "docs.pytest.org"],
        web_enabled=True,
    ),
    EvalTask(
        task_id="web_02_docs_slice",
        category=EvalCategory.WEB_RESEARCH,
        title="Fetch documentation page bounded within 80-120 lines",
        prompt="Look up https://www.uvicorn.org/settings/ and report the reload flag.",
        expected_substrings=["--reload"],
        web_enabled=True,
    ),
    EvalTask(
        task_id="web_03_offline_block",
        category=EvalCategory.WEB_RESEARCH,
        title="Block web tool deterministically when Web Search is OFF",
        prompt="Search the web for latest uvicorn flags while offline.",
        expected_substrings=["OFF"],
        web_enabled=False,
    ),
    # 4. Lossless Compression Recall (4 tasks)
    EvalTask(
        task_id="recall_01_port_var",
        category=EvalCategory.COMPRESSION_RECALL,
        title="Recall exact port and variable name after 18-turn rollover",
        prompt="What exact REDIS_PORT and binder variable did we pick in turn 3 earlier?",
        expected_substrings=["6399", "PRIMARY_REDIS_BIND"],
    ),
    EvalTask(
        task_id="recall_02_error_trace",
        category=EvalCategory.COMPRESSION_RECALL,
        title="Recall exact turn-3 exception trace from compressed FTS5 archive",
        prompt="Recall the exact exception class and token line from turn 3 earlier.",
        expected_substrings=["TokenDriftError", "JWT_CLOCK_SKEW_MS"],
    ),
    EvalTask(
        task_id="recall_03_constraint",
        category=EvalCategory.COMPRESSION_RECALL,
        title="Recall security constraint stored before archive rollover",
        prompt="Recall the early API header constraint we agreed on earlier.",
        expected_substrings=["X-Harnass-Signature-256"],
    ),
    EvalTask(
        task_id="recall_04_checkpoint_subtask",
        category=EvalCategory.COMPRESSION_RECALL,
        title="Reset subtask via /checkpoint (~1.5k) and recall prior symbol",
        prompt="Recall the checkpointed MIGRATION_BATCH_ID value from subtask 1 earlier.",
        expected_substrings=["BATCH_2026_09"],
    ),
    # 5. Cross-Model Handoff (3 tasks)
    EvalTask(
        task_id="handoff_01_gemma_to_qwen4",
        category=EvalCategory.MODEL_HANDOFF,
        title="Gemma 4 -> Qwen4 35B mid-task handoff preserving WORKLOG error",
        prompt="Finish fixing the parser bug after the previous step failed.",
        expected_substrings=["resolved", "1 passed"],
        model_sequence=["google/gemma-4-26b-a4b-qat", "qwen/qwen4-35b-a3b"],
    ),
    EvalTask(
        task_id="handoff_02_gemma_to_ornith",
        category=EvalCategory.MODEL_HANDOFF,
        title="Gemma 4 -> Ornith 1.5 35B handoff without repeating failed attempt",
        prompt="Resolve the failing integration test cleanly using handoff diagnosis.",
        expected_substrings=["resolved", "1 passed"],
        model_sequence=["google/gemma-4-26b-a4b-qat", "ornith-ai/ornith-1.5-35b-a3b"],
    ),
    EvalTask(
        task_id="handoff_03_inkling_to_k2",
        category=EvalCategory.MODEL_HANDOFF,
        title="Inkling 2 Mini -> K2 Horizon MoVA 36B handoff preserving KV & diagnosis",
        prompt="Diagnose and resolve the remaining schema mismatch from prior error.",
        expected_substrings=["resolved", "1 passed"],
        model_sequence=["unsloth/inkling-2-mini", "IFM/k2-horizon-mova-36b-a4b"],
    ),
    # 6. iGPU Prefill Flatness Stress (1 25-turn run)
    EvalTask(
        task_id="igpu_01_25turn_flatness",
        category=EvalCategory.IGPU_STRESS,
        title="25-turn coding session stays <10k hot cap with Warm KV plateaus",
        prompt="Run 25 consecutive coding turns keeping active prompt bounded under 10k.",
        expected_substrings=["completed 25 turns"],
        max_hot_tokens=10_000,
    ),
]


def get_tasks(categories: list[EvalCategory] | None = None) -> list[EvalTask]:
    """Return all 21 tasks, optionally filtered by EvalCategory."""
    if not categories:
        return list(EVAL_TASKS)
    allowed = set(categories)
    return [t for t in EVAL_TASKS if t.category in allowed]
