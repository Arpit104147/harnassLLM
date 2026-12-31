"""The requirements of a session: the user's own words, each with a status and what showed it."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig
from harnass.engine.rule_check import RuleBook
from harnass.server.sessions import find_session
from harnass.storage import SessionStore, WorkspaceLayout

Method = Literal["test", "browser", "measurement", "code", "none"]


class Proof(BaseModel):
    """One piece of evidence: a test and its result, a line of code, a look at the page or a measurement."""

    method: Method
    text: str
    passed: bool


class Requirement(BaseModel):
    """One sentence of the task. Only a test, a look at the page or a measurement makes it verified."""

    id: str
    text: str  # exactly as the user wrote it
    about: str = ""  # the heading above it
    status: Literal["pending", "implemented", "verified", "failed", "unverified", "blocked"]
    method: Method = "none"
    files: list[str] = Field(default_factory=list)
    symbols: list[str] = Field(default_factory=list)
    evidence: list[Proof] = Field(default_factory=list)
    depends: list[str] = Field(default_factory=list)
    concerns: list[str] = Field(default_factory=list)


class Requirements(BaseModel):
    items: list[Requirement] = Field(default_factory=list)


def build_requirements_router(cfg: HarnessConfig, store: SessionStore) -> APIRouter:
    """Create the route that shows the requirements."""
    router = APIRouter()

    @router.get("/sessions/{session_id}/requirements", response_model=Requirements)
    async def get_requirements(session_id: str) -> Requirements:
        """Return the checklist of a session. A session that never had one has none."""
        session = await find_session(store, session_id)
        layout = WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)
        book = await asyncio.to_thread(RuleBook.load, RuleBook.path_of(layout, session_id))
        return Requirements(items=[Requirement.model_validate(item) for item in book.checklist()])

    return router
