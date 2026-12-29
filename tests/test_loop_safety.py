"""Integration tests for AgentLoop scheduling, doom-loop breaker, KV status, and model handoff."""

import asyncio
from collections.abc import AsyncIterator
import json
from pathlib import Path

import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.loop import AgentLoop
from harnass.engine.turn.tools import recovery_hint
from harnass.engine.prompt import CHAT_SYSTEM_PROMPT
from harnass.models import LoadedModelInfo, ToolCall, ToolExecutionResult
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.storage import SessionStore, WorkspaceLayout


class ScriptedProviderAdapter(BaseProviderAdapter):
    """Fake streaming provider yielding pre-scripted responses per turn/step."""

    def __init__(self, script: list[list[ProviderStreamChunk]]) -> None:
        self.script = list(script)
        self.requests: list[ProviderRequest] = []

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(
        self,
        request: ProviderRequest,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[ProviderStreamChunk]:
        self.requests.append(request)
        chunks = self.script.pop(0)
        for ch in chunks:
            if cancel_event is not None and cancel_event.is_set():
                return
            await asyncio.sleep(0)
            yield ch


async def _setup_loop(tmp_path: Path, adapter: BaseProviderAdapter, model_id: str = "google/gemma-4-26b-a4b-qat"):
    cfg = HarnessConfig(
        workspace_root=tmp_path,
        global_config_dir=tmp_path / ".global",
        doom_loop_threshold=2,
    )
    layout = WorkspaceLayout(tmp_path, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    session = await store.create_session(
        workspace_root=tmp_path,
        provider=ProviderType.LM_STUDIO,
        active_model_id=model_id,
    )
    loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)
    return cfg, layout, store, session, loop


async def test_parallel_reads_sequential_writes_and_mistake_hook(tmp_path: Path) -> None:
    # Step 1: 2 parallel read calls + 2 sequential write calls (first write fails -> second skipped)
    # Step 2: Model finishes cleanly after mistake reflection
    adapter = ScriptedProviderAdapter(
        [
            [
                ProviderStreamChunk(
                    content_delta="<|channel>thought\nCheck files\n<channel|>Inspect and edit",
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "r1",
                            "function": {"name": "fs_read", "arguments": '{"path":"a.py"}'},
                        },
                        {
                            "index": 1,
                            "id": "r2",
                            "function": {"name": "graph_query", "arguments": '{"mode":"overview"}'},
                        },
                        {
                            "index": 2,
                            "id": "w1",
                            "function": {"name": "fs_edit", "arguments": '{"path":"a.py"}'},
                        },
                        {
                            "index": 3,
                            "id": "w2",
                            "function": {"name": "exec_cmd", "arguments": '{"command":"pytest"}'},
                        },
                    ],
                    prompt_tokens=280,
                    completion_tokens=40,
                )
            ],
            [
                ProviderStreamChunk(
                    content_delta="Fixed after diagnosing mistake.",
                    prompt_tokens=410,
                    completion_tokens=12,
                )
            ],
        ]
    )
    cfg, layout, store, session, loop = await _setup_loop(tmp_path, adapter)
    try:
        active_reads = 0
        max_concurrent_reads = 0
        exec_called = False

        async def fake_read(tc: ToolCall) -> ToolExecutionResult:
            nonlocal active_reads, max_concurrent_reads
            active_reads += 1
            max_concurrent_reads = max(max_concurrent_reads, active_reads)
            await asyncio.sleep(0.02)
            active_reads -= 1
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name=tc.name, ok=True, output="1:aa| x=1"
            )

        async def fake_graph(tc: ToolCall) -> ToolExecutionResult:
            nonlocal active_reads, max_concurrent_reads
            active_reads += 1
            max_concurrent_reads = max(max_concurrent_reads, active_reads)
            await asyncio.sleep(0.02)
            active_reads -= 1
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name=tc.name, ok=True, output="Graph OK"
            )

        async def fake_edit(tc: ToolCall) -> ToolExecutionResult:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error="SyntaxError line 3",
                is_mutating=True,
            )

        async def fake_exec(tc: ToolCall) -> ToolExecutionResult:
            nonlocal exec_called
            exec_called = True
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name=tc.name, ok=True, output="ok", is_mutating=True
            )

        loop.register_tool("fs_read", fake_read)
        loop.register_tool("graph_query", fake_graph)
        loop.register_tool("fs_edit", fake_edit)
        loop.register_tool("exec_cmd", fake_exec)

        events = [
            ev
            async for ev in loop.run_turn(session=session, user_text="Fix a.py")
        ]
        assert max_concurrent_reads == 2
        assert exec_called is False  # Sequential guard skipped exec after fs_edit failed
        assert any(e.type == "mistake_reflection" for e in events)

        # Second model request must receive the mistake prompt and maintain Warm KV status
        assert len(adapter.requests) == 2
        tool_msgs = [m for m in adapter.requests[1].messages if m["role"] == "tool"]
        assert any("[Step failed — diagnose the exact mistake" in m["content"] for m in tool_msgs)
        assert any("Begin with `Mistake:`" in m["content"] for m in tool_msgs)
        assert any("Fix the reported line syntax and retry `fs_edit`." in m["content"] for m in tool_msgs)
        tele_events = [e for e in events if e.type == "telemetry"]
        assert tele_events[0].data["kv_cache_status"] == "Cold"
        assert tele_events[1].data["kv_cache_status"] == "Warm"
        status_stages = [e.data["stage"] for e in events if e.type == "status"]
        assert status_stages == ["preparing", "prefill", "tools", "prefill"]
    finally:
        await store.close()


