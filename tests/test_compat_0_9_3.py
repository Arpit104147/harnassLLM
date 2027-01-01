"""What 0.9.3, the main after it and 0.9.4 saved still opens with the code of today, with every value kept.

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

from harnass.config import USER_SETTINGS, HarnessConfig, ProviderType, ReasoningMode, RolloverMode, TerminalMode
from harnass.engine.job import SavedJob
from harnass.engine.memory import entry_from_row
from harnass.engine.rule_check import RuleBook
from harnass.models import CloudUse
from harnass.storage import SessionStore, WorkspaceLayout

FIXTURES = Path(__file__).parent / "fixtures" / "compat"
VERSIONS = ["0.9.3", "main", "0.9.4"]
SESSION_ID = "s_compat0001"
SETTINGS = {
    "settings_auto_archive.json": ("auto", "archive"),
    "settings_ask_fast_compress.json": ("ask", "fast_compress"),
    "settings_off.json": ("off", "fast_compress"),
}
# Settings of an older version that a later one dropped on purpose, each with the reason. Whoever renames or drops a
# setting has to write it here, and to look after the users who saved it
DROPPED: dict[str, str] = {}
# What a user types into the file. The app reads it and leaves it there, but has no switch for it
TYPED = {"browser_evidence"}


def _settings_in(folder: Path, version: str, name: str, *, more: dict[str, object] | None = None) -> dict[str, object]:
    """Put a saved settings file where the app looks for it, and return what it holds."""
    saved = json.loads((FIXTURES / version / name).read_text("utf-8"))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settings.json").write_text(json.dumps(saved | (more or {}), indent=2), encoding="utf-8")
    return saved


def _check_all_kept(saved: dict[str, object], cfg: HarnessConfig) -> None:
    lost = saved.keys() - set(USER_SETTINGS) - TYPED
    assert lost == DROPPED.keys(), f"saved by users and no longer read: {sorted(lost - DROPPED.keys())}"
    now = cfg.model_dump(mode="json")
    for key, value in saved.items():
        if key not in DROPPED:
            assert now[key] == value, key


# ------------------------------------------------------------------ settings


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize("name", list(SETTINGS))
def test_saved_settings_keep_every_value(tmp_path: Path, version: str, name: str) -> None:
    saved = _settings_in(tmp_path, version, name)
    cfg = HarnessConfig.load_with_user_settings(global_config_dir=tmp_path)

    assert cfg.problem == ""
    _check_all_kept(saved, cfg)
    mode, strategy = SETTINGS[name]
    assert cfg.rollover_mode == RolloverMode(mode)
    assert cfg.auto_rollover_strategy == strategy
    assert cfg.explore_tool is False
    assert cfg.max_steps_per_turn == 42 and cfg.online_max_steps == 24
    assert cfg.soft_token_cap == 12_000 and cfg.online_token_cap == 30_000
    assert cfg.disabled_skills == ["compat-skill"]


@pytest.mark.parametrize("version", VERSIONS)
def test_every_setting_a_user_changed_keeps_its_value(tmp_path: Path, version: str) -> None:
    saved = _settings_in(tmp_path, version, "settings_all_changed.json")
    cfg = HarnessConfig.load_with_user_settings(global_config_dir=tmp_path)
    assert cfg.problem == ""
    _check_all_kept(saved, cfg)
    # A lost value would look right if it were the standard one
    standard = HarnessConfig(global_config_dir=tmp_path / "new").model_dump(mode="json")
    same = [key for key, value in saved.items() if standard.get(key) == value]
    assert same == [], "these need another value in make_fixtures.py"
    # A few by name, as the user sees them
    assert (cfg.profile_name, cfg.second_look, cfg.terminal_mode) == ("compat profile_name", False, TerminalMode.BASIC)
    assert cfg.saved_workspaces == ["/compat/project"] and cfg.cloud_keys == {"openrouter": "compat-key"}


def test_settings_of_0_9_3_get_the_standard_for_what_came_later(tmp_path: Path) -> None:
    saved = _settings_in(tmp_path, "0.9.3", "settings_auto_archive.json")
    assert not {"verification_level", "browser_tool", "repair_max_tries"} & saved.keys()  # 0.9.3 did not write them
    cfg = HarnessConfig.load_with_user_settings(global_config_dir=tmp_path)
    fields = HarnessConfig.model_fields
    assert cfg.verification_level == fields["verification_level"].default
    assert cfg.browser_tool == fields["browser_tool"].default
    assert cfg.repair_max_tries == fields["repair_max_tries"].default


@pytest.mark.parametrize("version", VERSIONS[1:])
def test_settings_after_0_9_3_keep_the_newer_values(tmp_path: Path, version: str) -> None:
    _settings_in(tmp_path, version, "settings_off.json")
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


def _copy_of_db(tmp_path: Path, version: str, name: str = "sessions.db") -> Path:
    db = tmp_path / "sessions.db"
    shutil.copyfile(FIXTURES / version / name, db)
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


# ------------------------------------------------------------------ shortened chats, spaces, costs and memories

# What each chat of `chats.db` was made with, see make_fixtures.py
CHATS: dict[str, dict[str, object]] = {
    "s_auto_code": {
        "provider": ProviderType.LLAMA_CPP, "rollover_mode": RolloverMode.AUTO, "terminal_mode": TerminalMode.ACCEPT_EDITS,
        "reasoning_mode": ReasoningMode.THINK, "shell_enabled": True, "worktree_branch": "harnass/compat-1",
        "worktree_base_root": "/compat/project", "chat_only": False, "compressed_summary_mode": "llm",
    },
    "s_off_chat": {
        "provider": ProviderType.OPENAI_COMPAT, "rollover_mode": RolloverMode.OFF, "chat_only": True, "space_id": "sp_compat",
        "web_enabled": True, "reasoning_level": "high", "compressed_summary_mode": "fast", "pinned": True,
        "online_context_length": 65_536,
    },
    "s_ask_research": {
        "provider": ProviderType.UNSLOTH_STUDIO, "rollover_mode": RolloverMode.ASK, "research": True,
        "data_analysis_enabled": True, "preserve_thinking": True, "compressed_summary_mode": "llm",
        "terminal_mode": TerminalMode.ADVANCED,
    },
}  # fmt: skip


async def _check_shortened_chat(store: SessionStore, sid: str, number: int) -> None:
    session = await store.get_session(sid)
    assert session is not None
    assert {key: getattr(session, key) for key in CHATS[sid]} == CHATS[sid]
    assert (session.title, session.active_model_id) == (f"Chat {number}, ünïcode", f"model-{number}")
    assert (session.workspace_root, session.last_prompt_tokens) == ("/compat/project", 1000 + number)
    assert (session.compressed_summary, session.active_handoff_note) == (f"Summary of {sid}", f"Handoff of {sid}")
    assert session.auto_rollover_strategy == ""  # as in the settings

    rows = await store.get_all_messages(sid)
    assert [(r.turn_index, r.message.role) for r in rows] == [
        (turn, role) for turn in (1, 2, 3) for role in ("user", "assistant", "tool", "assistant")
    ]
    question, call, result, answer = (r.message for r in rows[4:8])
    assert question.content == f"Question 2 of {sid}, größer" and question.skill_note == "Use the skill"
    assert [(a.id, a.name, a.path, a.use) for a in question.attachments] == [("a1", "notes.txt", "files/notes.txt", "parts")]
    assert [(s.file, s.how, s.passages[0].text) for s in question.sources] == [("notes.txt", "found", "the walrus")]
    assert (call.tool_calls[0].arguments, call.thinking) == ({"path": "login.py", "new": "x = 2"}, "Thought 2")
    assert (call.thinking_tokens, call.routed_skill) == (2, "compat-skill")
    assert (result.content, result.diff, result.tool_call_id) == ("Long result 2", "+x = 2", "call_2")
    assert answer.timing is not None and (answer.timing.read_tokens, answer.timing.estimated) == (102, False)
    assert [s.step_number for s in await store.get_all_steps(sid)] == [1, 2, 3]

    # What was put away stays away, and is found again
    active = await store.get_active_messages(sid)
    assert [m.content for m in active if m.role == "user"] == [f"Question {turn} of {sid}, größer" for turn in (2, 3)]
    assert [m.content for m in active if m.role == "tool"] == ["Short result 2", "Long result 3"]
    chunks = await store.list_archive_chunks(sid)
    assert [(c.chunk_name, c.kind, c.turn_start, c.turn_end, c.file_path, c.line_count) for c in chunks] == [
        ("chunk_001", "rollover", 1, 1, "archive/chunk_001.md", 9), ("offload_001", "offload", 2, 2, "archive/offload_001.md", 4)
    ]  # fmt: skip
    assert (chunks[0].summary, chunks[0].metadata) == (f"The first question of {sid}", {"tokens": 40 + number})
    hits = await store.search_archive_fts(sid, "zebra")
    assert [(h.chunk_name, h.line_no) for h in hits] == [("chunk_001", 1)] and sid in hits[0].snippet
    assert await store.next_turn_index(sid) == 4

    spent = await store.cloud_spending(session_id=sid)
    assert (spent.read_tokens, spent.cached_tokens, spent.written_tokens) == (10 * number, 2 * number, 5 * number)
    assert spent.costs == {"USD": 0.25 * number}


async def _check_chats(store: SessionStore) -> None:
    assert {s.id for s in await store.list_sessions()} == set(CHATS)
    for number, sid in enumerate(CHATS, start=1):
        await _check_shortened_chat(store, sid, number)
    space = (await store.list_spaces())[0]
    assert [space[key] for key in ("id", "name", "description", "instructions", "doc_count")] == [
        "sp_compat", "Physics", "All about light", "Be short", 1
    ]  # fmt: skip
    documents = await store.list_space_documents("sp_compat")
    assert [(d["filename"], d["path"], d["pages"], d["tokens"]) for d in documents] == [("optics.pdf", "spaces/optics.pdf", 3, 50)]
    assert await store.document_passages("s_off_chat", "a1") == [("1-3", "the walrus sleeps"), ("4-6", "the seal swims")]
    assert await store.search_documents("s_off_chat", ["a1"], "walrus") == [("a1", 0)]
    memories = {e.content: (e.scope, e.category, e.pinned, e.stale) for e in map(entry_from_row, await store.list_memories())}
    assert memories == {
        "The user prefers pytest": ("global", "preference", False, False),
        "Always answer in English": ("global", "preference", True, False),
        "My laptop runs Fedora": ("global", "setup", False, False),
        "Sessions are kept in SQLite": ("project:/compat/project", "decision", False, False),
        "Light is a wave here": ("space:sp_compat", "fact", False, False),
    }
    found = await store.search_memories_fts(["global", "project:/compat/project"], '"sqlite"')
    assert [str(m["content"]) for m in found] == ["Sessions are kept in SQLite"]


@pytest.mark.parametrize("version", VERSIONS)
async def test_shortened_chats_open_with_all_that_belongs_to_them(tmp_path: Path, version: str) -> None:
    db = _copy_of_db(tmp_path, version, "chats.db")
    for _ in range(2):  # the second time with what the first one added to the file
        store = SessionStore(db)
        await store.initialize()
        try:
            await _check_chats(store)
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
    if version != "0.9.3":  # it kept no evidence yet
        assert items[0]["status"] == "verified"
        assert items[0]["evidence"][0]["text"] == "tests/test_login.py::test_email passed"
    assert {item["status"] for item in items[1:]} == {"pending"}
