"""harnassLLM Phase 6 Automated Evaluation, Dialect Comparison & iGPU Tuning Suite."""

from evals.dialect_compare import (
    FIVE_USER_MODELS,
    DialectCaseResult,
    DialectComparisonReport,
    run_dialect_comparison,
)
from evals.runner import (
    EvalMode,
    EvalSuiteReport,
    EvalTaskResult,
    format_markdown_report,
    run_eval_suite,
)
from evals.suite import EVAL_TASKS, EvalCategory, EvalTask, get_tasks
from evals.tuning import (
    SkillRouterBenchmarkReport,
    ThresholdBenchmarkRow,
    ThresholdTuningReport,
    benchmark_igpu_thresholds,
    benchmark_skill_router,
)

__all__ = [
    "DialectCaseResult",
    "DialectComparisonReport",
    "EVAL_TASKS",
    "EvalCategory",
    "EvalMode",
    "EvalSuiteReport",
    "EvalTask",
    "EvalTaskResult",
    "FIVE_USER_MODELS",
    "SkillRouterBenchmarkReport",
    "ThresholdBenchmarkRow",
    "ThresholdTuningReport",
    "benchmark_igpu_thresholds",
    "benchmark_skill_router",
    "format_markdown_report",
    "get_tasks",
    "run_dialect_comparison",
    "run_eval_suite",
]
