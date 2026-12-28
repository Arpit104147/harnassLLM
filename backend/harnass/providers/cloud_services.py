"""Services on the internet that answer with a key of the user, and what they say about their models."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Literal

from harnass.config import ProviderType
from harnass.models import LoadedModelInfo, ModelPrice

PREFIX = "cloud/"  # the id of a model is cloud/<service>/<its name there>
LONG_CHAT = 40_000  # tokens


@dataclass(frozen=True)
class Service:
    """One company that runs models. `starts` is how its keys begin, as far as they tell."""

    id: str
    name: str
    url: str
    keys_at: str
    note: str
    starts: tuple[str, ...] = ()
    style: Literal["openai", "anthropic"] = "openai"
    public_list: bool = False  # shows its models to everybody, so a list does not prove that a key is right
    thinking_back: bool = False  # wants the thinking of a step with tools back in the next one
    # Its list has no prices. For models with these names it asks at most a tenth for text that it has just read
    cheap_again: str = ""

    @property
    def keeps_thoughts(self) -> bool:
        """Whether its models get what they thought before a tool back as it was. Anthropic signs it."""
        return self.thinking_back or self.style == "anthropic"


SERVICES: tuple[Service, ...] = (
    Service("sarvam", "Sarvam", "https://api.sarvam.ai/v2", "https://dashboard.sarvam.ai",
            "Indian languages, and open models such as DeepSeek and GLM", ("sk_",), public_list=True),
    Service("openai", "OpenAI", "https://api.openai.com/v1", "https://platform.openai.com/api-keys",
            "The GPT models", ("sk-proj-", "sk-svcacct-", "sk-"), cheap_again=r"gpt-[5-9]"),
    Service("anthropic", "Anthropic", "https://api.anthropic.com/v1", "https://platform.claude.com/settings/keys",
            "The Claude models", ("sk-ant-",), style="anthropic", cheap_again="claude"),
    Service("google", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai",
            "https://aistudio.google.com/apikey", "The Gemini models", ("AIza", "AQ."), cheap_again=r"gemini-(2\.5|[3-9])"),
    Service("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "https://openrouter.ai/settings/keys",
            "Hundreds of models of many makers with one key", ("sk-or-",), public_list=True),
    Service("groq", "Groq", "https://api.groq.com/openai/v1", "https://console.groq.com/keys",
            "Open models, very fast", ("gsk_",)),
    Service("mistral", "Mistral", "https://api.mistral.ai/v1", "https://console.mistral.ai/api-keys", "The Mistral models"),
    Service("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "https://platform.deepseek.com/api_keys",
            "The DeepSeek models", ("sk-",), thinking_back=True, cheap_again="deepseek"),
    Service("xai", "xAI", "https://api.x.ai/v1", "https://console.x.ai", "The Grok models", ("xai-",)),
    Service("together", "Together AI", "https://api.together.xyz/v1", "https://api.together.ai/settings/api-keys",
            "Open models", ("tgp_",)),
    Service("fireworks", "Fireworks AI", "https://api.fireworks.ai/inference/v1",
            "https://app.fireworks.ai/settings/users/api-keys", "Open models", ("fw_",)),
    Service("cerebras", "Cerebras", "https://api.cerebras.ai/v1", "https://cloud.cerebras.ai", "Open models, very fast", ("csk-",)),
    Service("nvidia", "NVIDIA", "https://integrate.api.nvidia.com/v1", "https://build.nvidia.com/settings/api-keys",
            "Open models", ("nvapi-",), public_list=True),
    Service("huggingface", "Hugging Face", "https://router.huggingface.co/v1", "https://huggingface.co/settings/tokens",
            "Open models at many hosts with one key", ("hf_",), public_list=True),
    Service("moonshot", "Moonshot AI", "https://api.moonshot.ai/v1", "https://platform.moonshot.ai/console/api-keys",
            "The Kimi models", ("sk-",), thinking_back=True, cheap_again=r"kimi-k[3-9]"),
    Service("zai", "Z.ai", "https://api.z.ai/api/paas/v4", "https://z.ai/manage-apikey/apikey-list", "The GLM models"),
    Service("qwen", "Alibaba Qwen", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
            "https://modelstudio.console.alibabacloud.com", "The Qwen models", ("sk-",)),
    Service("deepinfra", "DeepInfra", "https://api.deepinfra.com/v1/openai", "https://deepinfra.com/dash/api_keys",
            "Open models", public_list=True),
    Service("sambanova", "SambaNova", "https://api.sambanova.ai/v1", "https://cloud.sambanova.ai/apis",
            "Open models, very fast", public_list=True),
    Service("cohere", "Cohere", "https://api.cohere.ai/compatibility/v1", "https://dashboard.cohere.com/api-keys", "The Command models"),
    Service("minimax", "MiniMax", "https://api.minimax.io/v1", "https://platform.minimax.io", "The MiniMax models", ("sk-api-",)),
    Service("novita", "Novita AI", "https://api.novita.ai/openai/v1", "https://novita.ai/settings/key-management",
            "Open models", ("sk_",), public_list=True),
    Service("nebius", "Nebius", "https://api.tokenfactory.nebius.com/v1", "https://tokenfactory.nebius.com", "Open models"),
)  # fmt: skip
BY_ID = {service.id: service for service in SERVICES}

# Types and names of models that do something else than write text
_OTHER_TYPES = {"embedding", "embeddings", "decision", "image", "rerank", "reranker", "moderation", "audio", "video", "transcribe", "tts"}
_OTHER_NAMES = re.compile(
    r"embed|whisper|transcri|moderation|dall-e|imagen|rerank|diffusion|text-to-|speech|realtime|davinci|babbage"
    r"|(?:^|[-_/.:])(?:tts|image|images|audio|live|veo|sora|lyria|ocr|guard|guardrails?|asr|bge|flux|aqa|robotics|clip|reward|parse|stt)(?:[-_/.:\d]|$)|:batch$",
    re.I,
)
_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")


def split_id(model_id: str) -> tuple[Service, str] | None:
    """Return the service of a model and the model's name there, or None for a model from elsewhere."""
    service, _, name = model_id.removeprefix(PREFIX).partition("/")
    return (BY_ID[service], name) if model_id.startswith(PREFIX) and name and service in BY_ID else None


