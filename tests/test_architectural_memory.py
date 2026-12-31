"""0.9.4 phase 4: memories about a project's code, linked to its files and found out of date when they change."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harnass.config import HarnessConfig
from harnass.engine import memory as mem
from harnass.server import create_app
from harnass.storage import SessionStore


async def _store(tmp_path: Path) -> SessionStore:
    store = SessionStore(tmp_path / "db" / "harnass.db")
    await store.initialize()
    return store


def _project(tmp_path: Path, name: str = "proj") -> Path:
    root = tmp_path / name
    (root / "src").mkdir(parents=True)
    (root / "src" / "auth.py").write_text("def check_token(token):\n    return bool(token)\n", encoding="utf-8")
    return root.resolve()


@pytest.mark.asyncio
async def test_a_memory_goes_stale_when_its_file_changes_and_is_never_deleted(tmp_path: Path) -> None:
    store = await _store(tmp_path)
    root = _project(tmp_path)
    scope = f"project:{root}"
    row = await mem.remember_in_project(
        store, root, category="api", content="`check_token` in src/auth.py returns a bool for every token"
    )
    assert row is not None
    entry = mem.entry_from_row(row)
    assert entry.files == ["src/auth.py"]
    assert "check_token" in entry.symbols
    assert entry.file_hashes["src/auth.py"]

    found = await mem.relevant_memories(store, scope, "what does check_token return", 5)
    assert [e.id for e in found] == [entry.id]

    (root / "src" / "auth.py").write_text("def check_token(token):\n    raise ValueError\n", encoding="utf-8")
    assert await mem.relevant_memories(store, scope, "what does check_token return", 5) == []
    kept = [mem.entry_from_row(r) for r in await store.list_memories(scopes=[scope])]
    assert [(e.id, e.stale) for e in kept] == [(entry.id, True)]

    # The file back as it was: the memory is true again
    (root / "src" / "auth.py").write_text("def check_token(token):\n    return bool(token)\n", encoding="utf-8")
    assert [e.id for e in await mem.relevant_memories(store, scope, "check_token return", 5)] == [entry.id]

    # A file that is gone makes it stale too, and it still is not deleted
    (root / "src" / "auth.py").unlink()
    assert await mem.relevant_memories(store, scope, "check_token", 5) == []
    assert len(await store.list_memories(scopes=[scope])) == 1
    await store.close()


@pytest.mark.asyncio
async def test_projects_keep_their_memories_apart(tmp_path: Path) -> None:
    store = await _store(tmp_path)
    one, two = _project(tmp_path, "one"), _project(tmp_path, "two")
    await mem.remember_in_project(store, one, category="convention", content="Database migrations live in src/auth.py only")
    scopes_two = mem.memory_scopes_for(workspace_root=str(two))
    assert await mem.relevant_memories(store, scopes_two, "where do database migrations live", 5) == []
    scopes_one = mem.memory_scopes_for(workspace_root=str(one))
    assert len(await mem.relevant_memories(store, scopes_one, "where do database migrations live", 5)) == 1
    # A chat without the project does not get it either
    assert await mem.relevant_memories(store, mem.memory_scopes_for(workspace_root=str(one), chat_only=True), "migrations", 5) == []
    await store.close()


@pytest.mark.asyncio
async def test_old_memory_rows_are_migrated(tmp_path: Path) -> None:
    db = tmp_path / "db" / "harnass.db"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as conn:
        conn.executescript(
            """
            CREATE TABLE memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope TEXT NOT NULL DEFAULT 'global',
                category TEXT NOT NULL DEFAULT 'fact',
                content TEXT NOT NULL,
                content_key TEXT NOT NULL,
                source_session_id TEXT NOT NULL DEFAULT '',
                pinned INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(scope, content_key)
            );
            CREATE VIRTUAL TABLE memories_fts USING fts5(memory_id UNINDEXED, scope UNINDEXED, content, tokenize = 'porter unicode61');
            INSERT INTO memories (scope, category, content, content_key, created_at, updated_at)
                VALUES ('global', 'setup', 'My laptop runs Fedora with Iris Xe', 'my laptop runs fedora with iris xe', 'x', 'x');
            INSERT INTO memories_fts (memory_id, scope, content) VALUES (1, 'global', 'My laptop runs Fedora with Iris Xe');
            """
        )
    store = SessionStore(db)
    await store.initialize()
    rows = await store.list_memories()
    entry = mem.entry_from_row(rows[0])
    assert (entry.category, entry.files, entry.symbols, entry.file_hashes, entry.stale) == ("setup", [], [], {}, False)
    found = await mem.relevant_memories(store, ["global"], "which laptop and Fedora version", 5)
    assert [e.content for e in found] == ["My laptop runs Fedora with Iris Xe"]
    await store.close()


@pytest.mark.asyncio
async def test_only_fitting_memories_are_given_and_no_fact_twice(tmp_path: Path) -> None:
    store = await _store(tmp_path)
    root = _project(tmp_path)
    scope = f"project:{root}"
    first = await mem.remember_in_project(store, root, category="decision", content="We decided to keep sessions in SQLite")
    assert first is not None
    # The same words written a bit differently are not kept again
    assert await mem.remember_in_project(store, root, category="decision", content="we decided to keep sessions in sqlite!") is None
    await mem.remember_in_project(store, root, category="convention", content="Frontend colors come from theme tokens only")
    found = await mem.relevant_memories(store, ["global", scope], "how are sessions stored, SQLite?", 5)
    assert [e.content for e in found] == ["We decided to keep sessions in SQLite"]
    assert await mem.relevant_memories(store, ["global", scope], "", 5) == []
    await store.close()


@pytest.mark.asyncio
async def test_what_the_project_notes_already_say_is_not_kept(tmp_path: Path) -> None:
    store = await _store(tmp_path)
    root = _project(tmp_path)
    (root / "AGENTS.md").write_text("# Notes\n\nRun the tests with pytest -q before every commit.\n", encoding="utf-8")
    graph = root / "graphify-out"
    graph.mkdir()
    (graph / "GRAPH_REPORT.md").write_text("check_token is called by login and refresh\n", encoding="utf-8")
    assert await mem.remember_in_project(store, root, category="convention", content="Run the tests with pytest -q before every commit") is None
    assert await mem.remember_in_project(store, root, category="symbol", content="check_token is called by login and refresh") is None
    assert await mem.remember_in_project(store, root, category="convention", content="Run the tests with tox in CI") is not None
    await store.close()


@pytest.mark.asyncio
async def test_a_proven_repair_becomes_a_bug_memory_and_secrets_are_not_kept(tmp_path: Path) -> None:
    store = await _store(tmp_path)
    root = _project(tmp_path)
    kept = await mem.remember_fixes(
        store, root, [("src/auth.py", "an empty token was accepted"), ("missing.py", "nothing")], session_id="s1"
    )
    assert kept == 1
    rows = await store.list_memories(scopes=[f"project:{root}"])
    entry = mem.entry_from_row(rows[0])
    assert (entry.category, entry.files) == ("bug", ["src/auth.py"])
    assert await mem.remember_in_project(store, root, category="fact", content="the api key is sk-abcdefghijklmnop1234") is None
    await store.close()


def test_extraction_puts_project_facts_in_their_categories() -> None:
    found = dict(
        (cat, text)
        for cat, text in mem.extract_memories(
            "We decided to use FastAPI for the server. In this repo we always use pathlib for paths."
        )
    )
    assert found["decision"].startswith("We decided to use FastAPI")
    assert "pathlib" in found["convention"]
    assert "decision" in mem.PROJECT_CATEGORIES and "preference" not in mem.PROJECT_CATEGORIES


def test_the_memory_page_shows_stale_memories_and_can_clear_them(tmp_path: Path) -> None:
    root = _project(tmp_path)
    cfg = HarnessConfig(workspace_root=root, global_config_dir=tmp_path / "cfg")
    with TestClient(create_app(cfg)) as client:
        made = client.post(
            "/memories",
            json={"content": "Tokens are checked in src/auth.py", "category": "architecture", "scope": f"project:{root}"},
        )
        assert made.status_code == 200
        body = made.json()
        assert body["files"] == ["src/auth.py"] and body["stale"] is False
        client.post("/memories", json={"content": "Keep answers short", "category": "preference"})

        (root / "src" / "auth.py").write_text("changed\n", encoding="utf-8")
        listed = {m["content"]: m for m in client.get("/memories").json()}
        assert listed["Tokens are checked in src/auth.py"]["stale"] is True
        assert listed["Keep answers short"]["stale"] is False

        # The user says it is still true: hashed again and used again
        confirmed = client.patch(f"/memories/{body['id']}", json={"confirm": True})
        assert confirmed.status_code == 200 and confirmed.json()["stale"] is False

        (root / "src" / "auth.py").write_text("changed again\n", encoding="utf-8")
        client.get("/memories")
        assert client.delete("/memories?stale_only=true").json()["deleted"] == 1
        assert [m["content"] for m in client.get("/memories").json()] == ["Keep answers short"]


@pytest.mark.asyncio
async def test_the_prompt_gets_only_fitting_current_memories(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from harnass.engine.turn.opening import _remember

    store = await _store(tmp_path)
    root = _project(tmp_path)
    await mem.remember_in_project(store, root, category="api", content="`check_token` in src/auth.py returns a bool")
    await mem.remember_in_project(store, root, category="convention", content="Frontend colors come from theme tokens only")
    await store.upsert_memory(content="Answer in English", category="preference", pinned=True)
    session = SimpleNamespace(workspace_root=str(root), space_id="", chat_only=False, id="s1")
    turn = SimpleNamespace(
        store=store, session=session, about="", user_text="Why does check_token fail?", pinned_memory_block="", matched_memory_block=""
    )
    await _remember(turn)  # type: ignore[arg-type]
    assert "Answer in English" in turn.pinned_memory_block
    assert "check_token" in turn.matched_memory_block and "theme tokens" not in turn.matched_memory_block

    (root / "src" / "auth.py").write_text("changed\n", encoding="utf-8")
    turn.matched_memory_block = ""
    turn.user_text = "We decided to rename check_token. Why does check_token fail?"
    await _remember(turn)  # type: ignore[arg-type]
    assert turn.matched_memory_block == ""
    # The decision of this message belongs to the project, not to every chat
    rows = await store.list_memories(scopes=["global"])
    assert all("decided" not in str(r["content"]) for r in rows)
    assert any("decided" in str(r["content"]) for r in await store.list_memories(scopes=[f"project:{root}"]))
    await store.close()
