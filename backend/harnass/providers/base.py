"""Provider adapter interfaces and shared request/stream types."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from harnass.config import ReasoningMode
from harnass.models import CloudUse, LoadedModelInfo, ModelDialect


@dataclass(frozen=True)
class LoadProgress:
    """A model is being loaded before it can answer. The fraction is unknown at first."""

    model: str
    fraction: float | None = None


@dataclass(frozen=True)
class EngineTiming:
    """Reading and writing as measured by the engine itself."""

    read_tokens: int
    read_ms: float
    written_tokens: int
    write_ms: float
    guessed_tokens: int = 0  # written in one go because the engine guessed them right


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
    load_progress: LoadProgress | None = None
    prompt_progress: PromptProgress | None = None
    cached_tokens: int | None = None  # part of the prompt the engine did not have to read again
    timing: EngineTiming | None = None
    waiting: str = ""  # why the app asks again in a moment. Nothing of an answer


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
    # None leaves it to the model, whose maker often put the best values into the file
    temperature: float | None = 0.2
    top_p: float | None = 0.95
    reasoning_mode: ReasoningMode = ReasoningMode.FAST
    dialect: ModelDialect = ModelDialect.GENERIC_OPENAI
    use_anthropic_endpoint: bool = False
    cache_prompt: bool = True
    extra_body: dict[str, Any] = field(default_factory=dict)
    chat_id: str = ""
    # The chat that a small job beside it belongs to, so that its cost is counted there
    session_id: str = ""
    # How many tokens the model can still hold after this question. None when that is not known
    room: int | None = None


class ProviderError(RuntimeError):
    """Raised when a local inference server returns an HTTP or transport error.

    `passing` says that the same request can work a little later, such as after "too many requests".
    """

    def __init__(self, message: str = "", *, passing: bool = False) -> None:
        super().__init__(message)
        self.passing = passing


def long_context_warning(context_length: int | None, limit: int) -> str | None:
    """Warn about a context that slows a laptop down, and say what to do."""
    if context_length is None or context_length <= limit:
        return None
    return (
        f"The model is loaded with a very long context of {context_length:,} tokens. That makes it slow "
        "and takes a lot of memory. Load it again with 16,000 to 24,000 tokens."
    )


class BaseProviderAdapter(ABC):
    """Abstract base class for local inference providers."""

    # Gets what each answer of a service on the internet took
    on_use: Callable[[CloudUse], Awaitable[None]] | None = None
    # 0.9.4 phase 05: the engine makes a grammar of the tools, so that a call keeps to their schema,
    # and what else it is told for that. Used only with the setting `constrained_tool_calls`
    keeps_calls_to_schema: bool = False
    constrained_fields: dict[str, Any] = {}  # never changed

    @abstractmethod
    async def list_models(self) -> list[LoadedModelInfo]:
        """Query server for available/loaded models and active context lengths."""

    @abstractmethod
    async def health_check(self) -> bool:
        """Return True if the provider endpoint is reachable."""

    async def count_tokens(self, request: ProviderRequest) -> int | None:
        """Return the exact size of a prompt, or None if the server cannot tell quickly."""
        return None

    def is_away(self, model_id: str) -> bool:
        """Return whether this model runs at a service on the internet."""
        return False

    @abstractmethod
    async def stream_chat(
        self,
        request: ProviderRequest,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[ProviderStreamChunk]:
        """Yield normalized ProviderStreamChunk objects until completion or abort."""
        yield ProviderStreamChunk()  # pragma: no cover
