"""Answers with the built-in engine. A model that is not loaded yet is loaded first."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace

import httpx

from harnass.config import HarnessConfig, ProviderType
from harnass.models import LoadedModelInfo
from harnass.providers._streaming import (
    build_stream_timeout,
    count_prompt_tokens,
    stream_openai_chat,
)
from harnass.providers.base import (
    BaseProviderAdapter,
    LoadProgress,
    ProviderError,
    ProviderRequest,
    ProviderStreamChunk,
)
from harnass.runtime.engines import EngineError
from harnass.runtime.engram import GuessSwitch
from harnass.runtime.library import LibraryModel, ModelKind
from harnass.runtime.manager import EngineManager


_CRASH_NOTICE_S = 2.0


class LlamaCppAdapter(BaseProviderAdapter):
    """Lists the models on disk and talks to the llama.cpp server the app runs itself."""

    def __init__(self, config: HarnessConfig, manager: EngineManager | None = None) -> None:
        self._owns_manager = manager is None
        self.manager = manager or EngineManager(config)
        self._guessing = GuessSwitch()
        self._client = httpx.AsyncClient(timeout=build_stream_timeout(config.stream_read_timeout_s))

    async def close(self) -> None:
        """Close the connection, and the engine if it was started just for this adapter."""
        await self._client.aclose()
        if self._owns_manager:
            await self.manager.close()

    async def list_models(self) -> list[LoadedModelInfo]:
        """Return every model that can chat."""
        await self.manager.scanned()
        return [
            self._describe(m)
            for m in self.manager.library.models
            if m.kind is ModelKind.CHAT and not m.problem
        ]

    def _describe(self, model: LibraryModel) -> LoadedModelInfo:
        status = self.manager.status()
        loaded = status.model_id == model.id and status.state in ("ready", "sleeping")
        return LoadedModelInfo(
            model_id=model.id,
            display_name=model.name,
            provider=ProviderType.LLAMA_CPP,
            context_length=status.context_length if loaded else None,
            max_context_length=model.context_length,
            is_loaded=loaded,
            approx_ram_gb=round(model.size_bytes / 1e9, 1),
            capability_source="api",
            reasoning_levels=list(model.thinking.levels),
            default_reasoning_level=model.thinking.quick,
            level_variables=model.thinking.levels,
            supports_preserve_thinking=model.thinking.can_keep,
            supports_vision=model.vision_path is not None,
        )

    async def health_check(self) -> bool:
        """The built-in engine is always there; whether it can load is checked when loading."""
        return True

    async def load_model(self, model_id: str, context_length: int | None = None) -> None:
        """Load a model and wait until it is ready."""
        try:
            async for _ in self.manager.prepare(model_id):
                pass
        except EngineError as exc:
            raise ProviderError(str(exc)) from exc

    async def count_tokens(self, request: ProviderRequest) -> int | None:
        """Let the engine count, unless the model still has to be loaded."""
        status, process = self.manager.status(), self.manager.process
        model = self.manager.library.find(request.model_id)
        if process is None or model is None or status.state != "ready" or status.model_id != model.id:
            return None
        return await count_prompt_tokens(self._client, process.url, process.headers, request)

    async def stream_chat(
        self, request: ProviderRequest, cancel_event: asyncio.Event | None = None
    ) -> AsyncIterator[ProviderStreamChunk]:
        """Load the model if needed, then stream its answer."""
        try:
            async for status in self.manager.prepare(request.model_id):
                progress = LoadProgress(model=status.model_name, fraction=status.progress)
                yield ProviderStreamChunk(load_progress=progress)
        except EngineError as exc:
            raise ProviderError(str(exc)) from exc
        process = self.manager.process
        if process is None:
            raise ProviderError("The model was unloaded.")
        extra = {**request.extra_body, "return_progress": True}
        model = self.manager.library.find(request.model_id)
        if model is not None:
            extra |= self.manager.settings.get(model.key).answer.given()
        if self.manager.uses_engram and not self._guessing.should_guess(request.chat_id, request.messages):
            extra["speculative.n_max"] = 0
        answer: list[str] = []
        finished = False
        try:
            async for chunk in stream_openai_chat(
                self._client,
                f"{process.url}/v1/chat/completions",
                process.headers,
                replace(request, extra_body=extra),
                cancel_event,
            ):
                answer.append(chunk.thinking_delta + chunk.content_delta)
                for call in chunk.tool_call_deltas:
                    answer.append(call.get("function", {}).get("arguments") or "")
                finished = finished or chunk.finish_reason is not None
                yield chunk
        except ProviderError:
            if await process.ended(_CRASH_NOTICE_S):
                raise ProviderError(await process.failure()) from None
            raise
        stopped = cancel_event is not None and cancel_event.is_set()
        # A crash can look like a normal end of the stream, only without a reason for ending
        if not finished and not stopped and await process.ended(_CRASH_NOTICE_S):
            raise ProviderError(await process.failure())
        self._guessing.learn(request.chat_id, request.messages, "".join(answer))
