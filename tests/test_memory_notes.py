"""What the chat says about the memory: "Remembered: ..." with Undo, and pinned notes whose code changed."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any

import pytest

from harnass.engine import memory as mem
from harnass.engine import memory_notes
from harnass.models import ChatMessage, MemoryNote, SessionInfo
from harnass.storage import SessionStore
from tests.fakes.jobs import PYTEST, JobServer, call, edit, events, only
from tests.test_architectural_memory import CHAT
from tests.test_long_jobs import _own_python

CHECK = "def check_token(token):\n    return bool(token)\n"


@pytest.fixture
async def chat(tmp_path: Path) -> AsyncIterator[JobServer]:
    async with JobServer(tmp_path, rule_check=False, test_after_answer=False) as server:
        yield server


async def _say(server: JobServer, text: str, **body: Any) -> list[dict[str, Any]]:
    """Send a message, and return what the app said about its memory."""
    server.model.script.append("OK.")
    return only("memory", events(await server.http.post(f"/sessions/{server.id}/chat", json={"message": text, **body})))


async def _press(server: JobServer, line: dict[str, Any], what: str = "undo", number: int = 0) -> dict[str, Any]:
    note = line["notes"][number]
    body = {"message_id": line["message_id"], "do": what}
    done = await server.http.post(f"/memories/{note['memory_id']}/answer", json=body)
    assert done.status_code == 200, done.text
    return done.json()


async def _kept(server: JobServer) -> list[str]:
    return [m["content"] for m in (await server.http.get("/memories")).json()]


async def _lines(server: JobServer) -> list[list[str]]:
    """The lines about memories of each message of the chat, as they are after a reload."""
    return [[n["text"] for n in m.get("memory_notes", [])] for m in await server.messages()]


# ------------------------------------------------------------------ what was kept


async def test_the_chat_says_what_it_kept_and_takes_it_back(chat: JobServer) -> None:
    chat.write("orders.py", "def basket():\n    return 418\n")
    assert await _say(chat, "What does basket return?") == []  # nothing was kept
    asked = len(chat.model.requests)
    text = "Remember that orders.py returns 418 for an empty basket. Never use tabs in code."
    (line,) = await _say(chat, text)
    assert line["of"] == "question"
    assert [(n["kind"], n["project"], n["text"]) for n in line["notes"]] == [
        ("kept", True, "orders.py returns 418 for an empty basket"), ("kept", False, "Never use tabs in code"),
    ]  # fmt: skip
    assert not any({"before", "seal"} & set(n) for n in line["notes"])
    # The model reads nothing of it, not now and not with the next message
    assert await _say(chat, "And a full basket?") == []
    for request in chat.model.requests[asked:]:
        assert text in str(request.messages) and "memory_id" not in str(request.messages)
        assert "Remembered for" not in str(request.messages)

    assert await _lines(chat) == [[], [], [n["text"] for n in line["notes"]], [], [], []]
    assert await _press(chat, line, number=1) == {"done": True, "text": memory_notes.GONE}
    assert await _kept(chat) == ["orders.py returns 418 for an empty basket"]  # exactly that one
    assert await _lines(chat) == [[], [], ["orders.py returns 418 for an empty basket"], [], [], []]
    assert await _press(chat, line, number=1) == {"done": False, "text": memory_notes.GONE}


async def test_undo_works_after_the_app_was_closed(tmp_path: Path) -> None:
    async with JobServer(tmp_path, rule_check=False) as server:
        (line,) = await _say(server, "From now on, answer in short sentences.")
    async with JobServer(tmp_path, rule_check=False) as server:
        (message, _) = await server.messages()
        assert [n["text"] for n in message["memory_notes"]] == ["answer in short sentences"]
        assert (await _press(server, line))["done"]
        assert await _kept(server) == []


async def test_what_is_known_already_gives_no_line(chat: JobServer) -> None:
    assert await _say(chat, "Never use tabs in code.")
    assert await _say(chat, "never use tabs in code") == []
    chat.id = await chat.new_session()
    assert await _say(chat, "Never use tabs in code.") == []
    # Kept from the settings page, so there is nothing to undo in the chat
    await chat.http.post("/memories", json={"content": "Never add semicolons to scripts"})
    assert await _say(chat, "Never add semicolons to scripts.") == []


async def test_a_message_that_is_sent_again_keeps_its_line(chat: JobServer) -> None:
    chat.id = await chat.new_session(chat_only=True)
    (line,) = await _say(chat, "Never use tabs in code.")
    assert (await chat.http.post(f"/sessions/{chat.id}/rewind", json={"message_id": line["message_id"]})).status_code == 200
    (again,) = await _say(chat, "Never use tabs in code.")
    assert again["message_id"] != line["message_id"] and again["notes"] == line["notes"]
    assert (await _press(chat, again))["done"] and await _kept(chat) == []


async def test_undo_leaves_what_the_user_changed_since(chat: JobServer) -> None:
    (line,) = await _say(chat, "Never use tabs in code. From now on, answer in English.")
    english, tabs = (n["memory_id"] for n in line["notes"])
    await chat.http.patch(f"/memories/{tabs}", json={"content": "Never use tabs in Python"})
    await chat.http.patch(f"/memories/{english}", json={"pinned": True})
    for number in (0, 1):
        assert await _press(chat, line, number=number) == {"done": False, "text": memory_notes.CHANGED_SINCE}
    assert set(await _kept(chat)) == {"Never use tabs in Python", "answer in English"}


async def test_undo_says_when_it_is_gone_already(chat: JobServer) -> None:
    (line,) = await _say(chat, "Never use tabs in code.")
    await chat.http.delete(f"/memories/{line['notes'][0]['memory_id']}")
    assert await _press(chat, line) == {"done": False, "text": memory_notes.GONE}
    assert await _lines(chat) == [[], []]


async def test_undo_brings_back_what_was_replaced(chat: JobServer) -> None:
    chat.write("auth.py", CHECK)
    store = chat.app.state.store
    await mem.remember_in_project(store, chat.root.resolve(), category="api", content="`check_token` in auth.py returns a bool")
    chat.write("auth.py", CHECK.replace("bool(token)", "None"))
    before = (await chat.http.get("/memories")).json()
    assert [(m["category"], m["stale"]) for m in before] == [("api", True)]
    # Said again: it is true now, and the user's own fact
    (line,) = await _say(chat, "Remember that `check_token` in auth.py returns a bool")
    assert [(m["category"], m["stale"]) for m in (await chat.http.get("/memories")).json()] == [("fact", False)]
    assert await _press(chat, line) == {"done": True, "text": "It is again as it was before."}
    assert (await chat.http.get("/memories")).json() == before
    found = await store.search_memories_fts([f"project:{chat.root.resolve()}"], '"bool"')
    assert [row["id"] for row in found] == [before[0]["id"]]  # the search has it again as well


async def test_a_branch_has_the_lines_too(chat: JobServer) -> None:
    (line,) = await _say(chat, "Never use tabs in code.")
    last = (await chat.http.get(f"/sessions/{chat.id}/transcript")).json()["messages"][-1]["id"]
    branch = (await chat.http.post(f"/sessions/{chat.id}/fork", json={"message_id": last})).json()
    chat.id = branch["id"]
    rows = (await chat.http.get(f"/sessions/{chat.id}/transcript")).json()["messages"]
    assert rows[0]["message"]["memory_notes"] == line["notes"]
    assert (await _press(chat, {**line, "message_id": rows[0]["id"]}))["done"] and await _kept(chat) == []


async def test_with_the_memory_off_there_is_no_line(tmp_path: Path) -> None:
    async with JobServer(tmp_path, rule_check=False, memory_enabled=False) as server:
        assert await _say(server, "Never use tabs in code.") == [] and await _kept(server) == []


# ------------------------------------------------------------------ proven repairs


@pytest.mark.parametrize("kind", [CHAT, "job"])
async def test_a_proven_repair_has_a_line_below_the_answer(tmp_path: Path, kind: str) -> None:
    calc = "def add(a, b):\n    return a + b\n"
    wrong, right = (f"{calc}\n\ndef sub(a, b):\n    return {end}\n" for end in ("b - a", "a - b"))
    found = {
        "file": "calc.py", "line": 6, "what": "sub subtracts the wrong way round", "asked": "sub gives a minus b",
        "severity": "high", "confidence": "high", "evidence": "return b - a",
        "test": "from calc import sub\n\ndef test_y():\n    assert sub(3, 1) == 2\n",
    }  # fmt: skip
    async with JobServer(tmp_path, second_look=True, test_after_answer=True, rule_check=False) as server:
        server.write("calc.py", calc)
        server.write("test_calc.py", "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
        work = (edit("calc.py", wrong), "Added sub.", json.dumps({"mistakes": [found]}), edit("calc.py", right), "Turned it round.")
        if kind == "job":
            await server.plan("Add sub", ("Add sub", "In calc.py. sub gives a minus b."), check=PYTEST)
            stream = await server.run(*work)
        else:
            _own_python(server)
            server.model.script += [call("read", path="calc.py"), *work]
            asked = {"message": "Add sub to calc.py. sub gives a minus b."}
            stream = events(await server.http.post(f"/sessions/{server.id}/chat", json=asked))
        (line,) = only("memory", stream)
        assert (line["of"], [(n["project"], n["text"]) for n in line["notes"]]) == (
            "answer", [(True, "Fixed and tested: calc.py: sub subtracts the wrong way round")]
        )
        rows = (await server.http.get(f"/sessions/{server.id}/transcript")).json()["messages"]
        assert [r["message"]["content"] for r in rows if r["message"].get("memory_notes")] == ["Turned it round."]
        assert (await _press(server, line))["done"] and await _kept(server) == []


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SessionStore]:
    store = SessionStore(tmp_path / "db" / "harnass.db")
    await store.initialize()
    yield store
    await store.close()


async def _chat_in(store: SessionStore, root: Path, **more: Any) -> SessionInfo:
    from harnass.config import ProviderType

    session = await store.create_session(root, ProviderType.LM_STUDIO, "m", **more)
    await store.append_message(session.id, ChatMessage(role="user", content="Fix it"), 1)
    await store.append_message(session.id, ChatMessage(role="assistant", content="Fixed."), 1)
    return session


async def test_undo_brings_back_the_repair_that_had_to_go(
    store: SessionStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mem, "MAX_REPAIR_MEMORIES", 2)
    (tmp_path / "calc.py").write_text("x = 1\n", encoding="utf-8")
    session = await _chat_in(store, tmp_path)
    for what in ("one was missing", "two was missing"):
        assert await memory_notes.keep_fixes(store, session, [("calc.py", what)])
    before = {str(r["content"]): r for r in await store.list_memories()}
    line = await memory_notes.keep_fixes(store, session, [("calc.py", "three was missing")])
    assert line is not None and len(before) == 2
    assert not any("one was" in str(r["content"]) for r in await store.list_memories())
    done = await memory_notes.answer(store, line.data["message_id"], line.data["notes"][0]["memory_id"], "undo")
    assert done.done and {str(r["content"]): r for r in await store.list_memories()} == before
    twice = await memory_notes.keep_fixes(store, session, [("calc.py", "four was missing")] * 2)
    assert twice is not None and len(twice.data["notes"]) == 1


# ------------------------------------------------------------------ pinned notes about code that changed


async def _pinned(root: Path, store: SessionStore, text: str, category: str = "api") -> int:
    row = await mem.remember_in_project(store, root, category=category, content=text)
    assert row is not None
    return int(str((await store.update_memory(int(str(row["id"])), pinned=True) or {})["id"]))


async def test_a_pinned_note_is_named_once_for_each_change(chat: JobServer) -> None:
    chat.write("auth.py", CHECK)
    store = chat.app.state.store
    text = "`check_token` in auth.py returns a bool"
    pin = await _pinned(chat.root.resolve(), store, text)
    await _pinned(chat.root.resolve(), store, "We decided to keep logins in auth.py", "decision")  # no fact about code
    assert await _say(chat, "Hello") == []
    chat.write("auth.py", f"# A comment\n{CHECK}")  # elsewhere in the file
    assert await _say(chat, "Hello") == []

    chat.write("auth.py", CHECK.replace("bool(token)", "len(token)"))
    (line,) = await _say(chat, "Hello")
    assert line["notes"] == [
        {"memory_id": pin, "kind": "changed", "project": True, "text": text, "why": "auth.py changed"}
    ]
    assert text in chat.model.requests[-1].messages[0]["content"]  # the user pinned it, so it is still given
    assert await _say(chat, "Hello") == []  # said already

    chat.write("auth.py", CHECK.replace("bool(token)", "None"))
    (line,) = await _say(chat, "Hello")  # another change
    assert await _press(chat, line, "still_true") == {"done": True, "text": "It stays as it is."}
    assert await _say(chat, "Hello") == []
    assert text in await _kept(chat)
    chat.write("auth.py", CHECK)  # what it said at first is a change now
    assert len(await _say(chat, "Hello")) == 1

    (chat.root / "auth.py").unlink()
    (line,) = await _say(chat, "Hello")
    assert line["notes"][0]["why"] == "auth.py is gone"
    assert await _press(chat, line, "remove") == {"done": True, "text": memory_notes.GONE}
    assert text not in await _kept(chat)
    assert await _say(chat, "Hello") == []


async def test_a_chat_in_a_worktree_says_nothing_about_a_pin(store: SessionStore, tmp_path: Path) -> None:
    root, tree = tmp_path / "project", tmp_path / "tree"
    for folder, code in ((root, CHECK), (tree, "")):
        folder.mkdir()
        (folder / "auth.py").write_text(code, encoding="utf-8")
    await _pinned(root, store, "`check_token` in auth.py returns a bool")
    scopes = [f"project:{root}"]
    assert await memory_notes.changed_pins(store, scopes, tree) == []
    (root / "auth.py").write_text("", encoding="utf-8")
    assert await memory_notes.changed_pins(store, scopes, tree) == []  # said in the chats that work in the project itself
    assert len(await memory_notes.changed_pins(store, scopes, root)) == 1
    (root / "auth.py").unlink()
    root.rename(tmp_path / "away")  # a folder that is away says nothing about its files
    assert await memory_notes.changed_pins(store, scopes, root) == []


@pytest.mark.parametrize(
    ("files", "said"),
    [
        ({"a.py": "1", "b.py": "2"}, "a.py and b.py changed"),
        ({"a.py": "1", "b.py": "2", "c.py": "3"}, "a.py and 2 more files changed"),
        ({"a.py": "1", "b.py": ""}, "a.py changed and b.py is gone"),
        ({"a.py": "", "b.py": ""}, "a.py and b.py are gone"),
    ],
)
def test_why_a_note_may_be_out_of_date(files: dict[str, str], said: str) -> None:
    assert memory_notes._why(files) == said


# ------------------------------------------------------------------ in the terminal


def _line(*notes: MemoryNote) -> dict[str, Any]:
    return memory_notes.memory_event(2, list(notes), of="question").data


def test_the_terminal_says_the_same_in_one_line() -> None:
    here = MemoryNote(memory_id=1, project=True, text="add adds")
    everywhere = MemoryNote(memory_id=2, text="Never use tabs")
    pin = MemoryNote(memory_id=3, project=True, kind="changed", text="add returns a number", why="calc.py changed")
    assert memory_notes.spoken(_line(here)) == [
        "Remembered for this project: add adds. To undo it, type /memory undo"
    ]
    assert memory_notes.spoken(_line(here, everywhere)) == [
        "Remembered for this project: 1. add adds, and for all projects: 2. Never use tabs. "
        "To undo it, type /memory undo <number>"
    ]
    assert memory_notes.spoken(_line(pin)) == [
        "A pinned note may be out of date, because calc.py changed: add returns a number. "
        "Type /memory true or /memory remove"
    ]
    assert memory_notes.spoken(_line(everywhere), can_type=False) == [
        "Remembered for all projects: Never use tabs. You can change it in the app: Settings, Memory"
    ]


async def test_which_note_a_typed_command_means(store: SessionStore, tmp_path: Path) -> None:
    session = await _chat_in(store, tmp_path)
    rows = [await store.upsert_memory(content=text, source_session_id=session.id) for text in ("Never use tabs", "Never use emoji")]
    notes = await memory_notes.kept_notes(store, session.id, rows)
    told = memory_notes.memory_event(await store.add_memory_notes(session.id, notes), notes, of="answer").data
    assert await memory_notes.typed(store, "undo", told) == "Say which one, such as /memory undo 1."
    assert await memory_notes.typed(store, "undo 3", told) == await memory_notes.typed(store, "true 1", told)
    assert (await memory_notes.typed(store, "", told)).startswith("Type /memory undo")
    assert "no such note" in await memory_notes.typed(store, "undo", {})
    assert await memory_notes.typed(store, "undo 2", told) == memory_notes.GONE
    assert [r["content"] for r in await store.list_memories()] == ["Never use tabs"]


@contextmanager
def _model_server() -> Iterator[str]:
    """A server on this computer that answers every message with "Fine."."""

    class Server(BaseHTTPRequestHandler):
        def log_message(self, *_: object) -> None:
            pass

        def _send(self, text: str, kind: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(text.encode())

        def do_GET(self) -> None:
            self._send(json.dumps({"data": [{"id": "m"}]}), "application/json")

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            reply = {"choices": [{"index": 0, "delta": {"content": "Fine."}, "finish_reason": "stop"}]}
            self._send(f"data: {json.dumps(reply)}\n\ndata: [DONE]\n\n", "text/event-stream")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()


# On Windows, a program cannot ask to be told about Ctrl-C in this way
_NO_SIGNALS = """
import asyncio, sys
def refuse(*_): raise NotImplementedError
asyncio.SelectorEventLoop.add_signal_handler = asyncio.SelectorEventLoop.remove_signal_handler = refuse
from harnass.cli import main
sys.exit(main())
"""


@pytest.mark.parametrize("start", [["-m", "harnass"], ["-c", _NO_SIGNALS]], ids=["here", "without_signals"])
def test_a_chat_in_the_terminal_can_take_it_back(tmp_path: Path, start: list[str]) -> None:
    project, config = tmp_path / "project", tmp_path / "config"
    project.mkdir()
    config.mkdir()
    with _model_server() as url:
        (config / "settings.json").write_text(json.dumps({"custom_url": url, "auto_index_graph": False}), encoding="utf-8")
        command = [
            sys.executable, *start, "chat", "--provider", "openai_compat", "--model", "m", "--workspace", str(project),
        ]  # fmt: skip
        env = {**os.environ, "HARNASS_CONFIG_DIR": str(config), "HOME": str(tmp_path)}
        typed = "/memory undo\nNever use tabs in code.\n/memory undo\n/memory undo\n/quit\n"
        done = subprocess.run(command, input=typed, capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)
        once = subprocess.run(
            [*command, "-m", "Never use tabs in code."], capture_output=True, text=True, encoding="utf-8", env=env, timeout=60
        )
    assert done.returncode == once.returncode == 0, done.stderr + once.stderr
    said = [line for line in done.stdout.splitlines() if "emember" in line or "no such note" in line]
    assert [line.removeprefix("> ") for line in said] == [
        "There is no such note about the memory in this chat.",
        "[Remembered for all projects: Never use tabs in code. To undo it, type /memory undo]",
        memory_notes.GONE,
        memory_notes.GONE,
    ]
    assert "[Remembered for all projects: Never use tabs in code. You can change it in the app: Settings, Memory]" in once.stdout
