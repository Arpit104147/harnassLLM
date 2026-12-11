"""Unsloth Studio provider adapter supporting OpenAI and Anthropic local endpoints."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import os
from typing import Any

import httpx

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.dialects import ModelDialectRegistry
from harnass.models import LoadedModelInfo
from harnass.providers._streaming import (
    build_stream_timeout,
    normalize_openai_base_url,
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
    """Connects to Unsloth Studio (`127.0.0.1:8888`) via OpenAI/Anthropic endpoints."""

    def __init__(
        self,
        config: HarnessConfig,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = normalize_openai_base_url(config.unsloth_url)
        self.api_key = (
            config.unsloth_api_key
            or os.environ.get("UNSLOTH_STUDIO_AUTH_TOKEN", "").strip()
        )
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
        url = f"{self.base_url}/v1/models"
        try:
            resp = await self._client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"Failed to reach Unsloth Studio at {url}: {exc}"
            ) from exc

        if resp.status_code >= 400:
            detail = resp.text[:300]
            try:
                err_json = resp.json().get("error")
                if isinstance(err_json, dict) and err_json.get("message"):
                    detail = str(err_json["message"])
            except ValueError:
                pass
            if resp.status_code in (401, 403):
                raise ProviderError(
                    f"Unsloth Studio authentication required (HTTP {resp.status_code}: {detail}). "
                    "Copy your `sk-unsloth-...` key from Unsloth Studio (Settings -> API) into harnassLLM Settings -> Unsloth Key, save, and refresh."
                )
            raise ProviderError(
                f"Unsloth Studio returned HTTP {resp.status_code} at {url}: {detail}"
            )

        data = resp.json()
        raw_items = [item for item in data.get("data", []) if isinstance(item, dict) and item.get("id")]

        def _parse_is_loaded(item: dict[str, Any]) -> bool:
            loaded_val = item.get("loaded")
            if isinstance(loaded_val, bool):
                return loaded_val
            status = item.get("status")
            if isinstance(status, dict):
                val = str(status.get("value") or "").strip().lower()
                if val:
                    return val == "loaded"
            elif isinstance(status, str) and status.strip():
                return status.strip().lower() == "loaded"
            return True

        # Unsloth emits a runtime alias entry with `context_length` alongside a repo entry with `display_name`
        loaded_ctx_by_alias: dict[str, tuple[int, int | None]] = {}
        for item in raw_items:
            if not _parse_is_loaded(item):
                continue
            explicit_ctx = item.get("context_length") or item.get("max_model_len")
            raw_max = item.get("max_context_length") or item.get("native_context_length")
            if not isinstance(explicit_ctx, int) and isinstance(raw_max, int) and item.get("max_context_length") and not item.get("native_context_length") and item.get("loaded") is None:
                explicit_ctx = raw_max
            if isinstance(explicit_ctx, int) and explicit_ctx > 0:
                max_val = raw_max if isinstance(raw_max, int) else None
                for key_raw in (item.get("id"), item.get("display_name")):
                    if key_raw:
                        loaded_ctx_by_alias[str(key_raw).strip().lower()] = (explicit_ctx, max_val)

        models: list[LoadedModelInfo] = []
        for item in raw_items:
            mid = str(item.get("id", ""))
            is_loaded = _parse_is_loaded(item)
            raw_max = item.get("max_context_length") or item.get("native_context_length")
            max_ctx = raw_max if isinstance(raw_max, int) else None
            ctx_len = item.get("context_length") or item.get("max_model_len")
            if not isinstance(ctx_len, int):
                if is_loaded and max_ctx is not None and item.get("loaded") is None and item.get("native_context_length") is None:
                    # Fallback for vLLM-style mocks that report loaded cap only in `max_context_length`
                    ctx_len = max_ctx
                else:
                    ctx_len = None
            if ctx_len is None and is_loaded:
                for alias_key in (mid, item.get("display_name") or "", mid.split("/")[-1]):
                    norm_key = str(alias_key).strip().lower()
                    if norm_key in loaded_ctx_by_alias:
                        ctx_len, inherited_max = loaded_ctx_by_alias[norm_key]
                        if max_ctx is None:
                            max_ctx = inherited_max
                        break

            warning = (
                f"Loaded context_length={ctx_len:,} exceeds iGPU safe limit "
                f"({self.warn_ctx_threshold:,}); prefer 16,384–24,576."
                if isinstance(ctx_len, int) and ctx_len > self.warn_ctx_threshold
                else None
            )
            info = LoadedModelInfo(
                model_id=mid,
                provider=ProviderType.UNSLOTH_STUDIO,
                context_length=ctx_len if isinstance(ctx_len, int) else None,
                max_context_length=max_ctx,
                dialect=ModelDialectRegistry.detect(mid),
                igpu_warning=warning,
                is_loaded=is_loaded,
            )
            models.append(ModelDialectRegistry.enrich_loaded_model(info))

        models.sort(key=lambda m: (not m.is_loaded, m.context_length is None, m.model_id.lower()))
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
