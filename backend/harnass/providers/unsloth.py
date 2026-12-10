"""Unsloth Studio provider adapter supporting OpenAI and Anthropic local endpoints."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import httpx

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.dialects import ModelDialectRegistry
from harnass.models import LoadedModelInfo
from harnass.providers._streaming import (
    build_stream_timeout,
    stream_anthropic_messages,
    stream_openai_chat,
)
from harnass.providers.base import (
    BaseProviderAdapter,
    ProviderError,
    ProviderRequest,
    ProviderStreamChunk,
)


class UnslothStudioAdapter(BaseProviderAdapter):
    """Connects to Unsloth Studio (`localhost:8000`) via OpenAI/Anthropic endpoints."""

    def __init__(
        self,
        config: HarnessConfig,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = config.unsloth_url.rstrip("/")
        self.api_key = config.unsloth_api_key
        self.warn_ctx_threshold = config.igpu_ctx_warn_threshold
        self._stream_read_timeout_s = config.stream_read_timeout_s
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(config.request_timeout_s, connect=15.0)
        )

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
            headers["x-api-key"] = self.api_key
        return headers

    async def close(self) -> None:
        """Close owned HTTP client."""
        if self._owns_client:
            await self._client.aclose()

    async def list_models(self) -> list[LoadedModelInfo]:
        """Discover active models from Unsloth Studio `/v1/models`."""
        headers = self._headers()
        try:
            resp = await self._client.get(f"{self.base_url}/v1/models", headers=headers)
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Failed to query Unsloth Studio models at {self.base_url}: {exc}"
            ) from exc

        models: list[LoadedModelInfo] = []
        for item in data.get("data", []):
            mid = item.get("id", "")
            if not mid:
                continue
            ctx_len = item.get("context_length") or item.get("max_model_len")
            warning = (
                f"Loaded context_length={ctx_len:,} exceeds iGPU safe limit "
                f"({self.warn_ctx_threshold:,}); prefer 16,384–24,576."
                if isinstance(ctx_len, int) and ctx_len > self.warn_ctx_threshold
                else None
            )
            models.append(
                LoadedModelInfo(
                    model_id=mid,
                    provider=ProviderType.UNSLOTH_STUDIO,
                    context_length=ctx_len if isinstance(ctx_len, int) else None,
                    dialect=ModelDialectRegistry.detect(mid),
                    igpu_warning=warning,
                    is_loaded=True,
                )
            )
        return models

    async def health_check(self) -> bool:
        """Return True if Unsloth Studio endpoint answers."""
        try:
            models = await self.list_models()
            return isinstance(models, list)
        except ProviderError:
            return False

    async def stream_chat(
        self,
        request: ProviderRequest,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[ProviderStreamChunk]:
        """Stream completion via Anthropic `/v1/messages` or OpenAI `/v1/chat/completions`."""
        headers = self._headers()
        stream_timeout = (
            build_stream_timeout(self._stream_read_timeout_s)
            if (self._owns_client or self._stream_read_timeout_s is not None)
            else None
        )
        if request.use_anthropic_endpoint:
            url = f"{self.base_url}/v1/messages"
            async for chunk in stream_anthropic_messages(
                self._client, url, headers, request, cancel_event, timeout=stream_timeout
            ):
                yield chunk
        else:
            url = f"{self.base_url}/v1/chat/completions"
            async for chunk in stream_openai_chat(
                self._client, url, headers, request, cancel_event, timeout=stream_timeout
            ):
                yield chunk
