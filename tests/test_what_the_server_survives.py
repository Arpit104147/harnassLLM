"""Files that somebody else changed, projects that are gone, very long chats: the app goes on, and says what is wrong."""

import asyncio
import errno
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.models import ChatMessage, LoadedModelInfo
from harnass.providers._streaming import read_openai_chunk
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from tests.fakes.jobs import call


class _Model(BaseProviderAdapter):
    def __init__(self) -> None:
        self.steps: list[ProviderStreamChunk] = []
        self.waits: asyncio.Event | None = None
        self.closed = False

    async def list_models(self) -> list[LoadedModelInfo]:
        return [LoadedModelInfo(model_id="m1", context_length=16_384, provider=ProviderType.LM_STUDIO)]

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event: Any = None) -> AsyncIterator[ProviderStreamChunk]:
        if self.waits:
            self.waits.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.closed = True
        yield self.steps.pop(0) if self.steps else ProviderStreamChunk(content_delta="ok")


class _Page(httpx.AsyncClient):
    app: Any
    model: _Model
    project: Path

    async def session(self, **more: Any) -> str:
        made = await self.post("/sessions", json={"active_model_id": "m1", "provider": "lmstudio", **more})
        assert made.status_code == 200, made.text
        return made.json()["id"]

    async def say(self, session: str, text: str = "hi") -> httpx.Response:
        return await self.post(f"/sessions/{session}/chat", json={"message": text})


@asynccontextmanager
async def _open(folder: Path) -> AsyncIterator[_Page]:
    project = folder / "ws"
    project.mkdir(exist_ok=True)
    config = HarnessConfig(
        workspace_root=project, global_config_dir=folder / "g", auto_index_graph=False, default_provider=ProviderType.LM_STUDIO
    )
    model = _Model()
    app = create_app(config, adapter_overrides={kind: model for kind in ProviderType})
    way = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with app.router.lifespan_context(app), _Page(transport=way, base_url="http://127.0.0.1", timeout=60) as page:
        page.app, page.model, page.project = app, model, project
        yield page


@pytest.mark.parametrize("name", ["PROJECT_RULES.md", "PROJECT_BRIEF.md"])
async def test_rules_saved_by_an_editor_of_windows(tmp_path: Path, name: str) -> None:
    async with _open(tmp_path) as page:
        session = await page.session()
        (page.project / ".harness" / name).write_bytes("Réponds\r\nen français".encode("cp1252"))
        assert "event: done" in (await page.say(session)).text
        assert "Réponds\\nen français" in (await page.get("/workspace/prompts")).text


async def test_files_of_a_session_that_a_crash_cut_off(tmp_path: Path) -> None:
    """The transcript could not be read, and then the page showed no messages at all, although all of them were there."""
    async with _open(tmp_path) as page:
        session = await page.session()
        await page.say(session)
        folder = page.project / ".harness/sessions" / session
        for name in ("transcript.jsonl", "WORKLOG.md", "prompt_start.json"):
            (folder / name).write_bytes((folder / name).read_bytes() + "é".encode()[:1])
        assert (await page.get(f"/sessions/{session}/transcript")).json()["message_count"] == 2
        assert (await page.get(f"/sessions/{session}/worklog")).status_code == 200
        assert "event: done" in (await page.say(session)).text


async def test_a_chat_of_a_project_that_is_gone(tmp_path: Path) -> None:
    """Reading it made the folder again, and the next message worked in the empty folder."""
    async with _open(tmp_path) as page:
        project = tmp_path / "drive/shop"
        project.mkdir(parents=True)
        session = await page.session(workspace_root=str(project))
        await page.say(session)
        shutil.rmtree(project)
        assert (await page.get(f"/sessions/{session}/transcript")).json()["message_count"] == 2
        for part in ("worklog", "archives", "snapshots", "scratch"):
            assert (await page.get(f"/sessions/{session}/{part}")).status_code == 200, part
        for part in ("status", "diff", "branches", "log"):
            answer = await page.get(f"/workspaces/git/{part}", params={"workspace_root": str(project)})
            assert answer.status_code == 400 and "is not there any more" in answer.text, part
        for answer in (await page.say(session), await page.post("/sessions", json={"active_model_id": "m1", "workspace_root": str(project)})):
            assert answer.status_code == 410 and f"{project} is not there any more" in answer.json()["detail"]
        assert not project.exists()
        project.mkdir()
        assert "event: done" in (await page.say(session)).text


