"""LM Studio provider adapter supporting v1/v0 model discovery and dual streaming."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import httpx

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.dialects import ModelDialectRegistry
from harnass.models import LoadedModelInfo
from harnass.providers._streaming import stream_anthropic_messages, stream_openai_chat
from harnass.providers.base import (
    BaseProviderAdapter,
    ProviderError,
    ProviderRequest,
    ProviderStreamChunk,
)


class LMStudioAdapter(BaseProviderAdapter):
    """Connects to LM Studio (`localhost:1234`) via native v1/v0 and OpenAI/Anthropic APIs."""

    def __init__(
        self,
        config: HarnessConfig,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = config.lmstudio_url.rstrip("/")
        self.api_key = config.lmstudio_api_key
        self.warn_ctx_threshold = config.igpu_ctx_warn_threshold
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=config.request_timeout_s)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def close(self) -> None:
        """Close owned HTTP client."""
        if self._owns_client:
            await self._client.aclose()

    def _make_warning(self, context_length: int | None) -> str | None:
        if context_length is not None and context_length > self.warn_ctx_threshold:
            return (
                f"Loaded context_length={context_length:,} exceeds iGPU safe limit "
                f"({self.warn_ctx_threshold:,}); reduce to 16,384–24,576 in LM Studio "
                "with Flash Attention + Q8_0 KV cache to prevent slowdowns."
            )
        return None

    async def list_models(self) -> list[LoadedModelInfo]:
        """Discover models from `/api/v1/models` with `/api/v0/models` and `/v1/models` fallbacks."""
        headers = self._headers()

        # 1. LM Studio v1 REST API (0.4.0+)
        try:
            resp = await self._client.get(f"{self.base_url}/api/v1/models", headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                models: list[LoadedModelInfo] = []
                for item in data.get("models", []):
                    if item.get("type", "llm") != "llm":
                        continue
                    key = item.get("key") or item.get("id", "")
                    max_ctx = item.get("max_context_length")
                    loaded = item.get("loaded_instances") or []
                    if loaded:
                        for inst in loaded:
                            inst_id = inst.get("id") or key
                            cfg = inst.get("config") or {}
                            ctx_len = cfg.get("context_length")
                            models.append(
                                LoadedModelInfo(
                                    model_id=inst_id,
                                    provider=ProviderType.LM_STUDIO,
                                    context_length=ctx_len,
                                    max_context_length=max_ctx,
                                    dialect=ModelDialectRegistry.detect(inst_id or key),
                                    igpu_warning=self._make_warning(ctx_len),
                                    is_loaded=True,
                                )
                            )
                    elif key:
                        models.append(
                            LoadedModelInfo(
                                model_id=key,
                                provider=ProviderType.LM_STUDIO,
                                context_length=None,
                                max_context_length=max_ctx,
                                dialect=ModelDialectRegistry.detect(key),
                                is_loaded=False,
                            )
                        )
                return models
        except httpx.HTTPError:
            pass

        # 2. Legacy LM Studio v0 REST API
        try:
            resp = await self._client.get(f"{self.base_url}/api/v0/models", headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                models = []
                for item in data.get("data", []):
                    if item.get("type", "llm") != "llm":
                        continue
                    mid = item.get("id", "")
                    ctx_len = item.get("loaded_context_length") or item.get("context_length")
                    max_ctx = item.get("max_context_length")
                    state = item.get("state", "loaded")
                    models.append(
                        LoadedModelInfo(
                            model_id=mid,
                            provider=ProviderType.LM_STUDIO,
                            context_length=ctx_len,
                            max_context_length=max_ctx,
                            dialect=ModelDialectRegistry.detect(mid),
                            igpu_warning=self._make_warning(ctx_len),
                            is_loaded=state == "loaded",
                        )
                    )
                return models
        except httpx.HTTPError:
            pass

        # 3. Standard OpenAI /v1/models fallback
        try:
            resp = await self._client.get(f"{self.base_url}/v1/models", headers=headers)
            resp.raise_for_status()
            data = resp.json()
            return [
                LoadedModelInfo(
                    model_id=item.get("id", ""),
                    provider=ProviderType.LM_STUDIO,
                    dialect=ModelDialectRegistry.detect(item.get("id", "")),
                    is_loaded=True,
                )
                for item in data.get("data", [])
                if item.get("id")
            ]
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Failed to query LM Studio models at {self.base_url}: {exc}"
            ) from exc

    async def health_check(self) -> bool:
        """Check whether LM Studio API responds."""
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
        if request.use_anthropic_endpoint:
            url = f"{self.base_url}/v1/messages"
            async for chunk in stream_anthropic_messages(
                self._client, url, headers, request, cancel_event
            ):
                yield chunk
        else:
            url = f"{self.base_url}/v1/chat/completions"
            async for chunk in stream_openai_chat(
                self._client, url, headers, request, cancel_event
            ):
                yield chunk
