"""Chat mode: no project needed, attachments, retry and edit, search, standing instructions."""

import asyncio
import itertools
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from harnass.config import HarnessConfig, ProviderType
from harnass.engine import loop as loop_module
from harnass.providers._streaming import (
    build_anthropic_payload,
    build_openai_payload,
    stream_openai_chat,
)
from harnass.providers.base import (
    BaseProviderAdapter,
    PromptProgress,
    ProviderRequest,
    ProviderStreamChunk,
)
from harnass.server import create_app
from harnass.storage import SessionStore

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40


class _Engine(BaseProviderAdapter):
    def __init__(self) -> None:
        self.requests: list[ProviderRequest] = []
        self.chunks = [ProviderStreamChunk(content_delta="fine")]

    async def list_models(self):
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request, cancel_event=None):
        self.requests.append(request)
        for chunk in self.chunks:
            yield chunk


class _App:
    def __init__(self, tmp_path: Path) -> None:
        self.engine = _Engine()
        self.cfg = HarnessConfig(
            workspace_root=tmp_path, global_config_dir=tmp_path / ".g", auto_index_graph=False
        )
        self.app = create_app(self.cfg, adapter_overrides={ProviderType.LM_STUDIO: self.engine})

    async def __aenter__(self) -> "_App":
        self._life = self.app.router.lifespan_context(self.app)
        await self._life.__aenter__()
        transport = httpx.ASGITransport(app=self.app)
        self.http = httpx.AsyncClient(transport=transport, base_url="http://test")
        body = {"active_model_id": "m", "chat_only": True}
        self.session = (await self.http.post("/sessions", json=body)).json()
        self.url = f"/sessions/{self.session['id']}"
        return self

    async def __aexit__(self, *exc) -> None:
        await self.http.aclose()
        await self._life.__aexit__(*exc)

    async def say(self, text: str, attachments: list[str] | None = None) -> str:
        body = {"message": text, "attachments": attachments or []}
        return (await self.http.post(f"{self.url}/chat", json=body)).text

    async def attach(self, name: str, raw: bytes) -> httpx.Response:
        return await self.http.post(f"{self.url}/attachments", params={"name": name}, content=raw)

    async def rows(self) -> list[dict]:
        return (await self.http.get(f"{self.url}/transcript")).json()["messages"]


