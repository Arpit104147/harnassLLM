"""Tests for the speed and time numbers shown under every answer."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.loop import AgentLoop
from harnass.models import AnswerTiming, ChatMessage, LoadedModelInfo
from harnass.providers._streaming import stream_openai_chat
from harnass.providers.base import (
    BaseProviderAdapter,
    EngineTiming,
    ProviderRequest,
    ProviderStreamChunk,
)
from harnass.storage import SessionStore, WorkspaceLayout


class _Scripted(BaseProviderAdapter):
    """Answers with the given last pieces, one list per question."""

    def __init__(self, *endings: ProviderStreamChunk) -> None:
        self.endings = list(endings)

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(
        self, request: ProviderRequest, cancel_event: asyncio.Event | None = None
    ) -> AsyncIterator[ProviderStreamChunk]:
        await asyncio.sleep(0.03)
        yield ProviderStreamChunk(content_delta="Hello")
        await asyncio.sleep(0.02)
        yield self.endings.pop(0)


async def _ask(tmp_path: Path, adapter: _Scripted, questions: list[str]) -> list[AnswerTiming]:
    """Ask in one chat and return what was saved with each answer."""
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "cfg")
    layout = WorkspaceLayout(tmp_path, config.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    try:
        loop = AgentLoop(config=config, layout=layout, store=store, adapter=adapter)
        session = await store.create_session(
            workspace_root=tmp_path,
            provider=ProviderType.LM_STUDIO,
            active_model_id="m",
            chat_only=True,
        )
        for question in questions:
            events = [e async for e in loop.run_turn(session=session, user_text=question)]
            session = await store.get_session(session.id) or session
            sent = next(e.data["timing"] for e in events if e.type == "telemetry")
            rows = await store.get_all_messages(session.id)
            assert rows[-1].message.timing == AnswerTiming.model_validate(sent)
        return [r.message.timing for r in rows if r.message.role == "assistant"]
    finally:
        await store.close()


async def test_the_engines_own_numbers_are_used_and_saved(tmp_path: Path) -> None:
    ending = ProviderStreamChunk(
        prompt_tokens=900,
        completion_tokens=50,
        finish_reason="stop",
        timing=EngineTiming(read_tokens=200, read_ms=1000.0, written_tokens=50, write_ms=5000.0),
    )
    [timing] = await _ask(tmp_path, _Scripted(ending), ["hi"])
    assert (timing.read_speed, timing.write_speed) == (200.0, 10.0)
    assert not timing.estimated
    assert timing.summary() == (
        f"10.0 tok/s, 50 tokens, {timing.first_token_ms / 1000:.1f} s to first token, "
        f"read 200 tokens at 200 tok/s, {(timing.first_token_ms + 5000) / 1000:.1f} s in total"
    )


async def test_text_the_engine_still_remembers_does_not_count_as_read(tmp_path: Path) -> None:
    long_question = "word " * 400
    first = ProviderStreamChunk(prompt_tokens=500, completion_tokens=5, finish_reason="stop")
    second = ProviderStreamChunk(prompt_tokens=520, completion_tokens=5, finish_reason="stop")
    third = ProviderStreamChunk(
        prompt_tokens=540, cached_tokens=530, completion_tokens=5, finish_reason="stop"
    )
    timings = await _ask(tmp_path, _Scripted(first, second, third), [long_question, "and?", "ok"])
    assert all(t.estimated for t in timings)
    assert timings[0].read_tokens == 500
    assert timings[1].read_tokens < 60  # only what was added
    assert timings[2].read_tokens == 10  # the server said so itself


@pytest.mark.parametrize(
    ("last_piece", "expected"),
    [
        (
            '"timings":{"cache_n":7,"prompt_n":3,"prompt_ms":30.5,"predicted_n":2,"predicted_ms":50.0}',
            EngineTiming(3, 30.5, 2, 50.0),
        ),
        ('"timings":{"prompt_n":3}', None),
        ('"usage":{"prompt_tokens":10,"prompt_tokens_details":{"cached_tokens":8}}', 8),
    ],
)
async def test_reads_the_numbers_from_the_stream(last_piece: str, expected: object) -> None:
    body = (
        'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
        f'data: {{"choices":[],{last_piece}}}\n\ndata: [DONE]\n\n'
    )
    transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)
    )
    async with httpx.AsyncClient(transport=transport) as client:
        request = ProviderRequest(model_id="m", messages=[])
        chunks = [c async for c in stream_openai_chat(client, "http://x/v1", {}, request)]
    found = [c.timing or c.cached_tokens for c in chunks if c.timing or c.cached_tokens]
    assert found == ([expected] if expected else [])


async def test_a_chat_from_before_this_feature_still_opens(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions.db")
    await store.initialize()
    session = await store.create_session(
        workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="m"
    )
    await store.append_message(session.id, ChatMessage(role="assistant", content="hi"), 1)
    await store._require_conn().execute("ALTER TABLE messages DROP COLUMN timing_json")
    await store.close()
    store = SessionStore(tmp_path / "sessions.db")
    await store.initialize()
    try:
        [row] = await store.get_all_messages(session.id)
        assert (row.message.content, row.message.timing) == ("hi", None)
    finally:
        await store.close()
