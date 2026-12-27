"""The context meter shows what the model counts, not what the app guesses."""

import json
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine import token_scale
from harnass.engine.constitution import CONSTITUTION
from harnass.engine.prompt import estimate_tokens
from harnass.models import LoadedModelInfo
from harnass.providers import OpenAICompatAdapter
from harnass.providers._streaming import count_prompt_tokens
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.engine.loop import AgentLoop
from harnass.storage import SessionStore, WorkspaceLayout


@pytest.fixture(autouse=True)
def _nothing_learned_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(token_scale, "_scales", {})


def test_estimates_follow_the_exact_counts() -> None:
    assert token_scale.correct("s", "m", 500) == 500
    # The chat template adds 200 tokens. Text itself was estimated well
    token_scale.learn("s", "m", 400, 600)
    assert token_scale.correct("s", "m", 2_400) == 2_600
    token_scale.learn("s", "m", 2_400, 2_600)
    # Then comes text in another language, which takes twice as many tokens as estimated
    token_scale.learn("s", "m", 3_400, 4_600)
    assert token_scale.correct("s", "m", 4_400) == 6_600
    # A new session knows what the template adds, and another model knows nothing
    assert token_scale.correct("new", "m", 400) == 600
    assert token_scale.correct("s", "other", 400) == 400
    token_scale.learn("s", "m", 0, 10)  # counts that cannot be true change nothing
    assert token_scale.correct("s", "m", 3_400) == 4_600


def _llama_server(seen: list[tuple[str, dict]]) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((request.url.path, body))
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "<user>one two three"})
        return httpx.Response(200, json={"tokens": [1, 2, 3, 4]})

    return httpx.MockTransport(answer)


async def test_a_llama_server_counts_with_its_own_tokenizer() -> None:
    seen: list[tuple[str, dict]] = []
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    request = ProviderRequest(
        model_id="m",
        messages=[{"role": "user", "content": [{"type": "text", "text": "look"}, picture]}],
        tools=[{"type": "function"}],
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )
    async with httpx.AsyncClient(transport=_llama_server(seen)) as client:
        assert await count_prompt_tokens(client, "http://x", {}, request) == 4 + 1_000
    [(_, template), (_, split)] = seen
    assert "AAAA" not in json.dumps(template) and template["tools"] == request.tools
    assert template["chat_template_kwargs"] == {"enable_thinking": False}
    assert split["content"] == "<user>one two three"


async def test_other_servers_are_asked_only_once(tmp_path: Path) -> None:
    calls = 0

    def answer(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404, json={"detail": "Not Found"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        adapter = OpenAICompatAdapter(HarnessConfig(global_config_dir=tmp_path), client)
        request = ProviderRequest(model_id="m", messages=[])
        assert [await adapter.count_tokens(request) for _ in range(3)] == [None] * 3
        tries = calls
        assert await adapter.count_tokens(request) is None and calls == tries


class _Engine(BaseProviderAdapter):
    """Counts exactly if `exact` is set, and reports `used` tokens after each answer."""

    def __init__(self, *, exact: int | None = None, used: int | None = None) -> None:
        self.exact, self.used = exact, used
        self.requests: list[ProviderRequest] = []

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def count_tokens(self, request: ProviderRequest) -> int | None:
        return self.exact

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        self.requests.append(request)
        yield ProviderStreamChunk(content_delta="ok", prompt_tokens=self.used, finish_reason="stop")


async def _ask(tmp_path: Path, engine: _Engine, times: int = 1, **settings: int) -> list[dict]:
    """Ask in one session and return the data of all events that show a token count."""
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global", **settings)
    layout = WorkspaceLayout(tmp_path, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    try:
        session = await store.create_session(
            workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="m"
        )
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=engine)
        events = []
        for _ in range(times):
            async for event in loop.run_turn(session=session, user_text="hello", engine_context_length=4_096):
                if event.type in ("status", "telemetry"):
                    events.append({"type": event.type, **event.data})
            session = await store.get_session(session.id) or session
        return events
    finally:
        await store.close()


async def test_the_meter_shows_the_exact_count(tmp_path: Path) -> None:
    engine = _Engine(exact=3_000)
    events = await _ask(tmp_path, engine)
    assert next(e for e in events if e.get("stage") == "prefill")["prompt_tokens"] == 3_000
    assert next(e for e in events if e["type"] == "telemetry")["hot_tokens_estimate"] == 3_000
    # The answer gets the room that is really left: 4,096 - 3,000 and a small reserve
    assert engine.requests[0].max_tokens == 4_096 - 3_000 - 128


async def test_the_app_learns_from_servers_that_only_report_afterwards(tmp_path: Path) -> None:
    events = await _ask(tmp_path, _Engine(used=900), times=2)
    before = [e["prompt_tokens"] for e in events if e.get("stage") == "prefill"]
    shown = [e["hot_tokens_estimate"] for e in events if e["type"] == "telemetry"]
    assert shown == [900, 900]
    assert before[0] < 500 + estimate_tokens(CONSTITUTION) and 900 <= before[1] < 950  # the second time it knew


def test_a_chat_that_was_made_much_shorter_is_not_guessed_below_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    """The chat had grown fast with code. Drawn on, that line said 0 tokens, and Sarvam counted 4,469."""
    monkeypatch.setattr(token_scale, "_scales", {})
    token_scale.learn("s", "m", 50_000, 68_500)
    token_scale.learn("s", "m", 54_859, 76_000)
    assert token_scale.correct("s", "m", 4_285) == 4_285
    assert token_scale.correct("s", "m", 53_000) == 73_131  # close to the last count, the line is right
    token_scale.learn("t", "n", 50_000, 80_000)
    token_scale.learn("t", "n", 60_000, 90_000)  # grew slowly: the line would say 34,000
    assert token_scale.correct("t", "n", 4_000) == 6_000