async def test_a_chat_needs_no_project_and_leaves_the_project_list_alone(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        assert Path(app.session["workspace_root"]) == app.cfg.chats_dir
        listed = (await app.http.get("/workspaces")).json()["workspaces"]
        assert listed == [str(tmp_path)]
        await app.say("hi")
        [system, user] = app.engine.requests[0].messages
        assert "CWD" not in system["content"] and app.engine.requests[0].tools == []
        assert user == {"role": "user", "content": "hi"}


async def test_standing_instructions_can_be_kept_to_chats(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        await app.http.patch("/settings", json={"profile_in_code": False})
        await app.http.patch("/settings", json={"chat_instructions": "Answer in Hindi."})
        await app.say("hi")
        assert app.engine.requests[0].messages[0]["content"].endswith("Answer in Hindi.")
        code = await app.http.post("/sessions", json={"active_model_id": "m"})
        app.url = f"/sessions/{code.json()['id']}"
        await app.say("hi")
        assert "Hindi" not in json.dumps(app.engine.requests[1].messages)
        await app.http.patch("/settings", json={"chat_instructions": ""})
        assert (await app.http.get("/settings")).json()["chat_instructions"] == ""


async def test_chats_leave_the_answer_settings_to_the_model(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        await app.say("hi")
        payload = build_openai_payload(app.engine.requests[-1])
        assert "temperature" not in payload and "top_p" not in payload
        await app.http.patch(app.url, json={"chat_only": False})
        await app.say("fix it")
        assert build_openai_payload(app.engine.requests[-1])["temperature"] == 0.2


async def test_attached_files_are_sent_with_every_request(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        picture = (await app.attach("shot.png", PNG)).json()
        notes = (await app.attach("../../notes.txt", "naïve".encode())).json()
        assert (picture["kind"], picture["mime"]) == ("image", "image/png")
        assert (notes["kind"], notes["name"]) == ("text", "notes.txt")
        await app.say("look", [picture["id"], notes["id"]])
        await app.say("and now?")
        for request in app.engine.requests:
            text, image = request.messages[1]["content"]
            assert text["text"] == "look\n\n[File: notes.txt]\nnaïve"
            assert image["image_url"]["url"].startswith("data:image/png;base64,iVBORw0KGgo")
        # Pictures must not count as megabytes of text, or land in the debug file
        assert "event: rollover" not in await app.say("third")
        debug = app.cfg.chats_dir / ".harness/sessions" / app.session["id"] / "last_prompt.json"
        assert "base64" not in debug.read_text()
        saved = [r["message"]["attachments"] for r in await app.rows() if r["message"]["attachments"]]
        assert [a["name"] for a in saved[0]] == ["shot.png", "notes.txt"]
        shown = await app.http.get(f"{app.url}/attachments/{picture['id']}")
        assert shown.content == PNG and shown.headers["content-type"] == "image/png"


async def test_unsupported_and_unknown_files_are_refused(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        assert (await app.attach("a.zip", b"PK\x03\x04\x00\x00")).status_code == 415
        assert (await app.attach("empty.txt", b"")).status_code == 415
        for bad in ("0" * 12, "../../../x"):
            body = {"message": "x", "attachments": [bad]}
            assert (await app.http.post(f"{app.url}/chat", json=body)).status_code == 404
        assert app.engine.requests == []


async def test_retry_and_edit_go_back_to_a_message(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        await app.say("one")
        await app.say("two")
        rows = await app.rows()
        second = next(r["id"] for r in rows if r["message"]["content"] == "two")
        answer = rows[1]["id"]
        assert (await app.http.post(f"{app.url}/rewind", json={"message_id": answer})).status_code == 404
        done = await app.http.post(f"{app.url}/rewind", json={"message_id": second})
        assert done.json() == {"removed": 2}
        await app.say("two, but better")
        texts = [r["message"]["content"] for r in await app.rows()]
        assert texts == ["one", "fine", "two, but better", "fine"]


async def test_search_finds_chats_by_their_messages(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        await app.say("What is 100% cotton?")
        await app.say("Something about the Kaveri river, please")
        hits = (await app.http.get("/search", params={"q": "kaveri"})).json()
        assert [h["session_id"] for h in hits] == [app.session["id"]]
        assert "Kaveri river" in hits[0]["snippet"]
        assert len((await app.http.get("/search", params={"q": "100%"})).json()) == 1
        assert (await app.http.get("/search", params={"q": "1_0%"})).json() == []


async def test_reading_progress_reaches_the_interface(tmp_path: Path, monkeypatch) -> None:
    async with _App(tmp_path) as app:
        progress = PromptProgress(fraction=0.62, seconds_left=9.0)
        app.engine.chunks = [ProviderStreamChunk(prompt_progress=progress), *app.engine.chunks]
        assert 'event: prompt_progress\ndata: {"fraction": 0.62, "seconds_left": 9.0}' in await app.say("hi")
        # Without real progress, the last known speed gives an estimate
        monkeypatch.setitem(loop_module._READ_SPEED, "m", 10.0)
        assert '"expected_seconds": ' in await app.say("hi")


async def _sse_server(lines: list[str]) -> httpx.AsyncClient:
    body = "".join(f"data: {line}\n\n" for line in lines)
    transport = httpx.MockTransport(lambda _r: httpx.Response(200, text=body))
    return httpx.AsyncClient(transport=transport)


async def test_llama_cpp_progress_is_understood() -> None:
    raw = {"choices": [], "prompt_progress": {"total": 1000, "cache": 200, "processed": 600, "time_ms": 4000}}
    async with await _sse_server([json.dumps(raw), "[DONE]"]) as client:
        request = ProviderRequest(model_id="m", messages=[])
        chunks = [c async for c in stream_openai_chat(client, "http://x/v1", {}, request)]
    assert chunks[0].prompt_progress == PromptProgress(fraction=0.6, seconds_left=4.0)


def test_pictures_are_translated_for_the_anthropic_endpoint() -> None:
    url = "data:image/png;base64,QUJD"
    content = [{"type": "text", "text": "see"}, {"type": "image_url", "image_url": {"url": url}}]
    request = ProviderRequest(model_id="m", messages=[{"role": "user", "content": content}])
    blocks = build_anthropic_payload(request)["messages"][0]["content"]
    assert blocks[1]["source"] == {"type": "base64", "media_type": "image/png", "data": "QUJD"}


@pytest.mark.parametrize("name", ["old.db"])
async def test_older_databases_gain_the_new_column(tmp_path: Path, name: str) -> None:
    import aiosqlite

    from harnass.models import ChatMessage

    path = tmp_path / name
    store = SessionStore(path)
    await store.initialize()
    session = await store.create_session(
        workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="m"
    )
    await store.append_message(session.id, ChatMessage(role="user", content="old"), 1)
    await store.close()
    async with aiosqlite.connect(path) as conn:
        await conn.execute("ALTER TABLE messages DROP COLUMN attachments_json")
        await conn.commit()
    reopened = SessionStore(path)
    await reopened.initialize()
    try:
        [message] = await reopened.get_active_messages(session.id)
        assert (message.content, message.attachments) == ("old", [])
    finally:
        await reopened.close()
        await asyncio.sleep(0)


def test_a_chat_can_get_another_name_and_a_pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = itertools.count(10)
    monkeypatch.setattr("harnass.storage.db.utc_now_iso", lambda: f"2026-12-24T10:00:{next(clock)}+00:00")
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "data")
    with TestClient(create_app(config)) as client:
        first, second = (
            client.post("/sessions", json={"title": title, "active_model_id": "m", "chat_only": True}).json()
            for title in ("First", "Second")
        )
        address = f"/sessions/{first['id']}"
        changed = client.patch(address, json={"title": "  Trip to Goa "}).json()
        assert (changed["title"], changed["pinned"]) == ("Trip to Goa", False)
        changed = client.patch(address, json={"pinned": True}).json()
        assert (changed["title"], changed["pinned"]) == ("Trip to Goa", True)
        # Neither is news, so it keeps its place and its day
        assert changed["updated_at"] == first["updated_at"]
        assert [s["id"] for s in client.get("/sessions").json()] == [second["id"], first["id"]]
        assert client.patch(address, json={"web_enabled": True}).json()["updated_at"] > first["updated_at"]
        for name in ("", "   ", "x" * 201):
            assert client.patch(address, json={"title": name}).status_code == 422
    with TestClient(create_app(config)) as client:  # after a restart
        assert client.get(address).json()["title"] == "Trip to Goa" and client.get(address).json()["pinned"]
        assert client.patch(address, json={"pinned": False}).json()["pinned"] is False


async def test_chats_of_an_older_version_have_no_pin(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.db")
    await store.initialize()
    session = await store.create_session(tmp_path, ProviderType.LM_STUDIO, "m", title="Old one")
    await store._require_conn().execute("ALTER TABLE sessions DROP COLUMN pinned")
    await store._require_conn().commit()
    await store.close()
    store = SessionStore(tmp_path / "sessions.db")
    await store.initialize()
    assert [(s.title, s.pinned) for s in await store.list_sessions()] == [("Old one", False)]
    assert (await store.update_session_settings(session.id, pinned=True)).pinned
    await store.close()
