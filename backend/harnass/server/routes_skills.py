"""Routes for skills: list, try, change, import, switch off, and draft one from a session."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.animation_runner import asks_for_animation
from harnass.engine.constitution import CONSTITUTION
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.prompt import estimate_tokens
from harnass.engine.skill_choice import choose_skills
from harnass.engine.skill_router import Situation, last_step_failed, rank_skills
from harnass.engine.skills import Mode, Scope, SkillDocument, SkillError, SkillRegistry
from harnass.providers import BaseProviderAdapter, ProviderError
from harnass.providers.base import ProviderRequest
from harnass.storage import SessionStore, WorkspaceLayout


_DRAFT_PROMPT = """Below is a work session between a developer and a coding assistant.
Write one short skill: reusable instructions that help an assistant do this kind of task well next time.

Rules:
- Only what was special here: project rules, commands that worked, mistakes to avoid. Nothing obvious.
- 3 to 6 numbered steps, each one short sentence. At most 80 words.
- Answer with exactly this format and nothing else:

---
name: short-name-with-dashes
description: One sentence that says when to use it.
triggers: four, to, eight words or short phrases that such a request contains
---

1. ...

Session:
"""
_DRAFT_CHARS = 9_000


class SaveSkillRequest(BaseModel):
    """The parts of a skill, and whether it is for this project or for all of them."""

    description: str = Field(default="", max_length=1_024)
    # Words and short phrases. An exclamation mark makes a word count more
    triggers: list[str] = Field(default_factory=list, max_length=300)
    procedure: str = Field(max_length=200_000)
    mode: Mode = "code"
    scope: Scope = "workspace"


class ImportSkillRequest(BaseModel):
    """A folder with a SKILL.md, or a Markdown file."""

    path: str = Field(min_length=1, max_length=4_000)


class SwitchSkillRequest(BaseModel):
    """Whether the app may choose the skill."""

    enabled: bool


class TrySkillsRequest(BaseModel):
    """A message to find the skill for. Nothing is sent to a model."""

    text: str = Field(max_length=200_000)
    # The conversation it will be sent in. A new one has none yet, so the rest describes it
    session_id: str | None = None
    chat_only: bool = False
    web_enabled: bool = False


class SkillMatch(BaseModel):
    """A skill that fits a message, and which words made it fit."""

    name: str
    reasons: list[str]
    tokens: int


class ConstitutionResponse(BaseModel):
    """The rules that are always on, and what they cost."""

    text: str
    tokens: int


class TrySkillsResponse(BaseModel):
    """The skills a message would get, and the runners-up."""

    chosen: list[SkillMatch]
    others: list[SkillMatch]
    # It is answered with an animation, and then no skill is needed
    animation: bool = False


def build_skill_router(
    cfg: HarnessConfig,
    store: SessionStore,
    layout: WorkspaceLayout,
    get_adapter: Callable[[ProviderType], BaseProviderAdapter],
) -> APIRouter:
    """Create the routes for skills."""
    router = APIRouter()

    def _layout(workspace_root: str | None) -> WorkspaceLayout:
        if not workspace_root:
            return layout
        return WorkspaceLayout(Path(workspace_root).expanduser().resolve(), cfg.global_config_dir)

    @router.get("/skills", response_model=list[SkillDocument])
    async def list_skills(workspace_root: str | None = Query(default=None)) -> list[SkillDocument]:
        """List all skills that can be used in a project."""
        return list(SkillRegistry.load_all(_layout(workspace_root), cfg.disabled_skills).values())

    @router.get("/skills/constitution", response_model=ConstitutionResponse)
    async def constitution() -> ConstitutionResponse:
        """Return the rules that every model gets, in every mode."""
        return ConstitutionResponse(text=CONSTITUTION, tokens=estimate_tokens(CONSTITUTION))

    @router.post("/skills/try", response_model=TrySkillsResponse)
    async def try_skills(
        body: TrySkillsRequest, workspace_root: str | None = Query(default=None)
    ) -> TrySkillsResponse:
        """Show which skills a message would get."""
        session = await store.get_session(body.session_id) if body.session_id else None
        if session is not None:
            workspace_root = session.workspace_root
            messages = await store.get_active_messages(session.id)
            models = [m.model_id for m in messages if m.role == "assistant" and m.model_id]
            now = Situation(
                chat_only=session.chat_only,
                web_enabled=session.web_enabled,
                has_archives=bool(await store.list_archive_chunks(session.id)),
                model_switched=bool(models) and models[-1] != session.active_model_id,
                recent_error=last_step_failed(await store.get_recent_steps(session.id, limit=1)),
            )
        else:
            workspace_root = str(cfg.chats_dir) if body.chat_only else workspace_root
            now = Situation(chat_only=body.chat_only, web_enabled=body.web_enabled)
        if now.chat_only and asks_for_animation(body.text):
            return TrySkillsResponse(chosen=[], others=[], animation=True)
        skills = SkillRegistry.load_all(_layout(workspace_root), cfg.disabled_skills)
        chosen = choose_skills(body.text, skills, now, most=cfg.max_skills)
        names = [r.skill.name for r in chosen]
        others = [m for m in rank_skills(body.text, skills.values(), now) if m.skill.name not in names]
        return TrySkillsResponse(
            chosen=[
                SkillMatch(name=r.skill.name, reasons=r.reason.removeprefix("Fits: ").split(", "), tokens=r.skill.tokens)
                for r in chosen
            ],
            others=[
                SkillMatch(name=m.skill.name, reasons=m.reasons[:4], tokens=m.skill.tokens) for m in others[:2]
            ],
        )

    @router.post("/skills/import", response_model=SkillDocument)
    async def import_skill(body: ImportSkillRequest) -> SkillDocument:
        """Copy a skill made for another tool into the user's own skills."""
        try:
            return SkillRegistry.import_skill(layout, Path(body.path))
        except SkillError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.put("/skills/{name}", response_model=SkillDocument)
    async def save_skill(
        name: str, body: SaveSkillRequest, workspace_root: str | None = Query(default=None)
    ) -> SkillDocument:
        """Save a skill. A copy with the name of a built-in one is used in its place."""
        try:
            return SkillRegistry.save_skill(_layout(workspace_root), name, **body.model_dump())
        except SkillError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.delete("/skills/{name}")
    async def delete_skill(
        name: str, workspace_root: str | None = Query(default=None)
    ) -> dict[str, bool]:
        """Delete one of the user's own skills."""
        try:
            SkillRegistry.delete_skill(_layout(workspace_root), name)
        except SkillError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"deleted": True}

    @router.put("/skills/{name}/enabled")
    async def switch_skill(name: str, body: SwitchSkillRequest) -> dict[str, bool]:
        """Let the app choose a skill, or keep it from being chosen."""
        others = [n for n in cfg.disabled_skills if n != name]
        cfg.disabled_skills = others if body.enabled else [*others, name]
        cfg.save_user_settings()
        return {"enabled": body.enabled}

    @router.post("/sessions/{session_id}/skill-draft")
    async def draft_skill(session_id: str) -> StreamingResponse:
        """Let the session's model write a skill from what was done. The text arrives as it is written."""
        session = await store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Session not found")
        rows = [r.message for r in await store.get_all_messages(session_id) if r.message.role != "tool"]
        said = [f"{m.role.upper()}: {m.content.strip()[:1500]}" for m in rows if m.content.strip()]
        if len(said) < 2:
            raise HTTPException(status_code=409, detail="There is nothing in this session to learn from yet.")
        steps = await store.get_recent_steps(session_id, limit=20)
        done = [f"{s.action} {s.target}: {s.status}" for s in steps]
        text = "\n\n".join([*said, "Steps:", *done])
        request = ProviderRequest(
            model_id=session.active_model_id,
            messages=[{"role": "user", "content": _DRAFT_PROMPT + text[-_DRAFT_CHARS:]}],
            max_tokens=320,
            extra_body=ModelDialectRegistry.build_reasoning_extra_body(
                session.active_model_id, session.reasoning_mode, reasoning_level="off"
            ),
            session_id=session.id,
        )

        async def write() -> AsyncIterator[str]:
            async for chunk in get_adapter(session.provider).stream_chat(request):
                if chunk.content_delta:
                    yield chunk.content_delta

        # Wait for the first words, so that an error becomes a message and not a part of the skill
        written = write()
        try:
            first = await anext(written, "")
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if not first:
            raise HTTPException(status_code=502, detail="The model wrote nothing. Try it again.")

        async def answer() -> AsyncIterator[str]:
            yield first
            try:
                async for text in written:
                    yield text
            except ProviderError:
                return  # what is there so far can be edited and saved

        return StreamingResponse(answer(), media_type="text/plain; charset=utf-8")

    return router