async def test_doom_loop_breaker_trips_after_two_identical_failures(tmp_path: Path) -> None:
    failing_chunk = ProviderStreamChunk(
        content_delta='<|tool_call>call:exec_cmd{command: "pytest"}<tool_call|>',
        prompt_tokens=290,
        completion_tokens=20,
    )
    adapter = ScriptedProviderAdapter([[failing_chunk], [failing_chunk], [failing_chunk], [failing_chunk]])
    cfg, layout, store, session, loop = await _setup_loop(tmp_path, adapter)
    cfg.help_when_stuck = False  # how it goes on otherwise, see test_stuck.py
    try:
        calls = 0

        async def fail_exec(tc: ToolCall) -> ToolExecutionResult:
            nonlocal calls
            calls += 1
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error="exit_code=1",
                is_mutating=True,
            )

        loop.register_tool("exec_cmd", fail_exec)
        events = [ev async for ev in loop.run_turn(session=session, user_text="Run tests")]
        assert calls == 2  # the third is not carried out any more and brings a warning, the fourth ends the message
        said = [f"{m.content}\n{m.skill_note}" for m in await store.get_active_messages(session.id) if m.role == "tool"]
        assert ["If it comes once more, the app stops here" in text for text in said] == [False, False, True, False]
        assert said[2].startswith("ERROR: Not run again: you sent exactly this `exec_cmd` 2 times before")
        assert any(e.type == "doom_loop" for e in events)
        done = [e for e in events if e.type == "done"][-1]
        assert done.data["stopped_by"] == "doom_loop_breaker"
    finally:
        await store.close()


