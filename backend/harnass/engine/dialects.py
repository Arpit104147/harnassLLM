"""Model dialect registry for the 5 local MoE families and Fast/Think controls."""

from __future__ import annotations

from typing import Any

from harnass.config import ReasoningMode
from harnass.models import LoadedModelInfo, ModelDialect, ModelProfile


_PROFILES: dict[ModelDialect, ModelProfile] = {
    ModelDialect.INKLING_LOOP: ModelProfile(
        dialect=ModelDialect.INKLING_LOOP,
        family_name="Inkling 2 Mini (Looped MoE)",
        thinking_style="reasoning_field",
        tool_style="openai_json",
        approx_ram_gb=18.9,
        supports_reasoning_effort=True,
        reasoning_ui_mode="slider",
        reasoning_levels=["off", "low", "medium", "high", "xhigh", "max"],
        default_reasoning_level="low",
        supports_preserve_thinking=True,
        igpu_note="Fast daily reasoning (~18-19 GB); supports effort up to max; keep hot prompts <10k.",
    ),
    ModelDialect.QWEN_MOE: ModelProfile(
        dialect=ModelDialect.QWEN_MOE,
        family_name="Ornith 1.5 35B-A3B (Qwen3.5 MoE)",
        thinking_style="xml_think",
        tool_style="qwen_xml",
        approx_ram_gb=22.6,
        supports_reasoning_effort=True,
        reasoning_ui_mode="slider",
        reasoning_levels=["off", "low", "medium", "high", "xhigh"],
        default_reasoning_level="low",
        supports_preserve_thinking=True,
        igpu_note="Heavy coding escalation (~22.6 GB); supports effort up to xhigh + preserve_thinking.",
    ),
    ModelDialect.QWEN4_HYBRID: ModelProfile(
        dialect=ModelDialect.QWEN4_HYBRID,
        family_name="Qwen4 35B-A3B (Hybrid Attention MoE)",
        thinking_style="xml_think",
        tool_style="qwen_xml",
        approx_ram_gb=36.5,
        supports_reasoning_effort=True,
        reasoning_ui_mode="slider",
        reasoning_levels=["off", "low", "high", "xhigh"],  # its template refuses "medium"
        default_reasoning_level="low",
        supports_preserve_thinking=True,
        igpu_note="High RAM footprint (~36-37 GB); supports effort up to xhigh + preserve_thinking; load at 16k ctx.",
    ),
    ModelDialect.K2_HORIZON: ModelProfile(
        dialect=ModelDialect.K2_HORIZON,
        family_name="K2 Horizon MoVA 36B-A4B",
        thinking_style="ifm_think",
        tool_style="ifm_xml_json",
        approx_ram_gb=22.4,
        supports_reasoning_effort=True,
        reasoning_ui_mode="slider",
        reasoning_levels=["low", "medium", "high"],
        default_reasoning_level="low",
        supports_preserve_thinking=True,
        igpu_note="Heavy agentic escalation (~22.4 GB); official template supports low/medium/high effort + preserve_thinking.",
    ),
    ModelDialect.GEMMA4: ModelProfile(
        dialect=ModelDialect.GEMMA4,
        family_name="Gemma 4 26B-A4B QAT",
        thinking_style="gemma4_channel",
        tool_style="gemma4_call",
        approx_ram_gb=15.6,
        reasoning_ui_mode="toggle",
        reasoning_levels=["off", "on"],
        default_reasoning_level="off",
        supports_preserve_thinking=True,
        igpu_note="Fastest daily iGPU driver (~15.6 GB); binary Thinking toggle + preserve_thinking.",
    ),
    ModelDialect.GENERIC_OPENAI: ModelProfile(
        dialect=ModelDialect.GENERIC_OPENAI,
        family_name="Generic OpenAI-Compatible Model",
        thinking_style="xml_think",
        tool_style="openai_json",
        reasoning_ui_mode="toggle",
        reasoning_levels=["off", "on"],
        default_reasoning_level="off",
        supports_preserve_thinking=True,
        igpu_note="Fallback dialect supporting binary Thinking toggle + <think> blocks.",
    ),
}


# What the servers said about each model's thinking levels. It beats the table above, which
# only guesses from the name; some chat templates refuse a level they do not know.
_reported: dict[str, dict[str, Any]] = {}


# Tokens for a model that thinks although it was told not to. With none at all, Inkling 2 Mini
# begins a new thought again and again and never comes to the answer
SHORT_THOUGHT = 64