async def test_the_app_starts_without_its_last_project(tmp_path: Path) -> None:
    config = HarnessConfig(workspace_root=tmp_path / "gone", global_config_dir=tmp_path / "g", auto_index_graph=False)
    app = create_app(config)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as page:
        assert (await page.get("/sessions")).json() == []
        assert not (tmp_path / "gone").exists()


async def test_one_chat_of_a_newer_version_does_not_hide_the_others(tmp_path: Path) -> None:
    async with _open(tmp_path) as page:
        sessions = {await page.session(chat_only=True), odd := await page.session(chat_only=True)}
        with sqlite3.connect(tmp_path / "g/sessions.db") as db:
            db.execute("UPDATE sessions SET provider = 'newer', terminal_mode = 'newer', reasoning_mode = 'newer' WHERE id = ?", (odd,))
        shown = (await page.get("/sessions")).json()
        assert {s["id"] for s in shown} == sessions
        assert next(s for s in shown if s["id"] == odd)["terminal_mode"] == "basic"  # what may do the least


async def test_a_memory_cannot_become_the_same_as_another(tmp_path: Path) -> None:
    async with _open(tmp_path) as page:
        first = (await page.post("/memories", json={"content": "I use tabs"})).json()
        second = (await page.post("/memories", json={"content": "I use spaces"})).json()
        answer = await page.patch(f"/memories/{second['id']}", json={"content": "i use  Tabs"})
        assert answer.status_code == 409 and "a memory with this text already" in answer.text
        assert (await page.patch(f"/memories/{first['id']}", json={"content": "I use TABS"})).status_code == 200


async def _longest_stop(work: Awaitable[httpx.Response]) -> float:
    """How long nothing else could happen in the app while this was going on."""
    worst = 0.0

    async def heart() -> None:
        nonlocal worst
        while True:
            before = time.perf_counter()
            await asyncio.sleep(0.02)
            worst = max(worst, time.perf_counter() - before - 0.02)

    beating = asyncio.create_task(heart())
    await asyncio.sleep(0.05)
    assert (await work).status_code == 200
    await asyncio.sleep(0.05)
    beating.cancel()
    return worst


async def test_large_logs_do_not_stop_the_app(tmp_path: Path) -> None:
    async with _open(tmp_path) as page:
        session = await page.session()
        logs = page.project / ".harness/scratch"
        for n in range(4):
            (logs / f"run_{n}.log").write_text("line of a log\n" * 2_000_000 + "the end")
        assert await _longest_stop(page.get(f"/sessions/{session}/scratch")) < 0.5
        shown = (await page.get(f"/sessions/{session}/scratch")).json()["files"]
        assert [f["line_count"] for f in shown] == [2_000_001] * 4
        end = (await page.get(f"/sessions/{session}/scratch/read", params={"name": "run_0.log", "start_line": 2_000_000})).json()
        assert end["content"] == "line of a log\nthe end" and end["total_lines"] == 2_000_001
        behind = (await page.get(f"/sessions/{session}/scratch/read", params={"name": "run_0.log", "start_line": 9_000_000})).json()
        assert behind["content"] == "the end" and behind["start_line"] == 2_000_001


async def test_shortening_a_very_long_chat_does_not_stop_the_app(tmp_path: Path) -> None:
    async with _open(tmp_path) as page:
        session = await page.session(chat_only=True)
        for n in range(1, 401):
            for role in ("user", "assistant"):
                await page.app.state.store.append_message(session, ChatMessage(role=role, content=f"{n} " + "word " * 400), n)
        assert await _longest_stop(page.say(session, "thanks")) < 2
        left = await page.app.state.store.get_active_turns(session)
        # As before, only as many messages go as have to, and the newest ones stay
        assert left[-1].message.content == "ok" and left[0].message.content.split()[0] in map(str, range(380, 401))


@pytest.mark.parametrize("command", [["run", "--model", "m1", "--prompt", "fix it", "--max-steps", "0"], ["chat"]])
def test_a_mistyped_folder_is_not_made(tmp_path: Path, command: list[str]) -> None:
    typo = tmp_path / "my-projcet"
    env = {**os.environ, "HARNASS_CONFIG_DIR": str(tmp_path / "g"), "OPENAI_BASE_URL": "http://127.0.0.1:9/v1"}
    done = subprocess.run(
        [sys.executable, "-m", "harnass", *command, "--workspace", str(typo)], env=env, capture_output=True, text=True, timeout=60, check=False, input=""
    )
    assert done.returncode == 1 and "my-projcet is not there any more" in done.stderr and "Traceback" not in done.stderr
    assert not typo.exists()


