"""Notes on disk after each step (WORKLOG.md / HANDOFF.md), and iGPU preflight."""

from __future__ import annotations

from pathlib import Path
import re

import httpx

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.tool_schemas import tool_name
from harnass.models import LoadedModelInfo, PreflightReport, StepRecord
from harnass.providers.base import BaseProviderAdapter, ProviderError
from harnass.scrubber import SecretScrubber


# What the user calls each source of models, and what to do when it does not answer
_SERVERS: dict[ProviderType, tuple[str, str]] = {
    ProviderType.LLAMA_CPP: ("The built-in engine", "Open Models and load a model there."),
    ProviderType.LM_STUDIO: (
        "LM Studio",
        "Open LM Studio, load a model and start its server. Then check again.",
    ),
    ProviderType.UNSLOTH_STUDIO: (
        "Unsloth Studio",
        "Open Unsloth Studio and load a model. Then check again.",
    ),
    ProviderType.OPENAI_COMPAT: (
        "Your model server",
        "Start it, and compare its address and key with the ones in Settings. Then check again.",
    ),
}


_ONLY_LOOKS = frozenset({"read", "search", "explore", "map", "web", "fs_read", "fs_search", "graph_query"})


def _short(path: Path, project: Path) -> str:
    """The path as written from the project folder, which the model can open as it is."""
    return path.relative_to(project).as_posix() if path.is_relative_to(project) else str(path)


def _target(step: StepRecord, project: Path) -> str:
    """The file or command of a step. A file of the project is named from its folder on."""
    target = SecretScrubber.scrub(step.target).strip()
    return target if tool_name(step.action) == "run" or not Path(target).is_absolute() else _short(Path(target), project)


def _goal(step: StepRecord) -> str:
    """What the model said that it wants to do, or nothing if it made the call without a word."""
    goal = SecretScrubber.scrub(step.intent).replace("\n", " ").strip()
    return "" if goal == f"Invoke {step.action}" else goal


def _what_runs(command: str) -> str:
    """The last command of a line, without what only leads to it: `cd app && node --test 2>&1` is `node --test`."""
    last = re.split(r"&&|\|\||;|\|", re.sub(r"\s*\d?>&?\s*\S+", "", command))
    return next((part.strip() for part in reversed(last) if part.strip()), "")


def _not_solved(steps: list[StepRecord]) -> list[StepRecord]:
    """The steps that failed and did not work later either.

    A file that was not found or a search without a result is no error of the work, so only changes and
    commands count.
    """
    found: list[StepRecord] = []
    for at, step in enumerate(steps):
        if step.status == "OK" or step.action in _ONLY_LOOKS:
            continue
        later = [s for s in steps[at + 1 :] if s.status == "OK"]
        if tool_name(step.action) == "run":
            solved = any(tool_name(s.action) == "run" and _what_runs(step.target) in s.target for s in later)
        else:
            solved = any(s.target == step.target and s.action not in _ONLY_LOOKS for s in later)
        if not solved:
            found.append(step)
    return found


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
        project = handoff_path.parent.parent
        target = _target(step, project)
        diag = (
            SecretScrubber.scrub(step.mistake_diagnosis).replace("\n", " ").strip()
            if step.mistake_diagnosis
            else None
        )
        err = SecretScrubber.scrub(step.error_snippet).strip() if step.error_snippet else None

        lines = [
            f"### Step {step.step_number} | {step.timestamp} | Model: `{step.model_id}`",
            *([f"- **Goal:** {goal}"] if (goal := _goal(step)) else []),
            f"- **Action:** `{step.action}` -> `{target}`",
            f"- **Status:** `{step.status}`",
        ]
        if diag:
            lines.append(f"- **What went wrong:** {diag}")
        if err:
            lines.append("- **Error:**")
            lines.append("```text")
            lines.append(err[:800])
            lines.append("```")
        if step.scratch_log_path:
            lines.append(f"- **Full output:** `{step.scratch_log_path}`")
        lines.append("")

        worklog_path.parent.mkdir(parents=True, exist_ok=True)
        with worklog_path.open("a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        # Update rolling HANDOFF.md deterministically on disk
        history = recent_steps if recent_steps is not None else [step]
        if not history or history[-1].step_number != step.step_number:
            history = [*history, step]
        tail = history[-10:]
        unresolved = _not_solved(tail)

        handoff_lines = [
            "# Notes for the next model",
            "",
            f"- **Model used last:** `{step.model_id}`",
            f"- **Last step:** `Step {step.step_number}` (`{step.status}`) at `{step.timestamp}`",
            f"- **All steps:** `{_short(worklog_path, project)}`",
            "",
            "## Last steps",
        ]
        for before, s in zip([step, *tail], tail, strict=False):
            other_model = f" [`{s.model_id}`]" if s.model_id != before.model_id else ""
            s_intent = f" — {_goal(s)[:120]}" if _goal(s) else ""
            s_diag = (
                f" | Mistake: {SecretScrubber.scrub(s.mistake_diagnosis)[:120]}"
                if s.mistake_diagnosis
                else ""
            )
            handoff_lines.append(
                f"- **Step {s.step_number}**{other_model} `{s.status}`: "
                f"`{s.action}` `{_target(s, project)}`{s_intent}{s_diag}"
            )

        if unresolved:
            handoff_lines.extend(["", "## Errors not solved yet"])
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
    """Checks whether a model is ready to use, and says in plain words what to do if not."""

    @staticmethod
    async def run(
        adapter: BaseProviderAdapter,
        provider: ProviderType,
        model_id: str,
        config: HarnessConfig,
    ) -> PreflightReport:
        """Look at the model where it runs and report what stands in the way."""
        dialect = ModelDialectRegistry.detect(model_id)
        profile = ModelDialectRegistry.get_profile(dialect)
        warnings: list[str] = []
        recommendations: list[str] = []
        loaded_ctx: int | None = None
        server, start_it = _SERVERS[provider]

        try:
            models: list[LoadedModelInfo] = await adapter.list_models()
        except ProviderError as exc:
            silent = isinstance(exc.__cause__, httpx.HTTPError)
            return PreflightReport(
                ok=False,
                provider=provider,
                model_id=model_id,
                dialect=dialect,
                warnings=[f"{server} does not answer." if silent else str(exc)],
                recommendations=[start_it],
            )

        matched = next(
            (m for m in models if m.model_id == model_id or model_id in m.model_id),
            None,
        )
        if matched is None:
            warnings.append(f"{server} does not have the model {model_id}.")
            recommendations.append("Choose another model, or download this one first.")
        else:
            loaded_ctx = matched.context_length
            if matched.igpu_warning:
                warnings.append(matched.igpu_warning)
            if not matched.is_loaded and provider == ProviderType.LLAMA_CPP:
                recommendations.append("The model loads with your first message. That can take a minute.")
            elif not matched.is_loaded:
                warnings.append("The model is not loaded.")
                recommendations.append(f"Load it in {server} first, or your first answer takes long.")
            elif loaded_ctx and loaded_ctx < config.recommended_ctx_min:
                recommendations.append(
                    f"The context is short: {loaded_ctx:,} tokens. For long chats and big files, load the "
                    f"model with {config.recommended_ctx_min:,} or more."
                )

        if profile.approx_ram_gb and profile.approx_ram_gb >= 34.0:
            warnings.append(f"This model needs about {profile.approx_ram_gb:.1f} GB of memory.")
            recommendations.append(
                "Close other big programs first, or choose a smaller model. Once the memory is full, the "
                "whole computer gets slow."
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
