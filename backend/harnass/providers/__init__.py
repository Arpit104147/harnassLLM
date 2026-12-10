"""Provider adapters for local inference servers."""

from harnass.config import HarnessConfig, ProviderType
from harnass.providers.base import (
    BaseProviderAdapter,
    ProviderError,
    ProviderRequest,
    ProviderStreamChunk,
)
from harnass.providers.lmstudio import LMStudioAdapter
from harnass.providers.unsloth import UnslothStudioAdapter


def create_provider_adapter(
    provider: ProviderType, config: HarnessConfig
) -> BaseProviderAdapter:
    """Instantiate the configured provider adapter."""
    if provider == ProviderType.UNSLOTH_STUDIO:
        return UnslothStudioAdapter(config)
    return LMStudioAdapter(config)


__all__ = [
    "BaseProviderAdapter",
    "LMStudioAdapter",
    "ProviderError",
    "ProviderRequest",
    "ProviderStreamChunk",
    "UnslothStudioAdapter",
    "create_provider_adapter",
]