async def test_kv_warm_across_turns_and_cross_model_handoff(tmp_path: Path) -> None:
    adapter = ScriptedProviderAdapter(
        [
            [
                ProviderStreamChunk(
                    content_delta='<tool_call>{"name":"fs_read","arguments":{"path":"x.py"}}</tool_call>',
                    prompt_tokens=270,
                )
            ],
            [ProviderStreamChunk(content_delta="Read x.py", prompt_tokens=320)],
            [ProviderStreamChunk(content_delta="Followup answer", prompt_tokens=350)],
            [ProviderStreamChunk(content_delta="K2 resuming work", prompt_tokens=410)],
        ]
    )
    cfg, layout, store, session, loop = await _setup_loop(tmp_path, adapter)
    try:
        async def ok_read(tc: ToolCall) -> ToolExecutionResult:
            return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=True, output="1:aa| ok")

        loop.register_tool("fs_read", ok_read)

        # Turn 1
        [ev async for ev in loop.run_turn(session=session, user_text="Read x.py")]
        session = await store.get_session(session.id)
        assert session is not None

        # Turn 2 on SAME model -> KV must be Warm!
        t2_events = [ev async for ev in loop.run_turn(session=session, user_text="Explain x.py")]
        t2_tele = [e for e in t2_events if e.type == "telemetry"][-1]
        assert t2_tele.data["kv_cache_status"] == "Warm"

        # Switch to K2 Horizon -> triggers handoff block injection + Re-prefilled status
        session = await store.update_session_settings(
            session.id, active_model_id="IFM/k2-horizon-mova-36b-a4b"
        )
        t3_events = [ev async for ev in loop.run_turn(session=session, user_text="Continue")]
        t3_tele = [e for e in t3_events if e.type == "telemetry"][-1]
        assert t3_tele.data["kv_cache_status"] == "Re-prefilled"
        header_msg = adapter.requests[-1].messages[0]["content"]
        assert "MODEL HANDOFF FROM `google/gemma-4-26b-a4b-qat`" in header_msg
    finally:
        await store.close()


async def test_web_tool_is_blocked_when_disabled_and_abort_stops_stream(tmp_path: Path) -> None:
    adapter = ScriptedProviderAdapter(
        [
            [
                ProviderStreamChunk(
                    tool_call_deltas=[
                        {"index": 0, "id": "w", "function": {"name": "web", "arguments": '{"target":"python"}'}}
                    ]
                )
            ],
            [ProviderStreamChunk(content_delta="Web is off, please enable.")],
            [ProviderStreamChunk(content_delta="part1 "), ProviderStreamChunk(content_delta="part2")],
        ]
    )
    cfg, layout, store, session, loop = await _setup_loop(tmp_path, adapter)
    try:
        ev1 = [ev async for ev in loop.run_turn(session=session, user_text="Search python")]
        tool_res = [e for e in ev1 if e.type == "tool_result"][0]
        assert tool_res.data["ok"] is False
        assert "Web search is currently OFF" in tool_res.data["error"]

        # Test mid-stream cancellation
        cancel_ev = asyncio.Event()
        cancel_ev.set()
        session = await store.get_session(session.id)
        ev2 = [
            ev
            async for ev in loop.run_turn(
                session=session, user_text="Abort me", cancel_event=cancel_ev
            )
        ]
        assert ev2[-1].type == "aborted"
    finally:
        await store.close()


async def test_chat_only_loop_blocks_fs_tools_and_allows_optional_web(tmp_path: Path) -> None:
    adapter = ScriptedProviderAdapter(
        [
            [
                ProviderStreamChunk(
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "call_fs",
                            "function": {"name": "fs_read", "arguments": '{"path":"x.py"}'},
                        }
                    ]
                )
            ],
            [ProviderStreamChunk(content_delta="Answering directly without files.")],
            [
                ProviderStreamChunk(
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "call_web",
                            "function": {"name": "web", "arguments": '{"target":"python 3.13"}'},
                        }
                    ]
                )
            ],
            [ProviderStreamChunk(content_delta="Python 3.13 is out.")],
        ]
    )
    cfg, layout, store, session, loop = await _setup_loop(tmp_path, adapter)
    try:
        async def ok_web(tc: ToolCall) -> ToolExecutionResult:
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name="web", ok=True, output="Python 3.13 overview"
            )

        loop.register_tool("web", ok_web)
        session = await store.update_session_settings(session.id, chat_only=True)

        ev1 = [
            ev
            async for ev in loop.run_turn(
                session=session, user_text="Write a short poem about coding"
            )
        ]
        assert adapter.requests[0].messages[0]["content"] == CHAT_SYSTEM_PROMPT
        assert adapter.requests[0].tools == []
        fs_res = [e for e in ev1 if e.type == "tool_result"][0]
        assert fs_res.data["ok"] is False
        assert "Chat-only mode" in fs_res.data["error"]
        assert ev1[-1].type == "done"

        session = await store.update_session_settings(session.id, web_enabled=True)
        ev2 = [
            ev
            async for ev in loop.run_turn(
                session=session, user_text="Look up Python 3.13"
            )
        ]
        assert [t["function"]["name"] for t in adapter.requests[-1].tools] == ["web"]
        web_res = [e for e in ev2 if e.type == "tool_result"][0]
        assert web_res.data["ok"] is True
        assert ev2[-1].type == "done"
    finally:
        await store.close()


