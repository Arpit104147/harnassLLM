"""Provider adapters for local inference servers."""

from harnass.config import HarnessConfig, ProviderType
from harnass.providers.base import (
    BaseProviderAdapter,
    ProviderError,
    ProviderRequest,
    ProviderStreamChunk,
)
from harnass.providers.llamacpp import LlamaCppAdapter
from harnass.providers.lmstudio import LMStudioAdapter
from harnass.providers.openai_compat import OpenAICompatAdapter
from harnass.providers.unsloth import UnslothStudioAdapter
from harnass.runtime.manager import EngineManager


def create_provider_adapter(
    provider: ProviderType, config: HarnessConfig, manager: EngineManager | None = None
) -> BaseProviderAdapter:
    """Create the adapter for a source of models. `manager` shares a running built-in engine."""
    match provider:
        case ProviderType.LLAMA_CPP:
            return LlamaCppAdapter(config, manager)
        case ProviderType.UNSLOTH_STUDIO:
            return UnslothStudioAdapter(config)
        case ProviderType.OPENAI_COMPAT:
            return OpenAICompatAdapter(config)
        case ProviderType.LM_STUDIO:
            return LMStudioAdapter(config)


__all__ = [
    "BaseProviderAdapter",
    "LMStudioAdapter",
    "LlamaCppAdapter",
    "OpenAICompatAdapter",
    "ProviderError",
    "ProviderRequest",
    "ProviderStreamChunk",
    "UnslothStudioAdapter",
    "create_provider_adapter",
]