def _number(*values: Any) -> int | None:
    return next((int(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0), None)


def _yes(*values: Any) -> bool | None:
    """The first clear answer: `true`, or `{"supported": true}` as Anthropic says it."""
    for value in values:
        if isinstance(value, dict):
            value = value.get("supported")
        if isinstance(value, bool):
            return value
    return None


def _has(values: Any, *names: str) -> bool | None:
    return any(name in values for name in names) if isinstance(values, (list, tuple)) else None


def _levels(service: Service, name: str, item: dict[str, Any]) -> tuple[list[str], str]:
    """How strongly a model can think, and what it does when nobody chooses. Empty when nobody says it."""
    said = item.get("reasoning")
    if isinstance(said, dict) and "efforts" in said:  # Sarvam
        efforts = [e for e in said["efforts"] or [] if e in _EFFORTS]
        off = ["off"] if said.get("can_disable") else []
        levels = off + (efforts or (["on"] if off else []))
        return levels, said.get("default_effort") if said.get("default_effort") in levels else (levels[-1] if levels else "")
    known = (item.get("capabilities") or {}).get("effort") if isinstance(item.get("capabilities"), dict) else None
    if isinstance(known, dict):  # Anthropic
        levels = [e for e in _EFFORTS if _yes(known.get(e))]
        return levels, "high" if "high" in levels else (levels[-1] if levels else "")
    if _has(item.get("supported_parameters"), "reasoning_effort", "reasoning"):  # OpenRouter
        return ["off", "low", "medium", "high"], "medium"
    # These say nothing, but their names do. A level that is refused is left out by the connection
    if (service.id == "openai" and re.match(r"(gpt-[5-9]|o\d)", name)) or "gpt-oss" in name:
        return ["low", "medium", "high"], "medium"
    if service.id == "google" and re.match(r"gemini-([3-9]|2\.5)", name):
        return ["low", "medium", "high"], "high"
    return [], ""


def _price(item: dict[str, Any]) -> ModelPrice | None:
    """What a million tokens cost, where the list says it."""
    meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    price = item.get("pricing") or meta.get("pricing")
    if not isinstance(price, dict):
        return None
    try:
        if "prompt" in price:  # for one token, as text
            read, write = float(price["prompt"]) * 1e6, float(price["completion"]) * 1e6
        else:
            read = float(price.get("input", price.get("input_tokens")))
            write = float(price.get("output", price.get("output_tokens")))
    except (TypeError, ValueError, KeyError):
        return None
    if read < 0 or write < 0:  # "depends on the model that is chosen"
        return None
    # Every list has its own name for the price of text that was read before
    names = ("cached_input", "cache_read_tokens", "input_cache_read", "cached_input_tokens")
    again = next((price[n] for n in names if isinstance(price.get(n), (int, float, str))), None)
    try:
        cached = None if again is None else round(float(again) * (1e6 if "prompt" in price else 1), 4)
    except ValueError:
        cached = None
    return ModelPrice(
        currency=str(price.get("currency") or "USD"),
        read=round(read, 4),
        write=round(write, 4),
        cached=cached if cached is None or 0 <= cached <= read else None,
    )


def _long_chat(service: Service, name: str, price: ModelPrice | None) -> int:
    """After a chat was shortened, the model reads its files again. A longer one is read again as a whole, in every step.

    In a real task of 31 steps, that cost the same or less where text that was just read costs a tenth or less of its
    price. With a sixth it cost 12 percent more, and without a lower price 62 percent.
    """
    if price is None:
        cheap = bool(service.cheap_again and re.search(service.cheap_again, name))
    else:
        cheap = price.read == 0 or (price.cached is not None and price.cached * 10 <= price.read)
    return LONG_CHAT if cheap else 0


def _name(raw: str, item: dict[str, Any]) -> str:
    said = str(item.get("display_name") or item.get("name") or "")
    if said and said != raw:
        return said.split(": ", 1)[-1]  # OpenRouter puts the maker in front
    return raw.split("/")[-1]


def describe(service: Service, item: Any) -> LoadedModelInfo | None:
    """Read one entry of a list. None when the model cannot chat or cannot be used with just a key."""
    if not isinstance(item, dict) or not isinstance(raw := item.get("id"), str) or not raw:
        return None
    raw = raw.removeprefix("models/")  # Google
    can = item["capabilities"] if isinstance(item.get("capabilities"), dict) else {}
    meta = item["metadata"] if isinstance(item.get("metadata"), dict) else {}
    top = item["top_provider"] if isinstance(item.get("top_provider"), dict) else {}
    hosts = [h for h in item.get("providers") or [] if isinstance(h, dict)]
    if (
        str(item.get("type") or item.get("model_type") or "").lower() in _OTHER_TYPES
        or _yes(can.get("completion_chat"), item.get("supports_chat")) is False
        or item.get("access") == "provisioned"
        or item.get("active") is False
        or _OTHER_NAMES.search(raw)
    ):
        return None
    shape = item["architecture"] if isinstance(item.get("architecture"), dict) else {}
    inputs = shape.get("input_modalities") or item.get("input_modalities") or (
        item["modalities"].get("input") if isinstance(item.get("modalities"), dict) else None
    )  # fmt: skip
    levels, standard = _levels(service, raw, item)
    price = _price(item)
    context = _number(
        item.get("context_length"), item.get("context_window"), item.get("max_context_length"), item.get("context_size"),
        item.get("max_input_tokens"), item.get("max_model_len"), meta.get("context_length"), top.get("context_length"),
        *sorted((h.get("context_length") or 0 for h in hosts), reverse=True),
    )  # fmt: skip
    return LoadedModelInfo(
        model_id=f"{PREFIX}{service.id}/{raw}",
        display_name=_name(raw, item),
        provider=ProviderType.OPENAI_COMPAT,
        service=service.name,
        context_length=context,
        max_context_length=context,
        max_answer_tokens=_number(
            item.get("max_completion_tokens"), item.get("max_output_tokens"), top.get("max_completion_tokens"),
            item.get("max_tokens") if service.style == "anthropic" else None,
        ),  # fmt: skip
        is_loaded=True,
        capability_source="api",
        reasoning_ui_mode="slider" if len(levels) > 2 else "toggle",
        reasoning_levels=levels,
        default_reasoning_level=standard,
        supports_preserve_thinking=False,
        supports_vision=_yes(
            item.get("supports_image_input"), item.get("supports_vision"), can.get("vision"), can.get("image_input"), _has(inputs, "image")
        ),
        supports_tools=_yes(
            item.get("supports_tools"), can.get("function_calling"),
            _has(item.get("supported_parameters"), "tools"), _has(item.get("features"), "function-calling", "tools"),
            any(h.get("supports_tools") for h in hosts) if hosts else None,
        ),  # fmt: skip
        price=price,
        long_chat=_long_chat(service, raw, price),
    )
