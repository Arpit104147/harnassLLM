"""Secret redaction, per-step disk worklog (WORKLOG.md / HANDOFF.md), and iGPU preflight."""

from __future__ import annotations

import re
from pathlib import Path

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.dialects import ModelDialectRegistry
from harnass.models import LoadedModelInfo, PreflightReport, StepRecord
from harnass.providers.base import BaseProviderAdapter, ProviderError


_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
            re.DOTALL,
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r"\bsk-(?:unsloth|proj|live|test|ant|or)?-?[A-Za-z0-9_\-]{12,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{12,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-+/=]{12,}"), r"\1[REDACTED_TOKEN]"),
    (
        re.compile(
            r"(?im)\b([A-Z0-9_]*(?:API_KEY|SECRET|PASSWORD|TOKEN|PRIVATE_KEY)\s*=\s*)([^\s'\"`]+|'[^']*'|\"[^\"]*\")"
        ),
        r"\1[REDACTED]",
    ),
)


class SecretScrubber:
    """Deterministic zero-token regex scrubber protecting logs and prompts."""

    @staticmethod
    def scrub(text: str | None) -> str:
        """Replace recognized secrets/credentials in text with safe placeholders."""
        if not text:
            return ""
        cleaned = text
        for pattern, repl in _SECRET_PATTERNS:
            cleaned = pattern.sub(repl, cleaned)
        return cleaned


class WorklogManager:
    """Maintains disk-only per-step `WORKLOG.md` and rolling `HANDOFF.md` (<2 ms)."""

    @staticmethod
    def append_step(
        worklog_path: Path,
        handoff_path: Path,
        step: StepRecord,
        recent_steps: list[StepRecord] | None = None,
    ) -> None:
        """Scrub and append one step entry to `WORKLOG.md` and refresh `HANDOFF.md`."""
        intent = SecretScrubber.scrub(step.intent).replace("\n", " ").strip()
        target = SecretScrubber.scrub(step.target).strip()
        diag = (
            SecretScrubber.scrub(step.mistake_diagnosis).replace("\n", " ").strip()
            if step.mistake_diagnosis
            else None
        )
        err = SecretScrubber.scrub(step.error_snippet).strip() if step.error_snippet else None

        lines = [
            f"### Step {step.step_number} | {step.timestamp} | Model: `{step.model_id}`",
            f"- **Intent:** {intent or 'N/A'}",
            f"- **Action:** `{step.action}` -> `{target}`",
            f"- **Status:** `{step.status}`",
        ]
        if diag:
            lines.append(f"- **Mistake / Diagnosis:** {diag}")
        if err:
            lines.append("- **Error Captured:**")
            lines.append("```text")
            lines.append(err[:800])
            lines.append("```")
        if step.scratch_log_path:
            lines.append(f"- **Full Log:** `{step.scratch_log_path}`")
        lines.append("")

        worklog_path.parent.mkdir(parents=True, exist_ok=True)
        with worklog_path.open("a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        # Update rolling HANDOFF.md deterministically on disk
        history = recent_steps if recent_steps is not None else [step]
        if not history or history[-1].step_number != step.step_number:
            history = [*history, step]
        tail = history[-10:]
        unresolved = [s for s in tail if s.status in ("ERROR", "BLOCKED", "ABORTED")]

        handoff_lines = [
            "# Workspace Model Handoff",
            "",
            f"- **Last Active Model:** `{step.model_id}`",
            f"- **Last Step:** `Step {step.step_number}` (`{step.status}`) at `{step.timestamp}`",
            f"- **Session Worklog:** `{worklog_path}`",
            "",
            "## Recent Steps",
        ]
        for s in tail:
            s_intent = SecretScrubber.scrub(s.intent).replace("\n", " ")[:120]
            s_diag = (
                f" | Mistake: {SecretScrubber.scrub(s.mistake_diagnosis)[:120]}"
                if s.mistake_diagnosis
                else ""
            )
            handoff_lines.append(
                f"- **Step {s.step_number}** [`{s.model_id}`] `{s.status}`: "
                f"`{s.action}` `{SecretScrubber.scrub(s.target)}` — {s_intent}{s_diag}"
            )

        if unresolved:
            handoff_lines.extend(["", "## Unresolved Errors / Blockers"])
            for u in unresolved[-3:]:
                snippet = SecretScrubber.scrub(u.error_snippet or "").splitlines()
                first_err = snippet[0][:180] if snippet else "See WORKLOG.md"
                handoff_lines.append(
                    f"- Step {u.step_number} (`{u.action}`): `{first_err}`"
                )
        handoff_lines.append("")

        handoff_path.parent.mkdir(parents=True, exist_ok=True)
        handoff_path.write_text("\n".join(handoff_lines), encoding="utf-8")


class EnginePreflightCheck:
    """Checks loaded model capabilities and iGPU context limits before running."""

    @staticmethod
    async def run(
        adapter: BaseProviderAdapter,
        provider: ProviderType,
        model_id: str,
        config: HarnessConfig,
    ) -> PreflightReport:
        """Inspect provider models and return iGPU health warnings/recommendations."""
        dialect = ModelDialectRegistry.detect(model_id)
        profile = ModelDialectRegistry.get_profile(dialect)
        warnings: list[str] = []
        recommendations: list[str] = []
        loaded_ctx: int | None = None

        try:
            models: list[LoadedModelInfo] = await adapter.list_models()
        except ProviderError as exc:
            return PreflightReport(
                ok=False,
                provider=provider,
                model_id=model_id,
                dialect=dialect,
                warnings=[f"Provider unreachable: {exc}"],
                recommendations=[
                    "Start LM Studio (port 1234) or Unsloth Studio (port 8888) and load a model."
                ],
            )

        matched = next(
            (m for m in models if m.model_id == model_id or model_id in m.model_id),
            None,
        )
        if matched is None:
            warnings.append(
                f"Model `{model_id}` not currently reported as loaded on {provider.value}."
            )
        else:
            loaded_ctx = matched.context_length
            if matched.igpu_warning:
                warnings.append(matched.igpu_warning)
            if not matched.is_loaded:
                warnings.append(f"Model `{model_id}` is present on disk but not loaded.")

        if profile.approx_ram_gb and profile.approx_ram_gb >= 34.0:
            warnings.append(
                f"`{model_id}` requires ~{profile.approx_ram_gb:.1f} GB weights alone; "
                "watch unified RAM headroom on iGPU to avoid OS swap."
            )

        recommendations.append(
            f"Recommended iGPU engine window: {config.recommended_ctx_min:,}–"
            f"{config.recommended_ctx_max:,} context_length, Flash Attention ON, Q8_0 KV cache."
        )

        return PreflightReport(
            ok=True,
            provider=provider,
            model_id=model_id,
            dialect=dialect,
            loaded_context_length=loaded_ctx,
            warnings=warnings,
            recommendations=recommendations,
        )