class ModelDialectRegistry:
    """Detects model dialects from model identifiers and builds reasoning kwargs."""

    @staticmethod
    def detect(model_id: str) -> ModelDialect:
        """Infer ModelDialect from a loaded LM Studio / Unsloth Studio model ID."""
        if model_id.startswith("cloud/"):  # a service translates for its models itself
            return ModelDialect.GENERIC_OPENAI
        lower = model_id.lower()
        if "gemma-4" in lower or "gemma4" in lower:
            return ModelDialect.GEMMA4
        if "k2-horizon" in lower or "mova" in lower or "ifm/" in lower:
            return ModelDialect.K2_HORIZON
        if "qwen4" in lower or "qwen-4" in lower:
            return ModelDialect.QWEN4_HYBRID
        if "ornith" in lower or "qwen35" in lower or "qwen3.5" in lower:
            return ModelDialect.QWEN_MOE
        if "inkling" in lower:
            return ModelDialect.INKLING_LOOP
        return ModelDialect.GENERIC_OPENAI

    @classmethod
    def get_profile(cls, model_id_or_dialect: str | ModelDialect) -> ModelProfile:
        """Return full ModelProfile for either a ModelDialect or a model ID string."""
        if isinstance(model_id_or_dialect, ModelDialect):
            return _PROFILES[model_id_or_dialect]
        profile = _PROFILES[cls.detect(model_id_or_dialect)]
        return profile.model_copy(update=_reported.get(model_id_or_dialect, {}))

    @classmethod
    def enrich_loaded_model(cls, info: LoadedModelInfo) -> LoadedModelInfo:
        """Attach chat-template reasoning capabilities, preserving API-provided levels."""
        profile = cls.get_profile(
            info.dialect if info.dialect != ModelDialect.GENERIC_OPENAI else info.model_id
        )
        from_api = info.capability_source == "api"
        if from_api:
            _reported[info.model_id] = {
                "reasoning_levels": list(info.reasoning_levels),
                "default_reasoning_level": info.default_reasoning_level,
                "level_variables": info.level_variables,
            }
        return info.model_copy(
            update={
                "dialect": profile.dialect,
                "approx_ram_gb": (
                    info.approx_ram_gb
                    if info.approx_ram_gb is not None
                    else profile.approx_ram_gb
                ),
                "capability_source": "api" if from_api else "profile",
                "reasoning_ui_mode": (
                    info.reasoning_ui_mode if from_api else profile.reasoning_ui_mode
                ),
                "reasoning_levels": (
                    list(info.reasoning_levels)
                    if from_api
                    else list(profile.reasoning_levels)
                ),
                "default_reasoning_level": (
                    info.default_reasoning_level if from_api else profile.default_reasoning_level
                ),
                "supports_preserve_thinking": (
                    info.supports_preserve_thinking
                    if from_api
                    else profile.supports_preserve_thinking
                ),
            }
        )

    @classmethod
    def resolve_reasoning_level(
        cls,
        model_id: str,
        reasoning_mode: ReasoningMode,
        reasoning_level: str | None = None,
    ) -> str:
        """Return the level to use: the wanted one, or the closest this model has.

        Empty when the model has no levels at all.
        """
        profile = cls.get_profile(model_id)
        levels = profile.reasoning_levels
        if not levels:
            return ""
        raw = (reasoning_level or "").strip().lower()
        if raw == "auto":  # the app picks for each message, see engine/reasoning_budget.py
            return raw
        if not raw:
            if reasoning_mode == ReasoningMode.FAST:
                return profile.default_reasoning_level
            return "high" if "high" in levels else levels[-1]

        if raw in levels:
            return raw

        # Cross-dialect normalization when switching models (e.g. off -> low, max -> xhigh/high, on -> high)
        if raw in ("off", "none"):
            return "off" if "off" in levels else levels[0]
        if raw == "on":
            return "on" if "on" in levels else ("high" if "high" in levels else levels[-1])
        if raw in ("xhigh", "max"):
            return "xhigh" if "xhigh" in levels else levels[-1]
        if "on" in levels:
            return "on"
        return profile.default_reasoning_level

    @classmethod
    def mode_from_level(cls, level: str) -> ReasoningMode:
        """Derive coarse FAST vs THINK mode from an explicit reasoning level."""
        clean = (level or "").strip().lower()
        return (
            ReasoningMode.FAST
            if clean in ("", "off", "none", "low", "auto")
            else ReasoningMode.THINK
        )

    @classmethod
    def build_reasoning_extra_body(
        cls,
        model_id: str,
        reasoning_mode: ReasoningMode,
        *,
        reasoning_level: str | None = None,
        preserve_thinking: bool = False,
    ) -> dict[str, Any]:
        """Build the request fields that tell the chat template how much to think."""
        effective = cls.resolve_reasoning_level(model_id, reasoning_mode, reasoning_level)
        if effective == "auto":  # never sent as it is: without an effort worked out, the usual one
            effective = cls.resolve_reasoning_level(model_id, ReasoningMode.FAST)
        exact = cls.get_profile(model_id).level_variables.get(effective)
        if exact is not None:
            variables = dict(exact)
        elif effective:
            variables = {"enable_thinking": effective != "off"}
            if effective not in ("on", "off"):
                variables["reasoning_effort"] = effective
            elif effective == "off" and cls.detect(model_id) == ModelDialect.INKLING_LOOP:
                variables["reasoning_effort"] = "none"
        else:
            variables = {}
        if preserve_thinking:
            variables["preserve_thinking"] = True
        body: dict[str, Any] = {"chat_template_kwargs": variables} if variables else {}
        if effort := variables.get("reasoning_effort"):
            body["reasoning_effort"] = effort
        if effective == "off":
            # Some models think although their template says no, and use up the room for the answer.
            # llama.cpp ends that after a short thought. Other servers do not know the field and skip it
            body["thinking_budget_tokens"] = SHORT_THOUGHT
        return body
