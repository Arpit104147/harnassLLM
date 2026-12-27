"""Tests for Phase 1 (cross-chat memory) and Phase 2 (Chat Spaces)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harnass.config import HarnessConfig, ProviderType
from harnass.engine import doc_lookup, memory as mem
from harnass.models import Attachment, ChatMessage
from harnass.server import create_app
from harnass.storage import SessionStore
from harnass.tools.registry import files_of
from tests.test_code_accuracy_v064 import _make_env


def test_memory_extraction_and_secret_scrubbing() -> None:
    facts = mem.extract_memories(
        "Remember that I use Ubuntu 24.04 on Intel Iris Xe. "
        "My password is supersecretvalue123. "
        "Please remember that my API key is sk-1234567890abcdefghij."
    )
    texts = [t for _, t in facts]
    assert any("Ubuntu 24.04" in t for t in texts)
    assert not any("supersecretvalue123" in t for t in texts)
    assert not any("sk-1234567890" in t for t in texts)


def test_memory_token_budget() -> None:
    entries = [
        mem.MemoryEntry(id=i, content=f"Preference number {i}: " + ("word " * 25), pinned=True)
        for i in range(1, 20)
    ]
    block = mem.format_memory_block(entries, token_cap=250)
    assert block.startswith("[Remembered about the user]")
    assert len(block) < 1100


def test_memory_and_spaces_api_roundtrip(tmp_path: Path) -> None:
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "cfg")
    app = create_app(cfg)
    with TestClient(app) as client:
        # Memory CRUD + secret rejection
        bad = client.post("/memories", json={"content": "my api key is sk-abcdef1234567890"})
        assert bad.status_code == 422

        created = client.post(
            "/memories",
            json={"content": "I always prefer concise bullet answers", "category": "preference", "pinned": True},
        )
        assert created.status_code == 200
        mid = created.json()["id"]

        listed = client.get("/memories?q=concise").json()
        assert len(listed) == 1
        assert listed[0]["id"] == mid
        assert listed[0]["pinned"] is True

        patched = client.patch(f"/memories/{mid}", json={"pinned": False})
        assert patched.status_code == 200
        assert patched.json()["pinned"] is False

        deleted = client.delete(f"/memories/{mid}")
        assert deleted.json()["deleted"] == 1

        # Spaces CRUD + shared document upload + deletion
        sp = client.post(
            "/spaces",
            json={"name": "Exam Prep", "description": "CS notes", "instructions": "Always cite page numbers."},
        )
        assert sp.status_code == 200
        space_id = sp.json()["id"]

        up = client.post(
            f"/spaces/{space_id}/documents?name=notes.txt",
            content=b"Binary search trees keep smaller keys on the left and larger keys on the right.",
            headers={"Content-Type": "application/octet-stream"},
        )
        assert up.status_code == 200
        doc = up.json()
        assert doc["filename"] == "notes.txt"

        spaces = client.get("/spaces").json()
        assert spaces[0]["doc_count"] == 1

        sess = client.post(
            "/sessions",
            json={"active_model_id": "test", "chat_only": True, "space_id": space_id},
        )
        assert sess.status_code == 200
        assert sess.json()["space_id"] == space_id

        assert client.delete(f"/spaces/{space_id}/documents/{doc['id']}").status_code == 200
        assert client.delete(f"/spaces/{space_id}").status_code == 200


@pytest.mark.asyncio
async def test_space_doc_fts_shared_across_chats(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.db")
    await store.initialize()
    try:
        sp = await store.create_space(name="Shared", instructions="Cite docs.")
        sid = str(sp["id"])
        doc_path = tmp_path / "guide.txt"
        doc_path.write_text("Vulkan memory budget stays safe at 16k context.", encoding="utf-8")
        await store.index_document(
            f"space:{sid}", "doc1", 0, [("1–1", "Vulkan memory budget stays safe at 16k context.")]
        )
        att = Attachment(
            id="doc1",
            name="guide.txt",
            kind="text",
            mime="text/plain",
            size=48,
            path=str(doc_path),
            tokens=12,
            use="parts",
        )
        text, sources = await doc_lookup.look_up(
            store, "chat_a", "What is the Vulkan memory budget?", 8192, [], [], extra_docs=[(f"space:{sid}", att)]
        )
        assert "Vulkan memory budget" in text
        assert sources and sources[0].file == "guide.txt"
    finally:
        await store.close()


async def test_an_analysis_gets_the_tables_of_the_message_and_of_the_space(tmp_path: Path) -> None:
    ws, _, _, store, perms, _, _ = await _make_env(tmp_path)
    try:
        space = await store.create_space(name="Shop")
        table = tmp_path / "stored"
        table.write_text("month,sales\nJan,4\n", encoding="utf-8")
        await store.add_space_document(
            space_id=str(space["id"]), doc_id="d1", filename="year.csv", kind="text", mime="text/csv", size=18, path=str(table)
        )
        session = await store.create_session(
            workspace_root=ws, provider=ProviderType.OPENAI_COMPAT, active_model_id="demo-model", chat_only=True, space_id=str(space["id"])
        )  # fmt: skip
        sent = Attachment(id="a1", name="week.csv", kind="text", mime="text/csv", size=1, path=str(table))
        await store.append_message(session.id, ChatMessage(role="user", content="add it up", attachments=[sent]), 1)
        assert [(f.name, f.path) for f in await files_of(store, session)] == [
            ("week.csv", str(table)),
            ("year.csv", str(table)),
        ]
    finally:
        await perms.close()
        await store.close()
