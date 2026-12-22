"""Stop, disconnects and repeated tool-call IDs must never lose or corrupt chat history."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.loop import AgentLoop
from harnass.engine.prompt import PromptAssembler
from harnass.models import ChatMessage, LoadedModelInfo, ToolCall, ToolExecutionResult
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout

MODEL = "google/gemma-4-26b-a4b-qat"
SILENT = object()  # the engine stops sending, as during a long prefill


def _tool_call(name: str, call_id: str, **arguments) -> ProviderStreamChunk:
    function = {"name": name, "arguments": json.dumps(arguments)}
    return ProviderStreamChunk(tool_call_deltas=[{"index": 0, "id": call_id, "function": function}])


class _Engine(BaseProviderAdapter):
    """Plays back one list of chunks per request."""

    def __init__(self, *steps: list) -> None:
        self.steps = list(steps)
        self.requests: list[ProviderRequest] = []
        self.closed = 0

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        self.requests.append(request)
        try:
            for chunk in self.steps.pop(0) if self.steps else [ProviderStreamChunk(content_delta="ok")]:
                if chunk is SILENT:
                    await asyncio.sleep(3600)
                yield chunk
        finally:
            self.closed += 1


class _Server:
    def __init__(self, tmp_path: Path, engine: _Engine) -> None:
        self.ws = tmp_path / "repo"
        self.ws.mkdir()
        cfg = HarnessConfig(
            workspace_root=self.ws, global_config_dir=tmp_path / ".global", auto_index_graph=False
        )
        self.app = create_app(cfg, adapter_overrides={ProviderType.LM_STUDIO: engine})
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        )

    async def __aenter__(self) -> "_Server":
        self._lifespan = self.app.router.lifespan_context(self.app)
        await self._lifespan.__aenter__()
        body = {"workspace_root": str(self.ws), "active_model_id": MODEL}
        self.session_id = (await self.http.post("/sessions", json=body)).json()["id"]
        return self

    async def __aexit__(self, *exc) -> None:
        await self.http.aclose()
        await self._lifespan.__aexit__(*exc)

    async def chat_until(self, message: str, marker: str) -> None:
        """Send a message and hang up once `marker` was streamed, as the UI's Stop does."""
        body = json.dumps({"message": message}).encode()
        inbox = [{"type": "http.request", "body": body, "more_body": False}]
        hang_up = asyncio.Event()
        received = b""

        async def receive() -> dict:
            if inbox:
                return inbox.pop()
            await hang_up.wait()
            return {"type": "http.disconnect"}

        async def send(event: dict) -> None:
            nonlocal received
            received += event.get("body", b"")
            if marker.encode() in received:
                hang_up.set()

        path = f"/sessions/{self.session_id}/chat"
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": [(b"host", b"test"), (b"content-type", b"application/json")],
            "client": ("127.0.0.1", 1),
            "server": ("test", 80),
        }
        await asyncio.wait_for(self.app(scope, receive, send), timeout=5)

    async def chat(self, message: str) -> httpx.Response:
        return await self.http.post(
            f"/sessions/{self.session_id}/chat", json={"message": message}, timeout=5
        )

    async def messages(self) -> list[dict]:
        transcript = (await self.http.get(f"/sessions/{self.session_id}/transcript")).json()
        return [row["message"] for row in transcript["messages"]]


async def test_hanging_up_saves_the_partial_answer(tmp_path: Path) -> None:
    engine = _Engine([ProviderStreamChunk(content_delta="Half an answer"), SILENT])
    async with _Server(tmp_path, engine) as server:
        await server.chat_until("question", "Half an answer")
        # The next message waits for the stopped turn to be saved, so the order stays right
        assert "event: done" in (await server.chat("again")).text
        contents = [(m["role"], m["content"]) for m in await server.messages()]
        assert contents == [
            ("user", "question"),
            ("assistant", "Half an answer"),
            ("user", "again"),
            ("assistant", "ok"),
        ]
        assert engine.closed == 2


