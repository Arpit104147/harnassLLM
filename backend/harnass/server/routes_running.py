"""Routes for work that is running: stopping it, and answering the questions it asks."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from harnass.permissions.broker import ApprovalScope, PermissionDecision, StoredPermissionRule
from harnass.server.live_turns import LiveTurns
from harnass.tools import Phase2ToolBundle


class PermissionResolveRequest(BaseModel):
    """User resolution for a pending permission request."""

    scope: ApprovalScope
    note: str | None = None


def build_running_router(turns: LiveTurns, bundle: Phase2ToolBundle) -> APIRouter:
    router = APIRouter()

    @router.post("/sessions/{session_id}/abort")
    async def abort_session(session_id: str) -> dict[str, Any]:
        turn = turns.running.get(session_id)
        if turn is not None:
            turns.stop(turn, "Session aborted by user.")
        return {"session_id": session_id, "aborted": turn is not None}

    @router.get("/sessions/{session_id}/permissions")
    async def list_pending_permissions(session_id: str) -> list[dict[str, Any]]:
        return [
            payload
            for sid, payload, fut in turns.questions.values()
            if sid == session_id and not fut.done()
        ]

    @router.post("/sessions/{session_id}/permissions/{request_id}")
    async def resolve_permission(
        session_id: str, request_id: str, body: PermissionResolveRequest
    ) -> dict[str, Any]:
        entry = turns.questions.get(request_id)
        if entry is None or entry[0] != session_id:
            raise HTTPException(status_code=404, detail="Pending permission request not found")
        _, _, fut = entry
        if fut.done():
            raise HTTPException(status_code=409, detail="Permission request already resolved")
        allowed = body.scope != ApprovalScope.DENY
        reason = "Approved by user." if allowed else "Denied by user."
        decision = PermissionDecision(
            allowed=allowed,
            scope=body.scope,
            reason=reason,
            user_note=body.note,
        )
        fut.set_result(decision)
        return {"resolved": True, "allowed": allowed, "scope": body.scope.value}

    @router.get("/permissions/rules", response_model=list[StoredPermissionRule])
    async def list_permission_rules() -> list[StoredPermissionRule]:
        return await bundle.permissions.list_rules()

    @router.delete("/permissions/rules/{rule_id}")
    async def delete_permission_rule(rule_id: int) -> dict[str, Any]:
        await bundle.permissions.revoke_rule(rule_id)
        return {"deleted": True, "id": rule_id}

    return router
