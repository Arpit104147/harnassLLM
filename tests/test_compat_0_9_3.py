"""What 0.9.3 and the present main saved still opens with the code of today, with every value kept.

The files in tests/fixtures/compat were written by the app itself, see make_fixtures.py there. Every later
change has to keep these tests passing: a user who updates keeps their settings, chats and long jobs.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from harnass.config import USER_SETTINGS, HarnessConfig, ProviderType, RolloverMode
from harnass.engine.job import SavedJob
from harnass.engine.rule_check import RuleBook
from harnass.models import CloudUse
from harnass.storage import SessionStore, WorkspaceLayout

FIXTURES = Path(__file__).parent / "fixtures" / "compat"
VERSIONS = ["0.9.3", "main"]
SESSION_ID = "s_compat0001"
SETTINGS = {
    "settings_auto_archive.json": ("auto", "archive"),
    "settings_ask_fast_compress.json": ("ask", "fast_compress"),
    "settings_off.json": ("off", "fast_compress"),
}


def _settings_in(folder: Path, version: str, name: str, *, more: dict[str, object] | None = None) -> dict[str, object]:
    """Put a saved settings file where the app looks for it, and return what it holds."""
    saved = json.loads((FIXTURES / version / name).read_text("utf-8"))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settings.json").write_text(json.dumps(saved | (more or {}), indent=2), encoding="utf-8")
    return saved


# ------------------------------------------------------------------ settings


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize("name", list(SETTINGS))
def test_saved_settings_keep_every_value(tmp_path: Path, version: str, name: str) -> None:
    saved = _settings_in(tmp_path, version, name)
    cfg = HarnessConfig.load_with_user_settings(global_config_dir=tmp_path)

    assert cfg.problem == ""
    now = cfg.model_dump(mode="json")
    for key, value in saved.items():
        if key in USER_SETTINGS:  # a setting that a later version dropped is no longer read
            assert now[key] == value, key
    mode, strategy = SETTINGS[name]
    assert cfg.rollover_mode == RolloverMode(mode)
    assert cfg.auto_rollover_strategy == strategy
    assert cfg.explore_tool is False
    assert cfg.max_steps_per_turn == 42 and cfg.online_max_steps == 24
    assert cfg.soft_token_cap == 12_000 and cfg.online_token_cap == 30_000
    assert cfg.disabled_skills == ["compat-skill"]


def test_settings_of_0_9_3_get_the_standard_for_what_came_later(tmp_path: Path) -> None:
    saved = _settings_in(tmp_path, "0.9.3", "settings_auto_archive.json")
    assert not {"verification_level", "browser_tool", "repair_max_tries"} & saved.keys()  # 0.9.3 did not write them
    cfg = HarnessConfig.load_with_user_settings(global_config_dir=tmp_path)
    fields = HarnessConfig.model_fields
    assert cfg.verification_level == fields["verification_level"].default
    assert cfg.browser_tool == fields["browser_tool"].default
    assert cfg.repair_max_tries == fields["repair_max_tries"].default


def test_settings_of_main_keep_the_newer_values(tmp_path: Path) -> None:
    _settings_in(tmp_path, "main", "settings_off.json")
    cfg = HarnessConfig.load_with_user_settings(global_config_dir=tmp_path)
    assert cfg.verification_level == "deep"
    assert cfg.browser_tool is True
    assert cfg.repair_max_tries == 4


@pytest.mark.parametrize("version", VERSIONS)
def test_saving_again_keeps_old_and_unknown_settings(tmp_path: Path, version: str) -> None:
    future = {"setting_of_a_later_version": {"on": True, "level": 3}, "another_new_one": "x"}
    saved = _settings_in(tmp_path, version, "settings_ask_fast_compress.json", more=future)
    cfg = HarnessConfig.load_with_user_settings(global_config_dir=tmp_path)
    assert cfg.rollover_mode == RolloverMode.ASK

    cfg.max_skills = 3
    written = json.loads(cfg.save_user_settings().read_text("utf-8"))
    for key, value in future.items():
        assert written[key] == value
    for key, value in saved.items():
        assert written[key] == (3 if key == "max_skills" else value), key


def test_values_a_later_version_may_write_do_not_stop_the_app(tmp_path: Path) -> None:
    _settings_in(tmp_path, "main", "settings_auto_archive.json", more={
        "auto_rollover_strategy": "smart_compress",  # a strategy that a later version may add
        "verification_level": "ultra",
        "rollover_mode": "sometimes",
    })
    cfg = HarnessConfig.load_with_user_settings(global_config_dir=tmp_path)
    assert cfg.auto_rollover_strategy in ("smart_compress", "archive")
    assert cfg.verification_level in ("ultra", "balanced")
    assert cfg.rollover_mode in (RolloverMode.AUTO, "sometimes")
    assert cfg.explore_tool is False  # what was right stays


# ------------------------------------------------------------------ the saved chat


def _copy_of_db(tmp_path: Path, version: str) -> Path:
    db = tmp_path / "sessions.db"
    shutil.copyfile(FIXTURES / version / "sessions.db", db)
    return db


async def _check_chat(store: SessionStore) -> None:
    session = await store.get_session(SESSION_ID)
    assert session is not None
    assert session.title == "Compat chat"
    assert session.provider == ProviderType.LM_STUDIO
    assert session.active_model_id == "qwen-compat"
    assert session.rollover_mode == RolloverMode.ASK
    assert session.web_enabled is True and session.pinned is True
    assert session.compressed_summary == "The user wants a login page."
    assert session.compressed_summary_mode == "fast"
    assert session.last_prompt_tokens == 1234

    messages = await store.get_all_messages(SESSION_ID)
    assert [m.message.role for m in messages] == ["user", "assistant", "tool", "assistant", "user"]
    assert [m.turn_index for m in messages] == [1, 1, 1, 1, 2]
    call = messages[1].message.tool_calls[0]
    assert (call.id, call.name, call.arguments) == ("call_1", "read_file", {"path": "login.py"})
    assert messages[1].message.thinking == "Look first"
    assert messages[2].message.tool_call_id == "call_1"
    assert messages[4].message.content == "Now the password check, ünïcode ok"
    assert len(await store.get_active_messages(SESSION_ID)) == 5

    steps = await store.get_all_steps(SESSION_ID)
    assert [(s.action, s.target, s.status) for s in steps] == [("read_file", "login.py", "OK")]
    memories = await store.list_memories()
    assert [(m["content"], m["category"]) for m in memories] == [("The user prefers pytest.", "preference")]


@pytest.mark.parametrize("version", VERSIONS)
async def test_saved_chat_opens_with_everything_in_it(tmp_path: Path, version: str) -> None:
    store = SessionStore(_copy_of_db(tmp_path, version))
    await store.initialize()
    try:
        await _check_chat(store)
        # What came after 0.9.3 works on the old file too
        await store.add_cloud_use(CloudUse(session_id=SESSION_ID, model_id="cloud/x", read_tokens=5, estimated=True))
        assert (await store.session_cloud_use(SESSION_ID))[0]["estimated_requests"] == 1
        await store.add_check_result(SESSION_ID, 2, outcome="passed", good=True)
        assert [r["outcome"] for r in await store.check_results(SESSION_ID)] == ["passed"]
    finally:
        await store.close()
    store = SessionStore(tmp_path / "sessions.db")  # and once more, now that it was changed
    await store.initialize()
    try:
        await _check_chat(store)
    finally:
        await store.close()


@pytest.mark.parametrize("version", VERSIONS)
async def test_saved_chat_with_columns_of_a_later_version_still_opens(tmp_path: Path, version: str) -> None:
    db = _copy_of_db(tmp_path, version)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("ALTER TABLE sessions ADD COLUMN later_setting TEXT NOT NULL DEFAULT 'x'")
        conn.execute("ALTER TABLE messages ADD COLUMN later_note TEXT NOT NULL DEFAULT ''")
        conn.execute("CREATE TABLE later_table (id INTEGER PRIMARY KEY, what TEXT)")
        conn.commit()
    store = SessionStore(db)
    await store.initialize()
    try:
        await _check_chat(store)
        await store.update_session_settings(SESSION_ID, title="Renamed")
        assert (await store.get_session(SESSION_ID)).title == "Renamed"
    finally:
        await store.close()


async def test_values_a_later_version_may_save_in_a_chat_do_not_stop_it(tmp_path: Path) -> None:
    db = _copy_of_db(tmp_path, "main")
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE sessions SET rollover_mode = 'sometimes', compressed_summary_mode = 'smart',"
                     " reasoning_mode = 'later', terminal_mode = 'later'")
        conn.commit()
    store = SessionStore(db)
    await store.initialize()
    try:
        session = await store.get_session(SESSION_ID)
        assert session is not None
        assert session.rollover_mode == RolloverMode.AUTO
        assert session.compressed_summary_mode in ("", "smart")
        assert [s.id for s in await store.list_sessions()] == [SESSION_ID]
    finally:
        await store.close()


# ------------------------------------------------------------------ the long job and the requirements


def _layout_with_saved(tmp_path: Path, version: str, *, change: dict[str, object] | None = None) -> WorkspaceLayout:
    layout = WorkspaceLayout(tmp_path / "project", tmp_path / "config")
    folder = layout.sessions_dir / SESSION_ID
    folder.mkdir(parents=True)
    for name in ("job.json", "rules.json"):
        data = json.loads((FIXTURES / version / "session" / name).read_text("utf-8"))
        if change and name in change:
            change[name](data)  # type: ignore[operator]
        (folder / name).write_text(json.dumps(data), encoding="utf-8")
    return layout


def _check_job(saved: SavedJob | None) -> None:
    assert saved is not None
    job = saved.job
    assert job.session_id == SESSION_ID and job.goal == "Build a login page with tests"
    assert job.status == "failed" and job.check_command == "pytest -q" and job.worked_seconds == 640
    assert [t.status for t in job.tasks] == ["done", "failed", "open"]
    assert [t.tries for t in job.tasks] == [1, 3, 0]
    first = job.tasks[0]
    assert first.save_point is not None and (first.save_point.id, first.save_point.kind) == ("p1", "edits")
    assert first.result == "Added the form" and first.check == "3 passed"
    assert saved.before is not None and saved.before.failing == ["tests/test_login.py::test_short"]
    assert saved.first_turns == {job.tasks[0].id: 1, job.tasks[1].id: 3}
    assert job.next_task is job.tasks[1]


@pytest.mark.parametrize("version", VERSIONS)
def test_saved_long_job_opens_as_it_was(tmp_path: Path, version: str) -> None:
    layout = _layout_with_saved(tmp_path, version)
    saved = SavedJob.load(layout, SESSION_ID)
    _check_job(saved)
    assert saved.job.most_tries >= 1  # 0.9.3 did not save it, so the standard counts
    saved.save(layout)  # and written again by today's code, it is still the same job
    _check_job(SavedJob.load(layout, SESSION_ID))


def _add_later_fields(data: dict) -> None:
    data["job"]["later_field"] = {"a": 1}
    for task in data["job"]["tasks"]:
        task["later_list"] = ["x"]
    data["later_top"] = True


@pytest.mark.parametrize("version", VERSIONS)
def test_saved_long_job_with_fields_of_a_later_version_still_opens(tmp_path: Path, version: str) -> None:
    layout = _layout_with_saved(tmp_path, version, change={"job.json": _add_later_fields})
    _check_job(SavedJob.load(layout, SESSION_ID))


def _add_later_rule_fields(data: dict) -> None:
    for rule in data["rules"]:
        rule["later_field"] = "x"
        for proof in rule.get("evidence", []):
            proof["later_field"] = 1
    data["later_list"] = []


@pytest.mark.parametrize("later", [False, True])
@pytest.mark.parametrize("version", VERSIONS)
def test_saved_requirements_keep_their_order_and_evidence(tmp_path: Path, version: str, later: bool) -> None:
    layout = _layout_with_saved(tmp_path, version, change={"rules.json": _add_later_rule_fields} if later else None)
    book = RuleBook.load(RuleBook.path_of(layout, SESSION_ID))
    items = book.checklist()
    assert [item["id"] for item in items] == ["R1", "R2", "R3"]
    assert items[0]["text"] == "The form has an email field"
    assert items[1]["about"] == "Build a login page"
    assert book.files == ["login.py"] and book.made == ["login.py"]
    if version == "main":  # 0.9.3 kept no evidence yet
        assert items[0]["status"] == "verified"
        assert items[0]["evidence"][0]["text"] == "tests/test_login.py::test_email passed"
    assert {item["status"] for item in items[1:]} == {"pending"}
