"""Prompt Creator: a prompt for another model is the answer, and not the work that the prompt describes."""

from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig
from harnass.engine.skill_choice import choose_skills
from harnass.engine.skill_router import Situation
from harnass.engine.skills import SkillRegistry, builtin_skills
from harnass.server import create_app
from harnass.storage import WorkspaceLayout


def _names(
    text: str, skills=None, wanted: tuple[str, ...] = (), most: int = 5, **now: bool
) -> list[str]:
    found = builtin_skills() if skills is None else skills
    return [
        r.skill.name for r in choose_skills(text, found, Situation(**now), wanted, most)
    ]


WANTS_A_PROMPT = [
    "give me a prompt to build a 3D game",
    "create a detailed prompt for Claude Code",
    "improve my existing prompt",
    "write a benchmark prompt for local LLMs",
    "generate a system prompt for an AI agent",
    "make this prompt more detailed",
    "give me a prompt for fixing this repository",
    "prompt only; do not implement anything",
    # Typos and Hinglish
    "giv me a promt for a recipe app",
    "pls write propmt for gpt so it makes a quiz game",
    "ek detailed prompt likh do flutter app ke liye",
    "this prompt is so weak, make it stronger",
]

NO_PROMPT_WANTED = [
    "build a 3D game",
    "fix the prompt router",
    "implement prompt caching in this project",
    "explain how prompting works",
    "edit the existing prompt-handling code",
    "make the system prompt shorter in engine/prompt.py",
    "the prompt_tokens count in the stats page is wrong",
    "ask for confirmation with a prompt before deleting a file",
    "how do i write good prompts",
    "```python\nprompt = render(task)\nreply = model(prompt)\n```\nwhy does this raise TypeError",
    "Traceback (most recent call last):\n  File \"run.py\", line 9\nKeyError: 'prompt'\nfix it",
]


def test_the_skill_is_short_and_works_in_code_and_chat() -> None:
    skill = builtin_skills()["prompt-creator"]
    assert skill.title == "Prompt Creator" and skill.mode == "any" and not skill.changes
    assert skill.group in ("Chat", "Plan") and skill.tokens <= 115
    assert len(skill.examples) >= 5
    # It writes the prompt, and does not do the task in it
    assert "not the task" in skill.procedure and "standalone prompt" in skill.procedure


@pytest.mark.parametrize("chat", [False, True])
@pytest.mark.parametrize("text", WANTS_A_PROMPT)
def test_who_asks_for_a_prompt_gets_only_the_prompt_creator(
    text: str, chat: bool
) -> None:
    assert _names(text, chat_only=chat) == ["prompt-creator"]


@pytest.mark.parametrize("chat", [False, True])
@pytest.mark.parametrize("text", NO_PROMPT_WANTED)
def test_work_on_prompts_in_code_is_no_prompt_to_write(text: str, chat: bool) -> None:
    assert "prompt-creator" not in _names(text, chat_only=chat)


@pytest.mark.parametrize(
    "text",
    [
        "give me a prompt that says: build a chess game and fix the tests",
        "write a prompt for claude code to add login, write tests, update the readme and deploy it",
        "1. make a snake game 2. add sound 3. put it on github pages. turn this list into a prompt for codex",
        "I'm making a Unity game. Give me a prompt for adding multiplayer, saving and a menu",
    ],
)
def test_the_tasks_inside_the_prompt_bring_no_skills_for_doing_them(text: str) -> None:
    """Steps for building would be followed by the model here, instead of written into the prompt."""
    assert _names(text) == ["prompt-creator"]


def test_a_prompt_beside_real_work_keeps_both() -> None:
    assert _names(
        "fix the login crash and then give me a prompt for writing the docs"
    ) == [
        "debug-verify",
        "prompt-creator",
    ]
    assert "prompt-creator" not in _names("build a chess game and fix the tests")


def test_chosen_by_hand_and_switched_off(tmp_path: Path) -> None:
    layout = WorkspaceLayout(tmp_path / "project", tmp_path / "global")
    layout.workspace_root.mkdir()
    layout.ensure_initialized()
    off = SkillRegistry.load_all(layout, ["prompt-creator"])
    assert not off["prompt-creator"].enabled
    # Switched off, it is never chosen, and the tasks of the prompt bring nothing else either
    assert _names("give me a prompt to build a 3D game and fix the tests", off) == []
    assert _names("give me a prompt to build a 3D game", off, chat_only=True) == []
    # By hand it comes anyway, in both modes, as `/prompt-creator` sends it
    for chat in (False, True):
        assert _names(
            "a shop with a cart", off, ("prompt-creator",), chat_only=chat
        ) == ["prompt-creator"]
    assert _names("build a 3D game", wanted=("prompt-creator",)) == ["prompt-creator"]
    assert _names("give me a prompt to build a 3D game", wanted=("none",)) == []
    # The user's own words for one of their skills win
    SkillRegistry.save_skill(
        layout,
        "my-prompts",
        description="My way to write prompts.",
        procedure="1. Short.",
        triggers=["prompt for claude"],
    )
    own = SkillRegistry.load_all(layout)
    assert _names("write a prompt for claude to make a game", own)[0] == "my-prompts"


async def test_the_skills_screen_lists_it_and_tries_it(tmp_path: Path) -> None:
    config = HarnessConfig(
        workspace_root=tmp_path,
        global_config_dir=tmp_path / "global",
        auto_index_graph=False,
    )
    app = create_app(config)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://t") as c,
    ):
        listed = {s["name"]: s for s in (await c.get("/skills")).json()}
        shown = listed["prompt-creator"]
        assert (
            shown["title"] == "Prompt Creator"
            and shown["mode"] == "any"
            and shown["enabled"]
        )
        for chat in (False, True):
            tried = (
                await c.post(
                    "/skills/try",
                    json={
                        "text": "give me a prompt to build a 3D game",
                        "chat_only": chat,
                    },
                )
            ).json()
            assert [m["name"] for m in tried["chosen"]] == ["prompt-creator"]
        await c.put("/skills/prompt-creator/enabled", json={"enabled": False})
        off = (
            await c.post(
                "/skills/try", json={"text": "give me a prompt to build a 3D game"}
            )
        ).json()
        assert off["chosen"] == []
        await c.put("/skills/prompt-creator/enabled", json={"enabled": True})
