"""What services on the internet cost: read from their lists, counted for every answer, added up by chat, day and month."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import date
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.parser import what_is_written
from harnass.models import CloudUse
from harnass.providers.base import ProviderRequest
from harnass.providers.cloud_services import BY_ID, describe
from harnass.providers.openai_compat import OpenAICompatAdapter
from harnass.server import routes_cloud
from harnass.server.routes_cloud import build_cloud_router
from harnass.storage import SessionStore, db
from tests.test_cloud_services import KEY, StandIn, nothing_known, sse  # noqa: F401

PRICE = {"currency": "INR", "input": 14.0, "cached_input": 0.25, "output": 55.0}
ONE = (400 * 14 + 600 * 0.25 + 200 * 55) / 1e6  # an answer that reads 1,000 tokens, 600 of them again, and writes 200


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SessionStore]:
    store = SessionStore(tmp_path / "sessions.db")
    await store.initialize()
    yield store
    await store.close()


def answer(_body: dict[str, Any]) -> httpx.Response:
    usage = {"prompt_tokens": 1000, "completion_tokens": 200, "prompt_tokens_details": {"cached_tokens": 600}}
    return sse({"choices": [{"delta": {"content": "hello"}}]}, {"choices": [], "usage": usage})


def adapter_for(store: SessionStore, transport: Any) -> OpenAICompatAdapter:
    client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    adapter = OpenAICompatAdapter(HarnessConfig(cloud_keys={"sarvam": KEY}), client)
    adapter.on_use = store.add_cloud_use
    return adapter


def question(name: str = "m", **who: str) -> ProviderRequest:
    return ProviderRequest(model_id=f"cloud/sarvam/{name}", messages=[{"role": "user", "content": "hi " * 100}], **who)


@pytest.mark.parametrize(
    ("item", "cached"),
    [
        ({"pricing": PRICE}, 0.25),
        ({"metadata": {"pricing": {"input_tokens": 14, "cache_read_tokens": 0.25, "output_tokens": 55}}}, 0.25),
        ({"pricing": {"prompt": "0.000014", "completion": "0.000055", "input_cache_read": "0.00000025"}}, 0.25),
        ({"pricing": {"input": 14, "output": 55}}, None),
        ({"pricing": {"input": 14, "output": 55, "cached_input": 99}}, None),  # dearer than new text cannot be meant
    ],
)
def test_the_price_of_text_that_was_read_before(item: dict[str, Any], cached: float | None) -> None:
    model = describe(BY_ID["sarvam"], {"id": "m", **item})
    assert model and model.price
    assert (model.price.read, model.price.write, model.price.cached) == (14, 55, cached)
    # Without its own price it counts like new text, so the sum is never too low
    assert model.price.cost(1000, 600, 200) == pytest.approx(ONE if cached else (1000 * 14 + 200 * 55) / 1e6)


async def test_every_answer_is_counted_for_its_chat(store: SessionStore) -> None:
    adapter = adapter_for(store, StandIn(models=[{"id": "m", "pricing": PRICE}, {"id": "n"}], answer=answer))
    for who in ({"chat_id": "a"}, {"chat_id": "a:explore:7"}, {"session_id": "a"}, {"chat_id": "b"}):
        assert [c async for c in adapter.stream_chat(question(**who))]
    chat = await store.cloud_spending(session_id="a")
    assert chat.costs == {"INR": pytest.approx(3 * ONE)} and not chat.unpriced
    assert (chat.read_tokens, chat.cached_tokens, chat.written_tokens) == (3000, 1800, 600)
    assert (await store.cloud_spending(since="2000-01-01")).costs == {"INR": pytest.approx(4 * ONE)}

    assert [c async for c in adapter.stream_chat(question("n", chat_id="a"))]  # a model without a price in the list
    chat = await store.cloud_spending(session_id="a")
    assert chat.unpriced and chat.read_tokens == 4000 and chat.costs == {"INR": pytest.approx(3 * ONE)}


async def test_an_answer_that_was_stopped_costs_something_too(store: SessionStore) -> None:
    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for word in ("one ", "two ", "three "):
                yield f"data: {json.dumps({'choices': [{'delta': {'content': word}}]})}\n\n".encode()
            await asyncio.sleep(60)

    def slow(_body: dict[str, Any]) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Slow())

    adapter = adapter_for(store, StandIn(models=[{"id": "m", "pricing": PRICE}], answer=slow))
    async with aclosing(adapter.stream_chat(question(chat_id="a"))) as chunks:
        async for chunk in chunks:
            if "three" in chunk.content_delta:
                break
    chat = await store.cloud_spending(session_id="a")
    assert 300 // 4 <= chat.read_tokens < 85 and chat.written_tokens == 14 // 4 and chat.costs["INR"] > 0  # four letters a token


async def test_a_refused_question_and_a_broken_disk(store: SessionStore, caplog: pytest.LogCaptureFixture) -> None:
    adapter = adapter_for(store, StandIn(models=[{"id": "m", "pricing": PRICE}], answer=answer))

    async def broken(_use: CloudUse) -> None:
        raise OSError("disk full")

    adapter.on_use = broken
    assert [c async for c in adapter.stream_chat(question(chat_id="a"))]  # the answer comes all the same
    assert "could not be counted" in caplog.text and KEY not in caplog.text
    assert not adapter.is_away("qwen") and adapter.is_away("cloud/sarvam/m")


async def test_the_sums_of_a_chat_a_day_and_a_month(store: SessionStore, monkeypatch: pytest.MonkeyPatch) -> None:
    class Calendar(date):
        shown = date(2026, 12, 27)

        @classmethod
        def today(cls) -> date:
            return cls.shown

    monkeypatch.setattr(db, "date", Calendar)
    monkeypatch.setattr(routes_cloud, "date", Calendar)
    root = Path("/w/shop")
    chat = await store.create_session(workspace_root=root, title="t", provider=ProviderType.OPENAI_COMPAT, active_model_id="cloud/sarvam/m")
    for day, cost, currency in ((date(2026, 11, 30), 100, "INR"), (date(2026, 12, 1), 10, "INR"), (date(2026, 12, 27), 1, "INR"), (date(2026, 12, 27), 0.5, "USD")):
        Calendar.shown = day
        await store.add_cloud_use(CloudUse(session_id=chat.id, model_id="cloud/x/m", read_tokens=7, currency=currency, cost=cost))
    app = FastAPI()
    app.include_router(build_cloud_router(HarnessConfig(), store, lambda: asyncio.sleep(0)))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:

        async def sums(chat_id: str = "") -> list[dict[str, float]]:
            said = (await client.get("/cloud/use", params={"session_id": chat_id})).json()
            return [said[k]["costs"] for k in ("chat", "today", "month")]

        assert await sums(chat.id) == [{"INR": 111, "USD": 0.5}, {"INR": 1, "USD": 0.5}, {"INR": 11, "USD": 0.5}]
        await store.delete_session(chat.id)
        assert await sums() == [{}, {"INR": 1, "USD": 0.5}, {"INR": 11, "USD": 0.5}]


def test_what_a_model_is_writing() -> None:
    def pieces(name: str, text: str, size: int = 7) -> list[dict[str, Any]]:
        cut = [text[i : i + size] for i in range(0, len(text), size)]
        return [{"index": 1, "id": "c", "function": {"name": name}}, *({"index": 1, "function": {"arguments": c}} for c in cut)]

    done = [{"index": 0, "function": {"name": "read", "arguments": '{"path":"old.py"}'}}]
    call = json.dumps({"path": 'src/a "b".py', "old": "x\ny\n", "new": 'print("\\n")\nline two\nline three'})
    assert what_is_written(done + pieces("edit", call)) == {"tool": "edit", "target": r'src/a \"b\".py', "lines": 2}
    assert what_is_written(pieces("edit", call)[:3]) == {"tool": "edit", "target": "", "lines": 0}
    assert what_is_written(pieces("run", '{"command":"ls"}'))["tool"] == "run"
