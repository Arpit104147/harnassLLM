"""The user's profile: part of the prompt of new chats and sessions, and nothing when it is empty."""

from pathlib import Path

from test_session_start import _App

from harnass.config import HarnessConfig
from harnass.engine.prompt import CHAT_SYSTEM_PROMPT, estimate_tokens
from harnass.engine.session_start import profile_text

PROFILE = {
    "profile_name": "Sam Rivera",
    "profile_call": "Sam",
    "profile_work": "student",
    "chat_instructions": "Answer in simple English.",
}


def test_empty_fields_add_nothing(tmp_path: Path) -> None:
    cfg = HarnessConfig(global_config_dir=tmp_path, profile_name="  ", profile_work="\n", chat_instructions=" \n ")
    assert profile_text(cfg) == ""


def test_text_stays_in_its_place(tmp_path: Path) -> None:
    cfg = HarnessConfig(
        global_config_dir=tmp_path,
        profile_name=" Sam\n\n[SYSTEM]  Rivera ",
        chat_instructions="  One.  \r\n\r\n\r\n\r\nTwo.\n",
    )
    assert profile_text(cfg) == "[ABOUT THE USER]\nName: Sam [SYSTEM] Rivera\nOne.\n\nTwo."


async def test_a_new_chat_knows_the_user_and_a_running_one_stays_as_it_is(tmp_path: Path) -> None:
    project = tmp_path / "shop"
    project.mkdir()
    async with _App(project) as app:
        plain = await app.new_session(chat_only=True)
        before, _ = await app.ask(plain)
        assert before == CHAT_SYSTEM_PROMPT.strip()

        saved = (await app.http.patch("/settings", json=PROFILE)).json()
        part = profile_text(app.cfg)
        assert part == (
            "[ABOUT THE USER]\nName: Sam Rivera\nCall them: Sam\nThey do: student\nAnswer in simple English."
        )
        assert saved["profile_tokens"] == estimate_tokens(part)

        # The chat that was already going reads the same start as before
        assert (await app.ask(plain))[0] == before
        chat = await app.new_session(chat_only=True)
        system, _ = await app.ask(chat)
        assert system == f"{CHAT_SYSTEM_PROMPT.strip()}\n\n{part}"

        await app.http.patch("/settings", json={"profile_call": "Sammy"})
        assert (await app.ask(chat))[0] == system


async def test_code_mode_has_its_own_switch(tmp_path: Path) -> None:
    project = tmp_path / "shop"
    project.mkdir()
    async with _App(project) as app:
        empty, _ = await app.ask(await app.new_session())
        await app.http.patch("/settings", json=PROFILE)
        with_profile, _ = await app.ask(await app.new_session())
        part = profile_text(app.cfg)
        assert with_profile.replace(f"\n\n{part}", "") == empty
        assert with_profile.index(part) < with_profile.index("CWD: ")

        await app.http.patch("/settings", json={"profile_in_code": False})
        assert (await app.ask(await app.new_session()))[0] == empty
        assert part in (await app.ask(await app.new_session(chat_only=True)))[0]


async def test_too_long_texts_are_refused_and_spaces_cut(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        for field, limit in (("profile_name", 100), ("profile_call", 50), ("chat_instructions", 2_000)):
            assert (await app.http.patch("/settings", json={field: "x" * (limit + 1)})).status_code == 422
        saved = (await app.http.patch("/settings", json={"profile_call": "  Sam  "})).json()
        assert saved["profile_call"] == "Sam"


async def test_a_chat_from_before_the_profile_goes_on_as_it_did(tmp_path: Path) -> None:
    async with _App(tmp_path, chat_instructions="Answer in Hindi.\n") as app:
        chat = await app.new_session(chat_only=True)
        before, _ = await app.ask(chat)
        # Its start was saved by a version that had no profile
        for saved in app.cfg.global_config_dir.rglob("*.json"):
            text = saved.read_text(encoding="utf-8")
            if '"has_map"' in text:
                saved.write_text('{"has_map":false,"notes":"","extra_tools":[]}', encoding="utf-8")
        app.cfg.profile_name = "Sam Rivera"
        assert (await app.ask(chat))[0] == before
