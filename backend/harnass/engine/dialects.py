"""Model dialect registry for the 5 local MoE families and Fast/Think controls."""

from __future__ import annotations

from typing import Any

from harnass.config import ReasoningMode
from harnass.models import ModelDialect, ModelProfile


_PROFILES: dict[ModelDialect, ModelProfile] = {
    ModelDialect.INKLING_LOOP: ModelProfile(
        dialect=ModelDialect.INKLING_LOOP,
        family_name="Inkling 2 Mini (Looped MoE)",
        thinking_style="reasoning_field",
        tool_style="openai_json",
        approx_ram_gb=18.9,
        igpu_note="Fast daily reasoning (~18-19 GB); keep prompts <10k since looped layers amplify prefill.",
    ),
    ModelDialect.QWEN_MOE: ModelProfile(
        dialect=ModelDialect.QWEN_MOE,
        family_name="Ornith 1.5 35B-A3B (Qwen3.5 MoE)",
        thinking_style="xml_think",
        tool_style="qwen_xml",
        approx_ram_gb=22.6,
        igpu_note="Heavy coding escalation (~22.6 GB); parses both JSON tool_calls and XML <tool_call>.",
    ),
    ModelDialect.QWEN4_HYBRID: ModelProfile(
        dialect=ModelDialect.QWEN4_HYBRID,
        family_name="Qwen4 35B-A3B (Hybrid Attention MoE)",
        thinking_style="xml_think",
        tool_style="qwen_xml",
        approx_ram_gb=36.5,
        igpu_note="High RAM footprint (~36-37 GB); load at 16k ctx to avoid iGPU swap and use clean chunk rollovers.",
    ),
    ModelDialect.K2_HORIZON: ModelProfile(
        dialect=ModelDialect.K2_HORIZON,
        family_name="K2 Horizon MoVA 36B-A4B",
        thinking_style="ifm_think",
        tool_style="ifm_xml_json",
        approx_ram_gb=22.4,
        supports_reasoning_effort=True,
        igpu_note="Heavy agentic escalation (~22.4 GB); supports reasoning_effort low/high toggle.",
    ),
    ModelDialect.GEMMA4: ModelProfile(
        dialect=ModelDialect.GEMMA4,
        family_name="Gemma 4 26B-A4B QAT",
        thinking_style="gemma4_channel",
        tool_style="gemma4_call",
        approx_ram_gb=15.6,
        igpu_note="Fastest daily iGPU driver (~15.6 GB); parses <|channel>thought and call:fn(k=v) kwargs fallback.",
    ),
    ModelDialect.GENERIC_OPENAI: ModelProfile(
        dialect=ModelDialect.GENERIC_OPENAI,
        family_name="Generic OpenAI-Compatible Model",
        thinking_style="xml_think",
        tool_style="openai_json",
        igpu_note="Fallback dialect supporting standard OpenAI JSON tool_calls and <think> blocks.",
    ),
}


class ModelDialectRegistry:
    """Detects model dialects from model identifiers and builds reasoning kwargs."""

    @staticmethod
    def detect(model_id: str) -> ModelDialect:
        """Infer ModelDialect from a loaded LM Studio / Unsloth Studio model ID."""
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
        dialect = cls.detect(model_id_or_dialect)
        return _PROFILES[dialect]

    @classmethod
    def build_reasoning_extra_body(
        cls, model_id: str, reasoning_mode: ReasoningMode
    ) -> dict[str, Any]:
        """Build dialect-specific Fast vs Think request hints without altering prompt prefix."""
        dialect = cls.detect(model_id)
        if dialect == ModelDialect.K2_HORIZON:
            effort = "low" if reasoning_mode == ReasoningMode.FAST else "high"
            return {"chat_template_kwargs": {"reasoning_effort": effort}}
        if dialect in (ModelDialect.QWEN_MOE, ModelDialect.QWEN4_HYBRID):
            return {
                "chat_template_kwargs": {
                    "enable_thinking": reasoning_mode == ReasoningMode.THINK
                }
            }
        if dialect == ModelDialect.GEMMA4:
            return {
                "chat_template_kwargs": {
                    "enable_thinking": reasoning_mode == ReasoningMode.THINK
                }
            }
        return {}
