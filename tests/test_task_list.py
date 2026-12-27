"""The tasks of a message as a list: the app makes it, the model reads it, the chat ticks it off."""

from pathlib import Path

import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.loop import AgentLoop
from harnass.engine.task_list import for_model, tasks_of
from harnass.storage import SessionStore, WorkspaceLayout
from tests.test_several_skills import _Quiet


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            "Fix the login bug, add a dark mode and write tests.",
            ["Fix the login bug", "Add a dark mode", "Write tests"],
        ),
        ("1. Rename the app\n2. Change the logo\n3) Update README.md", ["Rename the app", "Change the logo", "Update README.md"]),
        ("please do: 1. rename the app 2. change the logo", ["Rename the app", "Change the logo"]),
        # What is wrong belongs to the first task
        ("The cart is empty after login. Fix it and add a test", ["The cart is empty after login, Fix it", "Add a test"]),
        ("the page is slow, add an index and cache the result", []),
        ("write tests, docs and a changelog", ["Write tests", "Write docs", "Write a changelog"]),
        ("rename getUser to fetchUser", []),
        ("the docs are outdated, update them", []),
        ("thanks", []),
    ],
)
def test_the_tasks_are_the_users_own_words(message: str, expected: list[str]) -> None:
    assert tasks_of(message) == expected


def test_one_big_thing_is_no_list() -> None:
    assert tasks_of("Build a chess game.\n" + "\n".join(f"- rule number {n}" for n in range(20))) == []
    assert tasks_of("build a shop " + "with many things " * 60 + ", add a cart and write tests") == []
    assert for_model([]) == ""
    long = tasks_of("- " + "a very long wish " * 20 + "\n- short")[0]
    assert len(long) <= 95 and long.endswith("...")


async def test_the_model_gets_the_list_and_the_chat_hears_of_it(tmp_path: Path) -> None:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "global")
    layout = WorkspaceLayout(tmp_path, config.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    model = _Quiet()
    try:
        loop = AgentLoop(config=config, layout=layout, store=store, adapter=model)

        async def lists(text: str, chat: bool = False) -> list[list[str]]:
            session = await store.create_session(
                workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="m", chat_only=chat
            )
            events = [e async for e in loop.run_turn(session=session, user_text=text)]
            return [e.data["items"] for e in events if e.type == "tasks"]

        text = "fix the login, add a dark mode and update the readme"
        assert await lists(text) == [["Fix the login", "Add a dark mode", "Update the readme"]]
        sent = model.requests[0].messages[1]["content"]
        assert "[TASKS]\n1. Fix the login\n2. Add a dark mode\n3. Update the readme\n" in sent and "Done: 1" in sent
        # No list for one task, for a question, and in Chat
        assert await lists("fix the login") == []
        assert await lists("how does the login work and who calls it?") == []
        assert await lists(text, chat=True) == []
    finally:
        await store.close()