async def test_hanging_up_during_an_approval_leaves_no_open_tool_call(tmp_path: Path) -> None:
    command = _tool_call("exec_cmd", "c1", command="mkdir made")
    engine = _Engine([command, _tool_call("exec_cmd", "c2", command="mkdir made")])
    async with _Server(tmp_path, engine) as server:
        await server.chat_until("make a folder", "event: permission_request")
        assert "event: done" in (await server.chat("again")).text
        sent = engine.requests[-1].messages
        called = [tc["id"] for m in sent for tc in m.get("tool_calls", [])]
        answered = [m["tool_call_id"] for m in sent if m["role"] == "tool"]
        assert called and called == answered
        assert not (server.ws / "made").exists()


async def test_stop_works_while_the_engine_is_still_silent(tmp_path: Path) -> None:
    engine = _Engine([SILENT])
    async with _Server(tmp_path, engine) as server:
        running = asyncio.create_task(server.chat("long prompt"))
        while not engine.requests:
            await asyncio.sleep(0.01)
        # A second message must not start another answer in the same chat
        busy = await server.chat("too early")
        assert busy.status_code == 409
        abort = await server.http.post(f"/sessions/{server.session_id}/abort")
        assert abort.json()["aborted"] is True
        response = await asyncio.wait_for(running, timeout=2)
        assert "event: aborted" in response.text
        assert engine.closed == 1
        assert "too early" not in [m["content"] for m in await server.messages()]


async def test_deleting_a_chat_stops_its_answer_first(tmp_path: Path) -> None:
    engine = _Engine([ProviderStreamChunk(content_delta="Hello"), SILENT])
    async with _Server(tmp_path, engine) as server:
        running = asyncio.create_task(server.chat("question"))
        while not engine.requests:
            await asyncio.sleep(0.01)
        deleted = await server.http.delete(f"/sessions/{server.session_id}")
        assert deleted.json()["deleted"] is True
        await asyncio.wait_for(running, timeout=2)
        assert engine.closed == 1
        assert not (server.ws / ".harness" / "sessions" / server.session_id).exists()


async def _loop(tmp_path: Path, engine: _Engine, **config) -> tuple:
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global", **config)
    layout = WorkspaceLayout(tmp_path, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    session = await store.create_session(
        workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id=MODEL
    )
    return AgentLoop(config=cfg, layout=layout, store=store, adapter=engine), store, session


async def test_stop_skips_tools_that_have_not_started(tmp_path: Path) -> None:
    both = ProviderStreamChunk(
        tool_call_deltas=[
            {"index": 0, "id": "r", "function": {"name": "fs_read", "arguments": '{"path": "a"}'}},
            {"index": 1, "id": "w", "function": {"name": "exec_cmd", "arguments": '{"command": "x"}'}},
        ]
    )
    loop, store, session = await _loop(tmp_path, _Engine([both]))
    cancel = asyncio.Event()
    ran: list[str] = []

    async def _slow_read(tc: ToolCall) -> ToolExecutionResult:
        cancel.set()
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    async def _command(tc: ToolCall) -> ToolExecutionResult:
        ran.append(tc.name)
        return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=True, output="")

    loop.register_tool("fs_read", _slow_read)
    loop.register_tool("exec_cmd", _command)
    try:
        events = [e async for e in loop.run_turn(session=session, user_text="go", cancel_event=cancel)]
        assert events[-1].type == "aborted"
        assert ran == []
        results = [e.data for e in events if e.type == "tool_result"]
        assert [r["tool_call_id"] for r in results] == ["r", "w"]
        assert all("Stopped by the user" in r["error"] for r in results)
    finally:
        await store.close()


