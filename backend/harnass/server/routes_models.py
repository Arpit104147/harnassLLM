"""Routes for the models of a server: which there are, loading one, and a check before the first message."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.worklog import EnginePreflightCheck
from harnass.models import LoadedModelInfo, PreflightReport
from harnass.providers import BaseProviderAdapter, ProviderError
from harnass.runtime.manager import EngineManager
from harnass.storage import SessionStore


class PreflightRequest(BaseModel):
    """Payload to run an iGPU engine preflight check."""

    provider: ProviderType = ProviderType.LM_STUDIO
    model_id: str


class LoadModelRequest(BaseModel):
    """Payload to load an on-disk model into LM Studio with safe iGPU context."""

    provider: ProviderType = ProviderType.LM_STUDIO
    model_id: str
    context_length: int | None = 24_576


def build_models_router(
    cfg: HarnessConfig, store: SessionStore, engine_manager: EngineManager, get_adapter: Callable[[ProviderType], BaseProviderAdapter]
) -> APIRouter:
    router = APIRouter()

    def _with_exact_levels(info: LoadedModelInfo) -> LoadedModelInfo:
        """Use the thinking levels in the model file when a server does not report any."""
        known = engine_manager.library.find(info.model_id)
        if info.capability_source == "api" or known is None:
            return info
        return info.model_copy(
            update={
                "capability_source": "api",
                "reasoning_levels": list(known.thinking.levels),
                "default_reasoning_level": known.thinking.quick,
                "level_variables": known.thinking.levels,
                "supports_preserve_thinking": known.thinking.can_keep,
            }
        )

    @router.get("/models", response_model=list[LoadedModelInfo])
    async def list_models(
        provider: ProviderType = Query(default=ProviderType.LM_STUDIO),
    ) -> list[LoadedModelInfo]:
        adapter = get_adapter(provider)
        try:
            raw_models = [_with_exact_levels(m) for m in await adapter.list_models()]
            if provider == ProviderType.OPENAI_COMPAT:
                await store.remember_online_contexts({
                    m.model_id: m.context_length for m in raw_models
                    if m.service and m.context_length and m.context_length > 512
                })
            enriched = [ModelDialectRegistry.enrich_loaded_model(m) for m in raw_models]
            enriched.sort(key=lambda m: (not m.is_loaded, m.context_length is None, m.model_id.lower()))
            return enriched
        except ProviderError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @router.post("/models/load", response_model=list[LoadedModelInfo])
    async def load_provider_model(body: LoadModelRequest) -> list[LoadedModelInfo]:
        adapter = get_adapter(body.provider)
        load_fn = getattr(adapter, "load_model", None)
        if not callable(load_fn):
            raise HTTPException(
                status_code=400,
                detail=f"{body.provider.value} does not support programmatic loading; load `{body.model_id}` inside its server UI.",
            )
        try:
            await load_fn(body.model_id, context_length=body.context_length)
            raw_models = await adapter.list_models()
            enriched = [ModelDialectRegistry.enrich_loaded_model(m) for m in raw_models]
            enriched.sort(key=lambda m: (not m.is_loaded, m.context_length is None, m.model_id.lower()))
            return enriched
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @router.post("/preflight", response_model=PreflightReport)
    async def run_preflight(body: PreflightRequest) -> PreflightReport:
        adapter = get_adapter(body.provider)
        return await EnginePreflightCheck.run(adapter, body.provider, body.model_id, cfg)

    return router
