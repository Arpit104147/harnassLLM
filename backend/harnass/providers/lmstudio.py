"""LM Studio provider adapter supporting v1/v0 model discovery and dual streaming."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any, Literal

import httpx

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.dialects import ModelDialectRegistry
from harnass.models import LoadedModelInfo
from harnass.providers._streaming import (
    build_stream_timeout,
    diagnose_provider_error,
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


class LMStudioAdapter(BaseProviderAdapter):
    """Connects to LM Studio (`localhost:1234`) via native v1/v0 and OpenAI/Anthropic APIs."""

    def __init__(
        self,
        config: HarnessConfig,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = normalize_openai_base_url(config.lmstudio_url)
        self.api_key = config.lmstudio_api_key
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

        def _parse_v1_meta(
            item: dict[str, Any],
        ) -> tuple[
            float | None,
            list[str],
            str,
            Literal["slider", "toggle"],
            Literal["api", "profile"],
        ]:
            quant = item.get("quantization") or {}
            size_bytes = quant.get("size_bytes") if isinstance(quant, dict) else None
            ram_gb = (
                round(float(size_bytes) / (1024**3), 1)
                if isinstance(size_bytes, (int, float)) and size_bytes > 0
                else None
            )
            caps = item.get("capabilities")
            if isinstance(caps, dict):
                r_cfg = caps.get("reasoning")
                if isinstance(r_cfg, dict):
                    opts = [
                        str(o).strip().lower()
                        for o in (r_cfg.get("allowed_options") or [])
                        if str(o).strip()
                    ]
                    if opts:
                        default_opt = str(r_cfg.get("default") or opts[0]).strip().lower()
                        if default_opt not in opts:
                            default_opt = opts[0]
                        ui_mode: Literal["slider", "toggle"] = (
                            "slider" if len(opts) > 2 else "toggle"
                        )
                        return ram_gb, opts, default_opt, ui_mode, "api"
            return ram_gb, [], "", "toggle", "profile"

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
                    ram_gb, r_levels, r_def, ui_mode, cap_src = _parse_v1_meta(item)
                    caps = item.get("capabilities")
                    vision = caps.get("vision") if isinstance(caps, dict) else None
                    if loaded:
                        for inst in loaded:
                            inst_id = inst.get("id") or key
                            cfg = inst.get("config") or {}
                            ctx_len = cfg.get("context_length")
                            models.append(
                                ModelDialectRegistry.enrich_loaded_model(
                                    LoadedModelInfo(
                                        model_id=inst_id,
                                        provider=ProviderType.LM_STUDIO,
                                        context_length=ctx_len,
                                        max_context_length=max_ctx,
                                        dialect=ModelDialectRegistry.detect(inst_id or key),
                                        igpu_warning=self._make_warning(ctx_len),
                                        is_loaded=True,
                                        approx_ram_gb=ram_gb,
                                        capability_source=cap_src,
                                        reasoning_ui_mode=ui_mode,
                                        reasoning_levels=r_levels or ["off", "on"],
                                        default_reasoning_level=r_def or "off",
                                        supports_vision=vision if isinstance(vision, bool) else None,
                                    )
                                )
                            )
                    elif key:
                        models.append(
                            ModelDialectRegistry.enrich_loaded_model(
                                LoadedModelInfo(
                                    model_id=key,
                                    provider=ProviderType.LM_STUDIO,
                                    context_length=None,
                                    max_context_length=max_ctx,
                                    dialect=ModelDialectRegistry.detect(key),
                                    is_loaded=False,
                                    approx_ram_gb=ram_gb,
                                    capability_source=cap_src,
                                    reasoning_ui_mode=ui_mode,
                                    reasoning_levels=r_levels or ["off", "on"],
                                    default_reasoning_level=r_def or "off",
                                    supports_vision=vision if isinstance(vision, bool) else None,
                                )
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
                    kind = item.get("type", "llm")
                    if kind not in ("llm", "vlm"):
                        continue
                    mid = item.get("id", "")
                    ctx_len = item.get("loaded_context_length") or item.get("context_length")
                    max_ctx = item.get("max_context_length")
                    state = item.get("state", "loaded")
                    models.append(
                        ModelDialectRegistry.enrich_loaded_model(
                            LoadedModelInfo(
                                model_id=mid,
                                provider=ProviderType.LM_STUDIO,
                                context_length=ctx_len,
                                max_context_length=max_ctx,
                                dialect=ModelDialectRegistry.detect(mid),
                                igpu_warning=self._make_warning(ctx_len),
                                is_loaded=state == "loaded",
                                supports_vision=kind == "vlm",
                            )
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
            models = []
            for item in data.get("data", []):
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                mid = str(item["id"])
                raw_ctx = item.get("context_length") or item.get("max_model_len")
                ctx_len = raw_ctx if isinstance(raw_ctx, int) and raw_ctx > 0 else None
                raw_max = item.get("max_context_length") or item.get("native_context_length")
                max_ctx = raw_max if isinstance(raw_max, int) and raw_max > 0 else None
                models.append(
                    ModelDialectRegistry.enrich_loaded_model(
                        LoadedModelInfo(
                            model_id=mid,
                            provider=ProviderType.LM_STUDIO,
                            context_length=ctx_len,
                            max_context_length=max_ctx,
                            dialect=ModelDialectRegistry.detect(mid),
                            igpu_warning=self._make_warning(ctx_len),
                            is_loaded=True,
                        )
                    )
                )
            return models
        except httpx.HTTPError as exc:
            raise ProviderError(
                diagnose_provider_error(
                    f"Failed to query LM Studio models at {self.base_url}: {type(exc).__name__}: {exc}"
                )
            ) from exc

    async def load_model(
        self, model_id: str, context_length: int | None = None
    ) -> dict[str, Any]:
        """Load an on-disk model into LM Studio via POST `/api/v1/models/load`."""
        payload: dict[str, Any] = {
            "model": model_id,
            "context_length": context_length or 24_576,
            "flash_attention": True,
            "echo_load_config": True,
        }
        try:
            resp = await self._client.post(
                f"{self.base_url}/api/v1/models/load",
                headers=self._headers(),
                json=payload,
            )
            if resp.status_code >= 400:
                raise ProviderError(
                    diagnose_provider_error(
                        f"LM Studio failed to load `{model_id}` (HTTP {resp.status_code}): {resp.text[:300]}"
                    )
                )
            data = resp.json()
            return data if isinstance(data, dict) else {"status": "loaded"}
        except httpx.HTTPError as exc:
            raise ProviderError(
                diagnose_provider_error(
                    f"Failed to load `{model_id}` at {self.base_url}: {type(exc).__name__}: {exc}"
                )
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