@pytest.mark.parametrize(
    "call",
    [
        '<|tool_call>call:fs_read{"path": "f%d"}<tool_call|>',
        '<tool_call>{"name": "fs_read", "arguments": {"path": "f%d"}}</tool_call>',
        '<ifm|tool_calls>[{"name": "fs_read", "arguments": {"path": "f%d"}}]</ifm|tool_calls>',
    ],
    ids=["gemma", "qwen", "k2"],
)
async def test_long_turns_always_show_the_newest_tool_result(tmp_path: Path, call: str) -> None:
    steps = [[ProviderStreamChunk(content_delta=call % n)] for n in range(8)]
    engine = _Engine(*steps)
    loop, store, session = await _loop(tmp_path, engine, soft_token_cap=3000, rollover_floor_tokens=1500)

    async def _read(tc: ToolCall) -> ToolExecutionResult:
        body = f"content of {tc.arguments['path']}\n" + "filler text " * 300
        return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=True, output=body)

    loop.register_tool("fs_read", _read)
    try:
        events = [e async for e in loop.run_turn(session=session, user_text="read all")]
        assert any(e.type == "rollover" for e in events)  # pruning did kick in
        for n, request in enumerate(engine.requests[1:]):
            newest = [m for m in request.messages if m["role"] == "tool"][-1]
            assert f"content of f{n}\n" in newest["content"]
        ids = [e.data["id"] for e in events if e.type == "tool_call"]
        assert len(ids) == 8 and len(set(ids)) == 8
    finally:
        await store.close()


async def test_engine_ids_are_kept_unless_they_repeat(tmp_path: Path) -> None:
    engine = _Engine([_tool_call("fs_read", "abc", path="1")], [_tool_call("fs_read", "abc", path="2")])
    loop, store, session = await _loop(tmp_path, engine)

    async def _read(tc: ToolCall) -> ToolExecutionResult:
        return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=True, output="x")

    loop.register_tool("fs_read", _read)
    try:
        events = [e async for e in loop.run_turn(session=session, user_text="go")]
        ids = [e.data["id"] for e in events if e.type == "tool_call"]
        assert ids == ["abc", "call_t1_s2_0"]
    finally:
        await store.close()


async def test_an_answer_that_hits_the_length_limit_says_so(tmp_path: Path) -> None:
    loop, store, session = await _loop(
        tmp_path, _Engine([ProviderStreamChunk(content_delta="Half", finish_reason="length")])
    )
    try:
        events = [e async for e in loop.run_turn(session=session, user_text="go")]
        assert events[-1].type == "done" and events[-1].data["cut_off"] is True
        saved = await store.get_active_messages(session.id)
        assert (saved[-1].name, saved[-1].content) == ("cut_off", "Half")
    finally:
        await store.close()


async def test_a_tool_call_cut_off_by_the_length_limit_is_not_run(tmp_path: Path) -> None:
    half = _tool_call("fs_edit", "e1")
    half.tool_call_deltas[0]["function"]["arguments"] = '{"path": "a.py", "content": "first half'
    half.finish_reason = "length"
    engine = _Engine([half])
    loop, store, session = await _loop(tmp_path, engine)
    ran: list[ToolCall] = []

    async def _edit(tc: ToolCall) -> ToolExecutionResult:
        ran.append(tc)
        return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=True, output="")

    loop.register_tool("fs_edit", _edit)
    try:
        events = [e async for e in loop.run_turn(session=session, user_text="go")]
        assert ran == []
        assert events[-1].type == "done"
        assert "smaller parts" in engine.requests[1].messages[-1]["content"]
    finally:
        await store.close()


def test_saved_chats_with_an_open_tool_call_are_repaired(tmp_path: Path) -> None:
    calls = [ToolCall(id="a", name="fs_read"), ToolCall(id="b", name="exec_cmd")]
    prompt = PromptAssembler.assemble(
        workspace_root=tmp_path,
        active_messages=[
            ChatMessage(role="user", content="go"),
            ChatMessage(role="assistant", content="", tool_calls=calls),
            ChatMessage(role="tool", name="fs_read", tool_call_id="a", content="data"),
            ChatMessage(role="user", content="next"),
        ],
    )
    roles = [(m["role"], m.get("tool_call_id")) for m in prompt.messages[1:]]
    assert roles == [("user", None), ("assistant", None), ("tool", "a"), ("tool", "b"), ("user", None)]
    assert "No result was saved" in prompt.messages[4]["content"]
