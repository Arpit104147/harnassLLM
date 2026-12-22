"""Provider adapter interfaces and shared request/stream types."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from harnass.config import ReasoningMode
from harnass.models import LoadedModelInfo, ModelDialect


@dataclass
class ProviderStreamChunk:
    """Normalized incremental chunk emitted by any provider stream."""

    content_delta: str = ""
    thinking_delta: str = ""
    tool_call_deltas: list[dict[str, Any]] = field(default_factory=list)
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    thinking_tokens: int | None = None
    finish_reason: str | None = None
    prompt_progress: PromptProgress | None = None


@dataclass(frozen=True)
class PromptProgress:
    """How far the engine is with reading the prompt."""

    fraction: float
    seconds_left: float | None = None


@dataclass
class ProviderRequest:
    """Outbound inference request constructed by PromptAssembler."""

    model_id: str
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] = field(default_factory=list)
    max_tokens: int = 3072
    temperature: float = 0.2
    top_p: float = 0.95
    reasoning_mode: ReasoningMode = ReasoningMode.FAST
    dialect: ModelDialect = ModelDialect.GENERIC_OPENAI
    use_anthropic_endpoint: bool = False
    cache_prompt: bool = True
    extra_body: dict[str, Any] = field(default_factory=dict)


class ProviderError(RuntimeError):
    """Raised when a local inference server returns an HTTP or transport error."""


class BaseProviderAdapter(ABC):
    """Abstract base class for local inference providers."""

    @abstractmethod
    async def list_models(self) -> list[LoadedModelInfo]:
        """Query server for available/loaded models and active context lengths."""

    @abstractmethod
    async def health_check(self) -> bool:
        """Return True if the provider endpoint is reachable."""

    @abstractmethod
    async def stream_chat(
        self,
        request: ProviderRequest,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[ProviderStreamChunk]:
        """Yield normalized ProviderStreamChunk objects until completion or abort."""
        yield ProviderStreamChunk()  # pragma: no cover
