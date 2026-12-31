"""The route that suggests how much the model should think about what stands in the message box. Asks no model."""

from __future__ import annotations

import re
from collections.abc import Callable

from fastapi import APIRouter
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig, ProviderType
from harnass.engine import reasoning_budget
from harnass.engine.dialects import ModelDialectRegistry
from harnass.providers import BaseProviderAdapter
from harnass.storage import SessionStore

_COMMAND_RE = re.compile(r"^/[a-z0-9_-]+(?:\s+|$)", re.IGNORECASE)  # "/plan Build it" is about "Build it"


class SuggestEffortRequest(BaseModel):
    """What is being written, and the model that would answer it."""

    text: str = Field(max_length=20_000)  # the beginning is enough
    provider: ProviderType
    model_id: str = Field(max_length=500)
    session_id: str | None = None  # for a message such as "continue"
    context_length: int | None = None


class EffortSuggestion(BaseModel):
    """An effort of this model that fits the text. All empty when there is nothing to suggest."""

    level: str = ""
    note: str = ""  # why, for the user


def build_effort_router(cfg: HarnessConfig, store: SessionStore, get_adapter: Callable[[ProviderType], BaseProviderAdapter]) -> APIRouter:
    router = APIRouter()

    @router.post("/effort/suggest", response_model=EffortSuggestion)
    async def suggest_effort(body: SuggestEffortRequest) -> EffortSuggestion:
        task = _COMMAND_RE.sub("", body.text.strip())
        if not task or not body.model_id:
            return EffortSuggestion()
        goes_on = bool(body.session_id) and reasoning_budget.goes_on(task)
        online = get_adapter(body.provider).is_away(body.model_id)
        advice = reasoning_budget.advise(
            reasoning_budget.Facts(
                task=task,
                before=reasoning_budget.asked_before(await store.get_active_messages(body.session_id or "")) if goes_on else "",
                levels=tuple(ModelDialectRegistry.get_profile(body.model_id).reasoning_levels),
                context_length=body.context_length,
                write_speed=None if online else reasoning_budget.speed_of(body.model_id),
                errors=reasoning_budget.failed_before(body.session_id or "") if goes_on else 0,
                online=online,
                plain_server=cfg.plain_server,
            )
        )
        return EffortSuggestion(level=advice.suggested or advice.effort, note=advice.note)

    return router