async def test_loop_emits_and_persists_thinking_tokens(tmp_path: Path) -> None:
    adapter = ScriptedProviderAdapter(
        [
            [
                ProviderStreamChunk(
                    thinking_delta="Tracing carefully across modules before replying.",
                    content_delta="Done.",
                    prompt_tokens=100,
                    completion_tokens=45,
                    thinking_tokens=37,
                )
            ],
            [
                ProviderStreamChunk(
                    content_delta="<|channel>thought\nChecking fallback estimator\n<channel|>Ok.",
                    prompt_tokens=120,
                    completion_tokens=20,
                )
            ],
        ]
    )
    cfg, layout, store, session, loop = await _setup_loop(tmp_path, adapter)
    try:
        ev1 = [ev async for ev in loop.run_turn(session=session, user_text="Reason please")]
        tele1 = [e for e in ev1 if e.type == "telemetry"][-1]
        assert tele1.data["thinking_tokens"] == 37

        session = await store.get_session(session.id)
        assert session is not None
        ev2 = [ev async for ev in loop.run_turn(session=session, user_text="Again")]
        tele2 = [e for e in ev2 if e.type == "telemetry"][-1]
        assert tele2.data["thinking_tokens"] > 0

        stored = await store.get_all_messages(session.id)
        assistants = [r.message for r in stored if r.message.role == "assistant"]
        assert assistants[0].thinking_tokens == 37
        assert (assistants[1].thinking_tokens or 0) > 0
    finally:
        await store.close()


async def test_mid_turn_provider_error_closes_tool_chain_in_db(tmp_path: Path) -> None:
    from harnass.providers.base import ProviderError

    class MidTurnFailAdapter(BaseProviderAdapter):
        def __init__(self) -> None:
            self.step = 0

        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(
            self,
            request: ProviderRequest,
            cancel_event: asyncio.Event | None = None,
        ) -> AsyncIterator[ProviderStreamChunk]:
            self.step += 1
            if self.step == 1:
                yield ProviderStreamChunk(
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "call_read",
                            "function": {"name": "fs_read", "arguments": '{"path":"x.py"}'},
                        }
                    ]
                )
                return
            yield ProviderStreamChunk(content_delta="Partial before crash")
            raise ProviderError("vk::Device::waitForFences: ErrorDeviceLost")

    cfg, layout, store, session, loop = await _setup_loop(tmp_path, MidTurnFailAdapter())
    try:
        async def ok_read(tc: ToolCall) -> ToolExecutionResult:
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name=tc.name, ok=True, output="1:aa| x=1"
            )

        loop.register_tool("fs_read", ok_read)
        events = [ev async for ev in loop.run_turn(session=session, user_text="Read x.py")]
        assert events[-1].type == "error"
        rows = await store.get_all_messages(session.id)
        assert [r.message.role for r in rows] == ["user", "assistant", "tool", "assistant"]
        closing = rows[-1].message
        assert closing.name == "stream_error"
        assert "Partial before crash" in closing.content
        assert "ErrorDeviceLost" in closing.content
    finally:
        await store.close()


