"""Routes for a research: start it, go on with it, or end it with what it has."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig, ProviderType
from harnass.engine import citations
from harnass.engine import research_checks as checks
from harnass.engine.research import Aim, Depth, Research, SavedResearch, WebChoice
from harnass.engine.research_runner import ResearchRunner, Web
from harnass.models import SessionInfo, StreamEvent
from harnass.providers.base import BaseProviderAdapter
from harnass.server.routes_chats import load_attachments
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools.papers import Papers
from harnass.tools.registry import Phase2ToolBundle
from harnass.tools.web import _sync_ddgs_search

#: The work of a research, given when to stop
ResearchWork = Callable[[asyncio.Event], AsyncIterator[StreamEvent]]


class NewResearchRequest(BaseModel):
    """What to find out, and how."""

    question: str = Field(max_length=4_000)
    web: WebChoice = "auto"
    depth: Depth = "thorough"
    aim: Literal["auto"] | Aim = "auto"
    engine_context_length: int | None = None  # every request of a research is small anyway
    files: list[str] = Field(default_factory=list, max_length=20)  # ids of uploaded files


class GoOnRequest(BaseModel):
    engine_context_length: int | None = None


@dataclass
class _PublicWeb:
    """The web search and page reader that the chat uses too."""

    fetch: Callable[[str], Awaitable[tuple[str, str]]]

    def search(self, query: str, max_results: int) -> list[dict[str, Any]]:
        return _sync_ddgs_search(query, max_results)


def build_research_router(
    cfg: HarnessConfig,
    store: SessionStore,
    bundle: Phase2ToolBundle,
    get_adapter: Callable[[ProviderType], BaseProviderAdapter],
    web: Web | None,
    start: Callable[[str, ResearchWork], Awaitable[StreamingResponse]],
    is_busy: Callable[[str], bool],
) -> APIRouter:
    """Create the routes for research sessions."""
    router = APIRouter()

    async def _place(session_id: str) -> tuple[SessionInfo, WorkspaceLayout]:
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return session, WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)

    async def _run(session_id: str, saved: SavedResearch | None, *, finish: bool = False) -> StreamingResponse:
        _, layout = await _place(session_id)

        async def work(cancel: asyncio.Event) -> AsyncIterator[StreamEvent]:
            # Read again: a research that was just stopped has saved more since then, and the
            # user may have changed the model
            session, _ = await _place(session_id)
            now = SavedResearch.load(layout, session_id) or saved
            assert now is not None
            runner = ResearchRunner(
                now,
                session=session,
                layout=layout,
                store=store,
                adapter=get_adapter(session.provider),
                web=web or _PublicWeb(bundle.for_workspace(layout.workspace_root).web_tools.fetch_page),
                cancel=cancel,
                # A stand-in web of the tests brings its own papers, or none
                papers=Papers() if web is None else getattr(web, "papers", None),
            )
            async for event in runner.finish() if finish else runner.run():
                yield event

        return await start(session_id, work)

    async def _unfinished(session_id: str) -> SavedResearch:
        _, layout = await _place(session_id)
        saved = SavedResearch.load(layout, session_id, running=is_busy(session_id))
        if saved is None:
            raise HTTPException(status_code=409, detail="There is no research to go on with.")
        if saved.research.status == "done":
            raise HTTPException(status_code=409, detail="The research is done. Ask a follow-up question below.")
        return saved

    @router.get("/sessions/{session_id}/research", response_model=Research | None)
    async def get_research(session_id: str) -> Research | None:
        """Return the research of a session, if it has one."""
        _, layout = await _place(session_id)
        saved = SavedResearch.load(layout, session_id, running=is_busy(session_id))
        return saved.research if saved else None

    @router.get("/sessions/{session_id}/research/citations")
    async def get_citations(session_id: str, format: Literal["bibtex", "text"] = "bibtex") -> dict[str, str]:
        """Return the sources of a research, to cite them."""
        _, layout = await _place(session_id)
        saved = SavedResearch.load(layout, session_id, running=is_busy(session_id))
        if saved is None:
            raise HTTPException(status_code=404, detail="There is no research.")
        write = citations.bibtex if format == "bibtex" else citations.references
        return {"text": write(saved.research)}

    @router.post("/sessions/{session_id}/research")
    async def start_research(session_id: str, body: NewResearchRequest) -> StreamingResponse:
        session, layout = await _place(session_id)
        if not session.research:
            raise HTTPException(status_code=409, detail="Start a new research session for this.")
        if SavedResearch.load(layout, session_id, running=is_busy(session_id)) is not None:
            raise HTTPException(
                status_code=409,
                detail="This session has its research already. Go on with it, or start a new one.",
            )
        question = body.question.strip()
        if not question:
            raise HTTPException(status_code=422, detail="Ask a question.")
        aim = checks.aim_rule(question) if body.aim == "auto" else body.aim
        files = load_attachments(layout.session_paths(session_id).attachments_dir, body.files)
        if any(f.kind == "image" for f in files):
            raise HTTPException(status_code=422, detail="Pictures cannot be used as sources.")
        files = [f.model_copy(update={"use": "parts"}) for f in files]
        research = Research(
            session_id=session_id, question=question, web=body.web, depth=body.depth, aim=aim, files=files
        )
        return await _run(session_id, SavedResearch(research=research))

    @router.post("/sessions/{session_id}/research/continue")
    async def continue_research(session_id: str, body: GoOnRequest | None = None) -> StreamingResponse:
        """Go on after Stop, an error or a restart of the app."""
        return await _run(session_id, await _unfinished(session_id))

    @router.post("/sessions/{session_id}/research/finish")
    async def finish_research(session_id: str, body: GoOnRequest | None = None) -> StreamingResponse:
        """Write the short answer from the parts that are done."""
        saved = await _unfinished(session_id)
        if not any(part.status == "done" for part in saved.research.parts):
            raise HTTPException(status_code=409, detail="No part is done yet, so there is nothing to sum up.")
        return await _run(session_id, saved, finish=True)

    return router