async def test_a_plan_changes_nothing(tmp_path: Path) -> None:
    """`/plan` promises to wait for the user's OK. In "accept edits", the model could change files all the same."""
    async with _open(tmp_path) as page:
        session = await page.session(terminal_mode="accept_edits")
        write = call("edit", path="new.py", new="x = 1\n")
        page.model.steps = [write, call("run", command="touch made.txt"), ProviderStreamChunk(content_delta="1. Add new.py")]
        answer = await page.post(f"/sessions/{session}/chat", json={"message": "add a module", "plan_mode": True})
        assert "event: done" in answer.text and "Describe the change instead" in answer.text
        assert {path.name for path in page.project.iterdir()} == {".harness"}
        page.model.steps = [write]
        assert "event: done" in (await page.say(session, "OK, do it")).text
        assert (page.project / "new.py").read_text() == "x = 1\n"


async def test_a_service_that_does_not_want_to_answer(tmp_path: Path) -> None:
    async with _open(tmp_path) as page:
        page.model.steps = [ProviderStreamChunk(finish_reason="content_filter")]
        answer = (await page.say(await page.session(chat_only=True))).text
        assert "Its own rules decide that" in answer and "crashed" not in answer


def test_thinking_and_answer_in_parts() -> None:
    """How the reasoning models of Mistral answer: docs.mistral.ai/capabilities/reasoning"""
    def read(content: Any) -> tuple[str, str]:
        chunk = read_openai_chunk({"choices": [{"delta": {"content": content}}]})
        assert chunk
        return chunk.thinking_delta, chunk.content_delta

    thought = {"type": "thinking", "thinking": [{"type": "text", "text": "Let me see."}]}
    assert read([thought]) == ("Let me see.", "")
    assert read([thought, {"type": "text", "text": "It is 4"}]) == ("Let me see.", "It is 4")
    assert read(".") == ("", ".") and read(None) == ("", "") and read([]) == ("", "")


async def test_stop_while_the_model_writes_the_summary(tmp_path: Path) -> None:
    """The button did nothing: a laptop went on writing for up to two minutes."""
    async with _open(tmp_path) as page:
        session = await page.session(chat_only=True)
        for n in range(1, 13):
            for role in ("user", "assistant"):
                await page.app.state.store.append_message(session, ChatMessage(role=role, content=f"{n} " + "word " * 300), n)
        page.model.waits = asyncio.Event()  # it reads, and says nothing
        shorter = asyncio.create_task(page.post(f"/sessions/{session}/compress", json={"mode": "llm"}))
        await asyncio.wait_for(page.model.waits.wait(), 10)
        assert (await page.say(session)).status_code == 409  # nothing else begins in this chat
        assert (await page.post(f"/sessions/{session}/checkpoint")).status_code == 409
        assert (await page.post(f"/sessions/{session}/abort")).json()["aborted"]
        done = (await asyncio.wait_for(shorter, 5)).json()
        assert done["triggered"] and done["stopped"] and done["summary_mode"] == "fast" and page.model.closed
        page.model.waits = None
        assert "event: done" in (await page.say(session)).text


@pytest.mark.skipif(sys.platform == "win32" or not hasattr(os, "geteuid") or os.geteuid() == 0, reason="rights work in another way")
async def test_a_project_that_nobody_may_write_into(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o555)
    async with _open(tmp_path) as page:
        answer = await page.post("/workspaces", json={"workspace_root": str(locked)})
        assert answer.status_code == 403 and f"may not write here: {locked}" in answer.json()["detail"]


async def test_a_full_disk_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with _open(tmp_path) as page:
        for problem in (OSError(errno.ENOSPC, "No space left on device"), sqlite3.OperationalError("database or disk is full")):
            monkeypatch.setattr(page.app.state.store, "create_session", AsyncMock(side_effect=problem))
            answer = await page.post("/sessions", json={"active_model_id": "m1"})
            assert answer.status_code == 507 and "The disk is full" in answer.json()["detail"]
        monkeypatch.setattr(page.app.state.store, "create_session", AsyncMock(side_effect=sqlite3.OperationalError("no such table")))
        assert (await page.post("/sessions", json={"active_model_id": "m1"})).status_code == 500  # one of the app stays one
