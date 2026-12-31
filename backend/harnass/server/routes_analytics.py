"""What a chat used and cost, as JSON or CSV, and two chats side by side."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query
from fastapi.responses import Response

from harnass.engine.analytics import (
    Comparison, SessionAnalytics, build_analytics, compare, comparison_csv, price_as_paid, to_csv,
)  # fmt: skip
from harnass.models import ModelPrice
from harnass.server.sessions import find_session
from harnass.storage import SessionStore

_Price = Annotated[float | None, Query(ge=0, allow_inf_nan=False, description="For a million tokens")]
_CSV = {200: {"content": {"text/csv": {}}, "description": "With format=csv, one metric on each line"}}


def _as_csv(text: str, name: str) -> Response:
    return Response(
        text, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}.csv"'}
    )


def build_analytics_router(store: SessionStore) -> APIRouter:
    router = APIRouter()

    async def _record(session_id: str) -> SessionAnalytics:
        return await build_analytics(store, await find_session(store, session_id))

    @router.get("/sessions/{session_id}/analytics", response_model=SessionAnalytics, responses=_CSV)
    async def analytics(
        session_id: str,
        format: Literal["json", "csv"] = "json",
        paid_read: _Price = None,
        paid_write: _Price = None,
        paid_cached: _Price = None,
        paid_currency: Annotated[str, Query(pattern="^[A-Z]{3}$")] = "USD",
    ) -> SessionAnalytics | Response:
        """Return what one chat used and cost. Every number says where it comes from.

        With `paid_read` and `paid_write`, `paid_equivalent` says what the same tokens would cost at that price.
        """
        record = await _record(session_id)
        if paid_read is not None and paid_write is not None:
            price_as_paid(record, ModelPrice(currency=paid_currency, read=paid_read, write=paid_write, cached=paid_cached))
        return _as_csv(to_csv(record), f"usage-{session_id}") if format == "csv" else record

    @router.get("/analytics/compare", response_model=Comparison, responses=_CSV)
    async def compare_sessions(
        a: str = Query(min_length=1), b: str = Query(min_length=1), format: Literal["json", "csv"] = "json"
    ) -> Comparison | Response:
        """Put two chats side by side. `equivalent` is false when model, reasoning or task differ."""
        both = compare(await _record(a), await _record(b))
        return _as_csv(comparison_csv(both), f"compare-{a}-{b}") if format == "csv" else both

    return router
