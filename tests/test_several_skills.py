"""A message with several tasks gets a skill for each, and none that contradicts another."""

from pathlib import Path

import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.loop import AgentLoop
from harnass.engine.skill_choice import choose_skills
from harnass.engine.skill_router import Situation
from harnass.engine.skills import SkillRegistry, builtin_skills
from harnass.models import LoadedModelInfo
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.storage import SessionStore, WorkspaceLayout


def _names(text: str, wanted: tuple[str, ...] = (), most: int = 5, **now: bool) -> list[str]:
    return [r.skill.name for r in choose_skills(text, builtin_skills(), Situation(**now), wanted, most)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("refactor the parser and write tests for it", ["safe-edit", "write-tests"]),
        ("my snake game gets slow when the snake is long", ["faster", "web-and-games"]),
        ("clean up the utils, write a readme and deploy it to vercel", ["many-tasks", "safe-edit", "write-docs", "ship-it"]),
        # The new thing says itself how to begin
        ("make a snake game, add sound, add a menu and a high score", ["many-tasks", "web-and-games"]),
        # "Change nothing" would keep a small model from the second task
        ("explain how the login works and write tests for it", ["write-tests"]),
        # Two ways to repair the same thing would contradict each other
        ("the app crashes and shows the wrong total", ["wrong-result"]),
        # "Fix it" is no task of its own
        ("the docs are outdated, update them", ["write-docs"]),
        ("rename getUser to fetchUser everywhere", ["safe-edit"]),
        ("thanks, looks good", []),
    ],
)
def test_each_task_gets_its_skill(text: str, expected: list[str]) -> None:
    assert _names(text) == expected


def test_never_more_than_the_user_allows() -> None:
    text = "add login with google, store the users in postgres, refactor the menu, write tests, update the readme and deploy it"
    everything = _names(text, most=10)
    assert len(everything) > 5 and everything[0] == "many-tasks"
    for most in (1, 2, 3, 5):
        fewer = _names(text, most=most)
        assert len(fewer) == most and [n for n in everything if n in fewer] == fewer
    # Chat gets one, as before
    assert len(_names("translate this and summarize it: hola", chat_only=True)) <= 1


def test_several_chosen_by_hand() -> None:
    assert _names("hi", ("faster", "web-and-games", "faster")) == ["faster", "web-and-games"]
    assert _names("hi", ("faster", "nothing-like-this")) == ["faster"]
    assert _names("fix this error", ("none",)) == []
    assert len(_names("hi", tuple(builtin_skills()), most=3)) == 3


def test_two_skills_of_the_user_can_come_together(tmp_path: Path) -> None:
    layout = WorkspaceLayout(tmp_path / "project", tmp_path / "global")
    layout.workspace_root.mkdir()
    layout.ensure_initialized()
    SkillRegistry.save_skill(layout, "routes", "Ask first.", triggers=["endpoint"])
    SkillRegistry.save_skill(layout, "invoices", "Ask the accountant.", triggers=["invoice"])
    chosen = choose_skills("add an endpoint for an invoice", SkillRegistry.load_all(layout), Situation())
    assert {r.skill.name for r in chosen} == {"routes", "invoices"}


class _Quiet(BaseProviderAdapter):
    def __init__(self) -> None:
        self.requests: list[ProviderRequest] = []

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        self.requests.append(request)
        yield ProviderStreamChunk(content_delta="Which parser do you mean?")


async def test_the_model_reads_what_each_skill_is_for(tmp_path: Path) -> None:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "global")
    layout = WorkspaceLayout(tmp_path, config.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    model = _Quiet()
    try:
        loop = AgentLoop(config=config, layout=layout, store=store, adapter=model)
        session = await store.create_session(
            workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="m"
        )

        async def say(text: str, skill: str | None = None) -> list[str]:
            events = [e async for e in loop.run_turn(session=session, user_text=text, forced_skill=skill)]
            return [e.data["name"] for e in events if e.type == "skill_routed"]

        assert await say("refactor the parser and write tests for it") == ["safe-edit", "write-tests"]
        sent = model.requests[0].messages[1]["content"]
        assert '[SKILL: safe-edit] for "refactor the parser" (only advice, skip what does not fit)' in sent
        assert '[SKILL: write-tests] for "write tests for it"' in sent
        # What the model has read once in a conversation is not sent again, only what is new
        assert await say("refactor the lexer and write a readme") == ["write-docs"]
        assert await say("go on", skill="faster,security-check") == ["faster", "security-check"]
        answers = [r.message for r in await store.get_all_messages(session.id) if r.message.role == "assistant"]
        assert answers[0].routed_skill == "safe-edit,write-tests"
    finally:
        await store.close()
