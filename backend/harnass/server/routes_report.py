"""The text for reporting a problem. The app only puts it together, the user sends it."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig
from harnass.runtime.manager import EngineManager
from harnass.runtime.problem_report import LastErrors, ProblemReport, describe


class ReportRequest(BaseModel):
    """The mistakes that the interface noticed itself."""

    in_window: list[str] = Field(default=[], max_length=20)


def build_report_router(
    config: HarnessConfig, manager: EngineManager, errors: LastErrors, installed: str
) -> APIRouter:
    router = APIRouter()

    @router.post("/app/report", response_model=ProblemReport)
    async def problem_report(body: ReportRequest) -> ProblemReport:
        """Describe the system, the engine and the last errors, without chats, names and keys."""
        return await describe(manager, config, installed, list(errors.kept), body.in_window)

    return router
