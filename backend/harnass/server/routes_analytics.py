"""What a chat used and cost, as JSON or CSV, and two chats side by side."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query
from fastapi.responses import Response

from harnass.engine.analytics import Comparison, SessionAnalytics, build_analytics, compare, comparison_csv, to_csv
from harnass.server.sessions import find_session
from harnass.storage import SessionStore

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
    async def analytics(session_id: str, format: Literal["json", "csv"] = "json") -> SessionAnalytics | Response:
        """Return what one chat used and cost. Every number says where it comes from."""
        record = await _record(session_id)
        return _as_csv(to_csv(record), f"usage-{session_id}") if format == "csv" else record

    @router.get("/analytics/compare", response_model=Comparison, responses=_CSV)
    async def compare_sessions(
        a: str = Query(min_length=1), b: str = Query(min_length=1), format: Literal["json", "csv"] = "json"
    ) -> Comparison | Response:
        """Put two chats side by side. `equivalent` is false when model, reasoning or task differ."""
        both = compare(await _record(a), await _record(b))
        return _as_csv(comparison_csv(both), f"compare-{a}-{b}") if format == "csv" else both

    return router