async def test_empty_stream_error_uses_active_provider_label(tmp_path: Path) -> None:
    adapter = ScriptedProviderAdapter([[ProviderStreamChunk(content_delta="")]])
    cfg, layout, store, session, loop = await _setup_loop(tmp_path, adapter)
    try:
        session = await store.update_session_settings(
            session.id, provider=ProviderType.UNSLOTH_STUDIO
        )
        events = [ev async for ev in loop.run_turn(session=session, user_text="Hello")]
        assert events[-1].type == "error"
        assert "Unsloth Studio" in events[-1].data["message"]
        assert "LM Studio" not in events[-1].data["message"]
    finally:
        await store.close()


@pytest.mark.parametrize(
    ("error", "code", "hint"),
    [
        ("Command exited with code 127 (/bin/bash: line 1: python: command not found).", 127, "has `python3`, not `python`"),
        ("Command exited with code 1 (cd: /workspace: No such file or directory).", 1, "Use relative paths"),
        ("Command exited with code 1 (1 failed).", 1, ""),
    ],
)
def test_typical_mistakes_with_commands_get_a_hint(
    monkeypatch: pytest.MonkeyPatch, error: str, code: int, hint: str
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/python3" if name == "python3" else None)
    result = ToolExecutionResult(tool_call_id="1", tool_name="run", ok=False, output="", error=error, exit_code=code)
    found = recovery_hint(result)
    assert hint in found and bool(found) == bool(hint)


async def test_a_missing_program_is_explained_even_behind_a_pipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/python3" if name == "python3" else None)
    call = '<tool_call>{"name":"run","arguments":{"command":"python x.py | head"}}</tool_call>'
    adapter = ScriptedProviderAdapter(
        [[ProviderStreamChunk(content_delta=call)], [ProviderStreamChunk(content_delta="Done.")]]
    )
    _cfg, _layout, store, session, loop = await _setup_loop(tmp_path, adapter)

    async def _run(tc: ToolCall) -> ToolExecutionResult:
        output = "/bin/bash: line 1: python: command not found"  # `head` worked, so this counts as done
        return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=True, output=output)

    try:
        loop.register_tool("run", _run)
        _ = [ev async for ev in loop.run_turn(session=session, user_text="Run x.py")]
        answer = adapter.requests[1].messages[-1]["content"]
        assert answer.endswith("[This computer has `python3`, not `python`.]")
    finally:
        await store.close()


async def test_the_screen_hears_what_is_being_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A long file takes a while. Without this, the screen said "Thinking" until it was done."""
    monkeypatch.setattr("harnass.engine.turn.asking._TELL_EVERY_S", 0.0)
    call = json.dumps({"path": "todo.py", "old": "", "new": "one\ntwo\nthree\n"})
    pieces = [call[i : i + 9] for i in range(0, len(call), 9)]

    class Writes(ScriptedProviderAdapter):
        def is_away(self, model_id: str) -> bool:
            return True

        async def stream_chat(self, request, cancel_event=None):  # type: ignore[no-untyped-def]
            if any(m.get("role") == "tool" for m in request.messages):
                yield ProviderStreamChunk(content_delta="Done.")
                return
            yield ProviderStreamChunk(tool_call_deltas=[{"index": 0, "id": "c1", "function": {"name": "edit"}}])
            for piece in pieces:
                yield ProviderStreamChunk(tool_call_deltas=[{"index": 0, "function": {"arguments": piece}}])

    _, _, store, session, loop = await _setup_loop(tmp_path, Writes([]))
    events = [ev async for ev in loop.run_turn(session=session, user_text="write todo.py")]
    await store.close()
    heard = [ev.data for ev in events if ev.type == "tool_writing"]
    assert [h["target"] for h in heard][-1] == "todo.py" and heard[0]["target"] == ""
    assert [h["lines"] for h in heard] == sorted(h["lines"] for h in heard) and heard[-1] == {"tool": "edit", "target": "todo.py", "lines": 3}
    # Whether a service on the internet still remembers the chat is not known here
    assert {ev.data["kv_status"] for ev in events if ev.type == "status" and ev.data.get("stage") == "prefill"} == {None}
    assert {ev.data["timing"]["read_ms"] for ev in events if ev.type == "telemetry"} == {None}  # nor how fast it reads
