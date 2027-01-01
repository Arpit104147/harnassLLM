"""Write the saved files of one version of the app, with that version's own code.

The files in this folder are what the app wrote, not what somebody typed: three settings files (every
rollover mode and both automatic strategies), one with the standard values and one in which every setting is changed,
a chat in `sessions.db`, the long job (`job.json`) and the requirements (`rules.json`) that the app keeps next to that
chat, in `session/`, and in `chats.db` three shortened chats with all that belongs to them: archives, a space with its
files, what services took, memories. Since 0.9.4 there is also `reads.json`, which says what each setting may hold in
that version, and `browser/`: a chat in which a scripted model really used the browser tool of that version, on the
stand-in for Chrome in `tests/fakes/`. To make them again:

    mkdir /tmp/v093 && git archive v0.9.3 backend tests | tar -x -C /tmp/v093
    PYTHONPATH=/tmp/v093/backend:/tmp/v093 python tests/fixtures/compat/make_fixtures.py tests/fixtures/compat/0.9.3

and the same with v0.9.4. `main` was made from the code between these two versions, and is kept as it is.

What a version cannot write yet (0.9.3 has no `verification_level` or `browser_tool`, for example) it
leaves out. The ids, ports and times differ each time. The only change made by hand: the project's folder in the saved
chats is set to a fixed name, so that no path of the computer that made the files ends up in the repository. The
databases have small pages, so that they are small files.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import typing
from contextlib import closing
from enum import Enum
from pathlib import Path

import harnass.tools  # noqa: F401  first, as the app does: the parts below import each other
from harnass.config import USER_SETTINGS, HarnessConfig, ProviderType, ReasoningMode, RolloverMode, TerminalMode
from harnass.engine.checks import CheckResult
from harnass.engine.job import Job, JobTask, SavedJob
from harnass.engine.rule_check import RuleBook
from harnass.models import (
    AnswerTiming,
    ArchiveChunkRecord,
    Attachment,
    ChatMessage,
    CloudUse,
    DocumentSource,
    Passage,
    StepRecord,
    ToolCall,
)
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools.save_points import SavePoint

SESSION_ID = "s_compat0001"
PROJECT = "/compat/project"  # what the saved chat says its project is

# Three settings files: every rollover mode and both strategies of the automatic shortening
SETTINGS = {
    "settings_auto_archive.json": {"rollover_mode": RolloverMode.AUTO, "auto_rollover_strategy": "archive"},
    "settings_ask_fast_compress.json": {"rollover_mode": RolloverMode.ASK, "auto_rollover_strategy": "fast_compress"},
    "settings_off.json": {"rollover_mode": RolloverMode.OFF, "auto_rollover_strategy": "fast_compress"},
}
# Changed from the standard in every file, so that a test sees whether a value was read or only defaulted
CHANGED = {
    "explore_tool": False,
    "browser_tool": True,
    "verification_level": "deep",
    "repair_max_tries": 4,
    "second_look": False,
    "rule_check": False,
    "max_steps_per_turn": 42,
    "online_max_steps": 24,
    "soft_token_cap": 12_000,
    "online_token_cap": 30_000,
    "rollover_keep_recent_turns": 3,
    "profile_name": "Compat User",
    "disabled_skills": ["compat-skill"],
    "saved_workspaces": [PROJECT],
}

# Where another value than the standard cannot be worked out from the kind of the setting
ANOTHER = {
    "cloud_keys": {"openrouter": "compat-key"},
    "custom_engines": ["/compat/engine/llama-server"],
    "default_engine": "/compat/engine/llama-server",
    "model_folders": ["/compat/models"],
    "multi_agent_max_parallel": 3,  # at most 6
    "saved_workspaces": [PROJECT],
    "voice_programs": {"kokoro": "/compat/kokoro"},
    "voice_speed": 1.2,
}

# What the app reads from the file but never writes: the user types it in, as docs/upgrade-0.9.4/settings.md says
TYPED = {"browser_evidence": True}


def _another(cfg: HarnessConfig, key: str) -> object:
    """A value for a setting that is not the standard one, and that no other setting has where it is a text."""
    now, kind = getattr(cfg, key), type(cfg).model_fields[key].annotation
    if key in ANOTHER:
        return ANOTHER[key]
    if isinstance(now, Enum):
        return next(value for value in type(now) if value != now)
    if typing.get_origin(kind) is typing.Literal:
        return next(value for value in reversed(typing.get_args(kind)) if value != now)
    if isinstance(now, bool):
        return not now
    if isinstance(now, int | float):
        return now + 7
    if isinstance(now, str):
        return f"http://127.0.0.1:9999/{key}" if key.endswith("_url") else f"compat {key}"
    if isinstance(now, list):
        return [f"compat {key}"]
    raise TypeError(f"{key} needs a value in ANOTHER")


def write_settings(out: Path) -> None:
    for name, chosen in SETTINGS.items():
        with tempfile.TemporaryDirectory() as folder:
            cfg = HarnessConfig.load_with_user_settings(global_config_dir=Path(folder))
            for key, value in {**CHANGED, **chosen}.items():
                if key in type(cfg).model_fields:  # an older version does not know every setting
                    setattr(cfg, key, value)
            shutil.copyfile(cfg.save_user_settings(), out / name)
    with tempfile.TemporaryDirectory() as folder:
        cfg = HarnessConfig.load_with_user_settings(global_config_dir=Path(folder))
        shutil.copyfile(cfg.save_user_settings(), out / "settings_standard.json")
    with tempfile.TemporaryDirectory() as folder:
        typed = {key: value for key, value in TYPED.items() if key in HarnessConfig.model_fields}
        (Path(folder) / "settings.json").write_text(json.dumps(typed), encoding="utf-8")
        cfg = HarnessConfig.load_with_user_settings(global_config_dir=Path(folder))
        for key in USER_SETTINGS:
            setattr(cfg, key, _another(cfg, key))
        shutil.copyfile(cfg.save_user_settings(), out / "settings_all_changed.json")


def _session_files(layout: WorkspaceLayout) -> None:
    """The long job and the requirements of the chat, as the app keeps them next to it."""
    first = JobTask(title="Add a login form", details="Email and password", status="done", result="Added the form",
                    check="3 passed", tries=1, started_at="2026-12-30T10:00:00+00:00", ended_at="2026-12-30T10:05:00+00:00",
                    save_point=SavePoint(id="p1", label="Before task 1", created_at="2026-12-30T10:00:00+00:00",
                                         kind="edits", step_id=3))
    second = JobTask(title="Check the password length", status="failed", result="Tests still fail", tries=3)
    third = JobTask(title="Write the docs")
    job = Job(session_id=SESSION_ID, goal="Build a login page with tests", status="failed",
              tasks=[first, second, third], check_command="pytest -q", note="Task 2 failed three times.",
              worked_seconds=640)
    before = CheckResult(command="pytest -q", ran=True, ok=False, failing=["tests/test_login.py::test_short"],
                         first_error="AssertionError", seconds=1.5)
    SavedJob(job=job, before=before, looks_for_tests=False, first_turns={first.id: 1, second.id: 3}).save(layout)

    book = RuleBook.load(layout.sessions_dir / SESSION_ID / "rules.json")  # 0.9.3 has no `path_of` yet
    book.take("Build a login page:\n- The form has an email field\n- A password shorter than eight letters is refused\n"
              "- A wrong password shows a clear message", turn=1)
    book.note_files(["login.py"], ["login.py"])
    if hasattr(book, "attach_evidence") and book.rules:
        book.attach_evidence(book.rules[0].id, "test", "tests/test_login.py::test_email passed", True)
    book.save()


# Where the app keeps whole paths of files inside the project
WITH_PATHS = (("messages", "attachments_json"), ("archive_chunks", "file_path"), ("turns_fts", "file_path"))


def write_reading_rule(out: Path) -> None:
    """What each setting may hold in this version, as its own code has it, without the texts."""
    schema = HarnessConfig.model_json_schema()

    def plain(part: dict[str, typing.Any]) -> dict[str, typing.Any]:
        if "$ref" in part:
            return plain(schema["$defs"][part["$ref"].rsplit("/", 1)[1]])
        kept = {key: part[key] for key in ("type", "enum", "minimum", "maximum") if key in part}
        return kept | ({"anyOf": [plain(one) for one in part["anyOf"]]} if "anyOf" in part else {})

    known = [name for name in (*USER_SETTINGS, *TYPED) if name in HarnessConfig.model_fields]
    lines = ",\n".join(f' "{name}": {json.dumps(plain(schema["properties"][name]))}' for name in known)
    (out / "reads.json").write_text("{\n" + lines + "\n}\n", encoding="utf-8")


def _as_one_small_file(db: Path, project: Path | None = None) -> None:
    """Give the project its fixed name in a database, and leave one small file with nothing beside it."""
    with closing(sqlite3.connect(db)) as conn:
        for table, column in WITH_PATHS if project else ():
            conn.execute(f"UPDATE {table} SET {column} = replace({column}, ?, ?)", (str(project), PROJECT))
        conn.execute("UPDATE sessions SET workspace_root = ?", (PROJECT,))
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA page_size=512")
        conn.execute("VACUUM")


async def _write_session(db: Path, layout: WorkspaceLayout) -> None:
    store = SessionStore(db)
    await store.initialize()
    try:
        await store.create_session(layout.workspace_root, ProviderType.LM_STUDIO, "qwen-compat", title="Compat chat",
                                   reasoning_mode=ReasoningMode.FAST, rollover_mode=RolloverMode.ASK,
                                   session_id=SESSION_ID, web_enabled=True)
        await store.update_session_settings(SESSION_ID, compressed_summary="The user wants a login page.",
                                            compressed_summary_mode="fast", last_prompt_tokens=1234, pinned=True)
        call = ToolCall(id="call_1", name="read_file", arguments={"path": "login.py"})
        said = [
            (1, ChatMessage(role="user", content="Build a login page with tests")),
            (1, ChatMessage(role="assistant", content="", tool_calls=[call], model_id="qwen-compat", thinking="Look first")),
            (1, ChatMessage(role="tool", content="def login(): ...", tool_call_id="call_1", name="read_file")),
            (1, ChatMessage(role="assistant", content="Done: the form is there.", model_id="qwen-compat")),
            (2, ChatMessage(role="user", content="Now the password check, ünïcode ok")),
        ]
        for turn, message in said:
            await store.append_message(SESSION_ID, message, turn)
        await store.append_step(SESSION_ID, StepRecord(step_number=1, model_id="qwen-compat", intent="read",
                                                       action="read_file", target="login.py", status="OK"))
        await store.upsert_memory(content="The user prefers pytest.", scope="global", category="preference",
                                  source_session_id=SESSION_ID)
    finally:
        await store.close()
    _as_one_small_file(db)


# Three chats, one for each rollover mode and each kind of chat
CHATS: dict[str, dict[str, typing.Any]] = {
    "s_auto_code": {
        "provider": ProviderType.LLAMA_CPP, "rollover_mode": RolloverMode.AUTO, "terminal_mode": TerminalMode.ACCEPT_EDITS,
        "reasoning_mode": ReasoningMode.THINK, "shell_enabled": True, "worktree_branch": "harnass/compat-1",
        "worktree_base_root": PROJECT,
    },
    "s_off_chat": {
        "provider": ProviderType.OPENAI_COMPAT, "rollover_mode": RolloverMode.OFF, "chat_only": True, "space_id": "sp_compat",
        "web_enabled": True, "reasoning_level": "high",
    },
    "s_ask_research": {
        "provider": ProviderType.UNSLOTH_STUDIO, "rollover_mode": RolloverMode.ASK, "research": True,
        "data_analysis_enabled": True, "preserve_thinking": True,
    },
}  # fmt: skip


async def _write_chat(store: SessionStore, sid: str, number: int) -> None:
    """Three turns: the first is put away in an archive, and a long result of the second is kept short."""
    note = Attachment(id="a1", name="notes.txt", kind="text", mime="text/plain", size=12, path="files/notes.txt", tokens=3, use="parts")
    source = DocumentSource(file="notes.txt", unit="lines", how="found", passages=[Passage(place="1-3", text="the walrus")])
    for turn in (1, 2, 3):
        call = ToolCall(id=f"call_{turn}", name="edit", arguments={"path": "login.py", "new": f"x = {turn}"})
        timing = AnswerTiming(read_tokens=100 + turn, read_ms=50.0, first_token_ms=60.0, written_tokens=20, write_ms=90.0, estimated=False)
        for message in (
            ChatMessage(role="user", content=f"Question {turn} of {sid}, größer", attachments=[note] if turn == 2 else [],
                        sources=[source] if turn == 2 else [], skill_note="Use the skill" if turn == 2 else ""),
            ChatMessage(role="assistant", content="", tool_calls=[call], model_id="m-compat", thinking=f"Thought {turn}",
                        thinking_tokens=turn, routed_skill="compat-skill"),
            ChatMessage(role="tool", content=f"Long result {turn}", tool_call_id=f"call_{turn}", name="edit", diff=f"+x = {turn}"),
            ChatMessage(role="assistant", content=f"Answer {turn} of {sid}", model_id="m-compat", timing=timing),
        ):
            await store.append_message(sid, message, turn)
        await store.append_step(sid, StepRecord(step_number=turn, model_id="m-compat", intent="edit", action="edit",
                                                target="login.py", status="OK"))
    rows = await store.get_all_messages(sid)
    await store.mark_messages_archived(sid, [r.id for r in rows if r.turn_index == 1])
    await store.set_message_compact_content(sid, next(r.id for r in rows if r.message.content == "Long result 2"), "Short result 2")
    await store.save_archive_chunk(ArchiveChunkRecord(
        session_id=sid, chunk_name="chunk_001", kind="rollover", turn_start=1, turn_end=1, file_path="archive/chunk_001.md",
        line_count=9, summary=f"The first question of {sid}", metadata={"tokens": 40 + number}))
    await store.save_archive_chunk(ArchiveChunkRecord(
        session_id=sid, chunk_name="offload_001", kind="offload", turn_start=2, turn_end=2, file_path="archive/offload_001.md",
        line_count=4, summary="Long result 2"))
    await store.index_archive_lines(sid, "chunk_001", "archive/chunk_001.md",
                                    [(1, 1, "user", f"Where is the zebra of {sid}?"), (5, 1, "assistant", "In the garden")])
    await store.update_session_settings(sid, compressed_summary=f"Summary of {sid}", compressed_summary_mode="llm" if number % 2 else "fast",
                                        active_handoff_note=f"Handoff of {sid}", last_prompt_tokens=1000 + number, pinned=number == 2)
    for _ in range(number):
        await store.add_cloud_use(CloudUse(session_id=sid, model_id="openrouter/compat", read_tokens=10, cached_tokens=2,
                                           written_tokens=5, currency="USD", cost=0.25))


async def _write_chats(db: Path, project: Path) -> None:
    store = SessionStore(db)
    await store.initialize()
    try:
        await store.create_space(name="Physics", description="All about light", instructions="Be short", space_id="sp_compat")
        await store.add_space_document(space_id="sp_compat", doc_id="d1", filename="optics.pdf", kind="document",
                                       mime="application/pdf", size=99, path="spaces/optics.pdf", pages=3, tokens=50)
        for number, (sid, how) in enumerate(CHATS.items(), start=1):
            await store.create_session(workspace_root=project, active_model_id=f"model-{number}", title=f"Chat {number}, ünïcode",
                                       session_id=sid, **how)
            await _write_chat(store, sid, number)
        await store.index_document("s_off_chat", "a1", 2, [("1-3", "the walrus sleeps"), ("4-6", "the seal swims")])
        await store.remember_online_contexts({"model-2": 65_536})
        for content, scope, category, pinned in (
            ("The user prefers pytest", "global", "preference", False),
            ("Always answer in English", "global", "preference", True),
            ("My laptop runs Fedora", "global", "setup", False),
            ("Sessions are kept in SQLite", f"project:{PROJECT}", "decision", False),
            ("Light is a wave here", "space:sp_compat", "fact", False),
        ):
            await store.upsert_memory(content=content, scope=scope, category=category, pinned=pinned, source_session_id="s_auto_code")
    finally:
        await store.close()
    _as_one_small_file(db)


def write_chats(out: Path) -> None:
    """The three shortened chats in `chats.db`."""
    with tempfile.TemporaryDirectory() as folder:
        db = out / "chats.db"
        db.unlink(missing_ok=True)
        asyncio.run(_write_chats(db, Path(folder)))


def write_session(out: Path) -> None:
    """The chat in `sessions.db`, and its job and requirements in `session/`, as they are next to it on disk."""
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "project").mkdir()
        layout = WorkspaceLayout(Path(folder) / "project", Path(folder) / "config")
        layout.ensure_initialized()
        _session_files(layout)
        db = out / "sessions.db"
        db.unlink(missing_ok=True)
        asyncio.run(_write_session(db, layout))
        saved = out / "session"
        saved.mkdir(exist_ok=True)
        for name in ("job.json", "rules.json"):
            shutil.copyfile(layout.sessions_dir / SESSION_ID / name, saved / name)


# ------------------------------------------------------------------ a chat with the browser

PAGE = "<title>Fake</title>\n<h1>Fake page</h1>\n"  # the stand-in gives every page this title
MISTAKE = "<script>\n// LOG score is not a number\n</script>\n"  # what the stand-in reads as an error in the console
TASK = """Make the score page:
- The score page has the title Fake
- Pressing start begins the game
- The score never goes below zero"""
SHOWS_TITLE = "document.title === 'Fake' /* R1 */"


async def _use_the_browser(folder: Path) -> tuple[Path, str, dict[str, typing.Any]]:
    """Run the app of this version with a model that follows a script.

    Returns the folder of the chat, its project, and the messages as this version gives them to its interface.

    The user asks for a page. The model opens it, reads, clicks, presses a key, asserts, measures and takes a picture,
    and looks at it on a dev server with `inspect_page`. The finish check finds an error in the console, the model
    repairs it, and the requirements are compared. Then a long job does one of its two tasks and is paused.
    """
    from tests.fakes import cdp_browser
    from tests.fakes.jobs import SILENT, JobServer, ScriptedModel, call, edit, events

    from harnass.models import LoadedModelInfo

    class Seeing(ScriptedModel):
        """It takes pictures, so that they are saved with its messages."""

        async def list_models(self) -> list[LoadedModelInfo]:
            return [LoadedModelInfo(model_id="smolswarm-9b", provider=ProviderType.LM_STUDIO, supports_vision=True)]

    def browser(action: str, **arguments: str) -> typing.Any:
        return call("browser", action=action, **arguments)

    program = folder / "browser"
    program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{cdp_browser.__file__}" "$@"\n', encoding="utf-8")
    program.chmod(0o755)
    os.environ |= {"HARNASS_BROWSER": str(program), "FAKE_CDP_LOADS": "1", "HARNASS_KEY_STORE": "off", "HARNASS_LSP": "off"}
    settings = {"browser_tool": True, "page_check": False, "verification_level": "deep", "verify_after_edit": False}
    async with JobServer(folder, Seeing(), **settings) as server:
        server.write("index.html", PAGE)
        command = f"{sys.executable} -u -m http.server 0 --bind 127.0.0.1"
        started = await server.http.post(f"/sessions/{server.id}/servers", json={"command": command})
        port = started.json()["server"]["port"]
        server.model.script += [
            call("read", path="index.html"),
            edit("index.html", f"{PAGE}<button>Start</button>\n{MISTAKE}"),
            browser("open", url="index.html"), browser("dom"), browser("click", target="Stop"), browser("press", key="Enter"),
            browser("assert", code=SHOWS_TITLE), browser("measure", ms="200"),
            call("inspect_page", url=f"http://127.0.0.1:{port}/"),
            browser("screenshot"),
            "The score page is there.",  # the finish check finds the error
            browser("console"),
            edit("index.html", "", old=MISTAKE),
            browser("open", url="index.html"), browser("assert", code=SHOWS_TITLE), browser("screenshot"),
            "Repaired: nothing is in the console any more.",  # and now it says that all is well
            "1 | DONE | index.html | <title>Fake</title>\n2 | MISSING | the button does nothing\n3 | SKIP | there is no score yet",
            "The game comes later, so the button does nothing yet.",
            "2 | MISSING | the button does nothing",
            "It stays like that for now.",
            "2 | MISSING | the button does nothing",  # the app gives up, and the requirement stays open
        ]  # fmt: skip
        assert events(await server.http.post(f"/sessions/{server.id}/chat", json={"message": TASK}))[-1][0] == "done"
        await server.plan("Add a help page", ("Write help.html", "It has the title Fake"), ("Link it", "A link with the text Help"))
        running = await server.run_until_silent(
            edit("help.html", PAGE), browser("open", url="help.html"), browser("screenshot"), "The help page is there.",
            browser("open", url="index.html"), SILENT,
        )  # fmt: skip
        await server.pause()
        events(await running)
        assert not server.model.script, "the app of this version asks the model something else"
        transcript = await server.http.get(f"/sessions/{server.id}/transcript")
        return server.job_file.parent, str(server.root), transcript.json()


def write_browser_chat(out: Path) -> None:
    """The chat with the browser: its database, what the app keeps next to it, with the pictures, and its messages as
    the interface gets them (`transcript.json`)."""
    if importlib.util.find_spec("harnass.tools.browser") is None:
        return  # 0.9.3 had none
    saved = out / "browser"
    shutil.rmtree(saved, ignore_errors=True)
    saved.mkdir()
    with tempfile.TemporaryDirectory() as folder:
        chat, project, transcript = asyncio.run(_use_the_browser(Path(folder).resolve()))
        shutil.copyfile(Path(folder) / ".global" / "sessions.db", saved / "sessions.db")
        for name in ("attachments", "archive"):
            shutil.copytree(chat / name, saved / "session" / name)
        for name in ("job.json", "rules.json"):
            shutil.copyfile(chat / name, saved / "session" / name)
        _as_one_small_file(saved / "sessions.db", Path(project))
        (saved / "transcript.json").write_text(json.dumps(transcript, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        for facts in (saved / "transcript.json", *(saved / "session" / "attachments").glob("*.json")):
            facts.write_text(facts.read_text("utf-8").replace(project, PROJECT), encoding="utf-8")
        for file in saved.rglob("*"):
            assert file.is_dir() or folder.encode() not in file.read_bytes(), f"{file} names a folder of this computer"


def main() -> None:
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    write_settings(out)
    write_reading_rule(out)
    write_session(out)
    write_chats(out)
    write_browser_chat(out)


if __name__ == "__main__":
    main()
