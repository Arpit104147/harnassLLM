"""Chats with models at a service are shortened later, where reading them again costs little."""

from collections.abc import AsyncIterator
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest

from harnass.config import BENCHMARK_SOFT_TOKEN_CAP, HarnessConfig, ProviderType
from harnass.engine.archive import ChunkArchiver, chat_limits
from harnass.engine.loop import AgentLoop
from harnass.engine.prompt import PromptAssembler
from harnass.engine.recall import find_earlier
from harnass.providers import cloud
from harnass.models import ChatMessage, SessionInfo, ToolCall, ToolExecutionResult
from harnass.providers.cloud_services import BY_ID, SERVICES, describe
from harnass.providers.openai_compat import OpenAICompatAdapter, service_at
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout
from tests.test_shorter_chats import Model, assert_pairs
from tests.test_cloud_services import KEY, StandIn, ask, nothing_known, refuse, says, sse  # noqa: F401

CHEAP = {"currency": "INR", "input": 10, "cached_input": 0.25, "output": 25}
MODELS = [{"id": "cheap", "pricing": CHEAP, "context_length": 128_000}, {"id": "dear", "pricing": {"input": 10, "output": 25}}]


def chat_with(model: str, provider: ProviderType = ProviderType.OPENAI_COMPAT) -> SessionInfo:
    return SessionInfo(id="s", title="", workspace_root="/tmp", provider=provider, active_model_id=model)


def limits(model: str, context: int | None = None, **settings: Any) -> tuple[int, int]:
    return chat_limits(HarnessConfig(**settings), context, chat_with(model))


@pytest.mark.parametrize(
    ("pricing", "late"),
    [
        (CHEAP, True),
        ({"input": 200, "cached_input": 20, "output": 950}, True),
        ({"input": 126, "cached_input": 20, "output": 390}, False),  # a sixth is still much, for every step
        ({"input": 10, "output": 25}, False),  # its list knows no lower price
        ({"input": 0, "output": 0}, True),
    ],
)
def test_the_price_of_reading_again_decides(pricing: dict[str, Any], late: bool) -> None:
    model = describe(BY_ID["groq"], {"id": "m", "pricing": pricing})
    assert model and model.long_chat == (40_000 if late else 0)


def test_services_without_prices_in_their_list() -> None:
    def late(service: str, *names: str) -> list[bool]:
        return [bool((model := describe(BY_ID[service], {"id": name})) and model.long_chat) for name in names]

    assert late("openai", "gpt-5", "gpt-6-mini", "gpt-4.1", "o3") == [True, True, False, False]
    assert late("anthropic", "claude-opus-5-6") == late("deepseek", "deepseek-chat") == [True]
    assert late("google", "models/gemini-2.5-flash", "gemini-3-pro", "gemini-2.0-flash") == [True, True, False]
    assert late("moonshot", "kimi-k3", "kimi-k2.6") == [True, False]
    assert not any(late(s.id, "some-model")[0] for s in SERVICES)
    dear = describe(BY_ID["openai"], {"id": "gpt-5", "pricing": {"input": 10, "output": 25}})
    assert dear and not dear.long_chat  # what the list says counts more


async def test_from_when_on_a_chat_is_long() -> None:
    assert limits("cloud/sarvam/cheap") == (10_000, 2_800)  # nobody has asked for the list yet
    await StandIn(models=MODELS).connect(BY_ID["sarvam"]).list_models()
    assert limits("cloud/sarvam/cheap") == (40_000, 11_200)
    assert limits("cloud/sarvam/dear") == limits("a-model-here.gguf") == (10_000, 2_800)
    assert limits("cloud/sarvam/cheap", context=16_000) == (12_000, 3_360)  # the model cannot hold more
    assert chat_limits(HarnessConfig(), None, chat_with("cheap", ProviderType.LM_STUDIO)) == (10_000, 2_800)
    # Somebody whose chats here are longer than that does not get shorter ones online
    assert limits("cloud/sarvam/cheap", soft_token_cap=90_000)[0] == limits("cloud/sarvam/dear", soft_token_cap=90_000)[0] == 90_000


async def test_what_the_user_chose_counts_for_every_service() -> None:
    await StandIn(models=MODELS).connect(BY_ID["sarvam"]).list_models()
    for model in ("cloud/sarvam/cheap", "cloud/sarvam/dear", "cloud/groq/never-seen"):
        assert limits(model, online_token_cap=5_000) == (5_000, 2_800)
        expected = (96_000, 26_880) if model == "cloud/sarvam/cheap" else (200_000, 56_000)
        assert limits(model, online_token_cap=200_000) == expected
    assert limits("a-model-here.gguf", online_token_cap=200_000) == (10_000, 2_800)
    # Half of a chat stays here, so half of it stays there as well
    assert limits("cloud/sarvam/cheap", rollover_floor_tokens=5_000) == (40_000, 20_000)
    assert limits("cloud/sarvam/cheap", 32_000, rollover_floor_tokens=5_000) == (24_000, 12_000)


@pytest.mark.parametrize(
    ("header", "said", "expected"),
    [
        ("x-ratelimit-limit-tokens", "30000", 15_000),
        ("anthropic-ratelimit-input-tokens-limit", "50000", 25_000),
        ("x-ratelimit-limit-tokens", "2000000", 40_000),
        ("x-ratelimit-limit-tokens", "6000", 10_000),  # not shorter than here
        ("x-ratelimit-limit-tokens", "30,000 per minute", 40_000),
        ("x-other", "30000", 40_000),
    ],
)
async def test_a_new_account_may_send_less_in_a_minute(header: str, said: str, expected: int) -> None:
    """A question of 40,000 tokens would be refused for ever where only 30,000 are allowed in a minute."""

    def answer(_body: dict[str, Any]) -> httpx.Response:
        response = says()
        response.headers[header] = said
        return response

    link = StandIn(models=MODELS, answer=answer).connect(BY_ID["sarvam"])
    await link.list_models()
    await ask(link, "cheap")
    assert limits("cloud/sarvam/cheap")[0] == expected
    await link.list_models(fresh=True)  # a new list does not make the app forget it
    assert limits("cloud/sarvam/cheap")[0] == expected
    assert limits("cloud/sarvam/cheap", online_token_cap=100_000)[0] == 96_000


async def test_a_refusal_says_the_limit_as_well() -> None:
    def full(_body: dict[str, Any]) -> httpx.Response:
        response = refuse("Request too large on tokens per min (TPM): Limit 30000, Requested 38000.", 413)
        response.headers["x-ratelimit-limit-tokens"] = "30000"
        return response

    link = StandIn(full, models=MODELS).connect(BY_ID["sarvam"])
    await link.list_models()
    with pytest.raises(Exception, match="too large"):
        await ask(link, "cheap")
    assert limits("cloud/sarvam/cheap")[0] == 15_000


@pytest.mark.parametrize(
    ("saved", "online"),
    [({}, 0), ({"soft_token_cap": 10_000}, 0), ({"soft_token_cap": 300_000}, 300_000), ({"soft_token_cap": 300_000, "online_token_cap": 0}, 0)],
)
def test_who_had_chosen_a_limit_keeps_it_online(tmp_path: Path, saved: dict[str, int], online: int) -> None:
    (tmp_path / "settings.json").write_text(json.dumps(saved))
    config = HarnessConfig.load_with_user_settings(global_config_dir=tmp_path)
    assert config.online_token_cap == online
    config.save_user_settings()
    assert HarnessConfig.load_with_user_settings(global_config_dir=tmp_path).online_token_cap == online


def test_a_limit_for_one_run_counts_everywhere(tmp_path: Path) -> None:
    config = HarnessConfig.load_with_user_settings(global_config_dir=tmp_path)
    assert config.with_benchmark_overrides(soft_token_cap=7_000).online_token_cap == 7_000
    assert config.with_benchmark_overrides(benchmark_mode=True).online_token_cap == BENCHMARK_SOFT_TOKEN_CAP
    assert HarnessConfig.load_with_user_settings(global_config_dir=tmp_path, benchmark_mode=True).online_token_cap == BENCHMARK_SOFT_TOKEN_CAP


def test_the_setting_is_checked(tmp_path: Path) -> None:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "g")
    with TestClient(create_app(config)) as client:
        assert client.get("/settings").json()["online_token_cap"] == 0
        assert client.patch("/settings", json={"online_token_cap": 300_000}).json()["online_token_cap"] == 300_000
        assert client.patch("/settings", json={"soft_token_cap": 20_000}).json()["online_token_cap"] == 300_000
        assert client.patch("/settings", json={"online_token_cap": 0}).json()["online_token_cap"] == 0
        assert [client.patch("/settings", json={"online_token_cap": n}).status_code for n in (500, -1, 1_000_001)] == [422] * 3


@pytest.mark.parametrize(("model", "shortened"), [("cheap", False), ("dear", True)])
async def test_a_message_with_many_files_stays_whole(tmp_path: Path, model: str, shortened: bool) -> None:
    """In a real task, a chat with room for 128,000 tokens was shortened five times, and the model read six files again."""
    for n in range(6):
        (tmp_path / f"part{n}.py").write_text("".join(f"VALUE_{n}_{i} = 'what line {i} of part {n} of this program is about, in many words'\n" for i in range(100)))

    def answer(body: dict[str, Any]) -> httpx.Response:
        done = len(stand.bodies)
        if done > 6:
            return says("All parts are read.")
        call = {"index": 0, "id": f"c{done}", "type": "function", "function": {"name": "read", "arguments": json.dumps({"path": f"part{done - 1}.py"})}}
        return sse({"choices": [{"delta": {"tool_calls": [call]}}]}, {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})

    stand = StandIn(models=MODELS, answer=answer)
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".g", cloud_keys={"sarvam": KEY}, auto_index_graph=False)
    layout = WorkspaceLayout(tmp_path, config.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    adapter = OpenAICompatAdapter(config, httpx.AsyncClient(transport=httpx.MockTransport(stand)))
    await adapter.list_models()
    session = await store.create_session(workspace_root=tmp_path, provider=ProviderType.OPENAI_COMPAT, active_model_id=f"cloud/sarvam/{model}")
    loop = AgentLoop(config=config, layout=layout, store=store, adapter=adapter)

    async def read(call: ToolCall) -> ToolExecutionResult:
        return ToolExecutionResult(tool_call_id=call.id, tool_name="read", ok=True, output=(tmp_path / call.arguments["path"]).read_text())

    loop.tool_handlers["read"] = read
    events: AsyncIterator[Any] = loop.run_turn(session=session, user_text="Read all parts and tell me what they are for.", engine_context_length=128_000)
    seen = [e async for e in events]
    await store.close()

    assert seen[-1].type == "done"
    assert any(e.type == "rollover" for e in seen) is shortened
    [last] = {e.data["soft_token_cap"] for e in seen if e.type == "telemetry"}
    assert last == (10_000 if shortened else 40_000)
    first_file = any("VALUE_0_60 =" in str(m.get("content")) for m in stand.bodies[-1]["messages"])
    assert first_file is not shortened


async def test_known_context_caps_a_million_without_the_window() -> None:
    await StandIn(models=MODELS).connect(BY_ID["sarvam"]).list_models()
    assert limits("cloud/sarvam/cheap", online_token_cap=1_000_000) == limits(
        "cloud/sarvam/cheap", 128_000, online_token_cap=1_000_000
    ) == (96_000, 26_880)


async def _long_chat(store: SessionStore, root: Path, counts: list[int]) -> SessionInfo:
    session = await store.create_session(
        workspace_root=root, provider=ProviderType.OPENAI_COMPAT, active_model_id="cloud/sarvam/cheap"
    )
    for turn, count in enumerate(counts, 1):
        question = "Build this exactly.\nKeep port 8443." if turn == 1 else f"Check part {turn}."
        await store.append_message(session.id, ChatMessage(role="user", content=question), turn)
        for step in range(count):
            call = ToolCall(id=f"step_{turn}_{step}", name="read", arguments={"path": "main.py"})
            await store.append_message(session.id, ChatMessage(role="assistant", tool_calls=[call]), turn)
            result = ChatMessage(role="tool", name="read", tool_call_id=call.id, content=f"result{turn}x{step} " + "data " * 857)
            await store.append_message(session.id, result, turn)
        await store.append_message(session.id, ChatMessage(role="assistant", content=f"Part {turn} passed."), turn)
    return session


@pytest.mark.parametrize(("route", "mode", "counts"), [
    ("compress", "llm", [4, 38, 38]),
    ("compress", "fast", [4, 38, 38]),
    ("archive", "", [4, 38, 38]),
    ("compress", "llm", [80]),
])
async def test_manual_route_budgets_recent_steps(tmp_path: Path, route: str, mode: str, counts: list[int]) -> None:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".g", online_token_cap=1_000_000)
    model = Model("Goal:\n- Ship the app.\n\nOpen / Next:\n- " + "test it " * 500, away=True)
    app = create_app(config, adapter_overrides={ProviderType.OPENAI_COMPAT: model})
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        store = app.state.store
        session = await _long_chat(store, tmp_path, counts)
        body = {"context_length": 128_000, **({"mode": mode} if mode else {})}
        result = (await client.post(f"/sessions/{session.id}/{route}", json=body)).json()
        assert 95_000 <= result["before_tokens"] <= 98_000
        assert result["triggered"] and result["after_tokens"] <= 6_000
        assert result["context_breakdown"]["free_tokens"] == 96_000 - result["after_tokens"]
        saved = await store.get_session(session.id)
        assert saved.compressed_summary_mode == mode and bool(saved.compressed_summary) == bool(mode)
        assert len(model.asked) == int(mode == "llm")
        active = await store.get_active_messages(session.id)
        prompt = PromptAssembler.assemble(
            **PromptAssembler.basis(config, WorkspaceLayout(tmp_path, config.global_config_dir), saved),
            active_messages=active, archive_manifest=result["manifest"],
        )
        assert prompt.estimated_tokens == result["after_tokens"] == saved.last_prompt_tokens
        assert_pairs(prompt.messages)
        text = "\n".join(m["content"] or "" for m in prompt.messages)
        assert "Build this exactly.\nKeep port 8443." in text and saved.compressed_summary in text
        assert active[-1].content == f"Part {len(counts)} passed."
        assert active[0].content.startswith("Check part 3." if len(counts) == 3 else "Build this exactly.")
        assert f"result{len(counts)}x{counts[-1] - 1} " in text
        assert await store.search_archive_fts(session.id, "result1x0")
        archive = f"/sessions/{session.id}/archives"
        [chunk] = (await client.get(archive)).json()["chunks"]
        page = (await client.get(archive + "/read", params={"chunk_name": chunk["chunk_name"]})).json()
        assert "result1x0" in page["content"]
        assert "result1x0" in await find_earlier(store, session.id, "result1x0", include_tool_results=True)
        if len(counts) == 3:
            assert "Build this exactly.\nKeep port 8443." in page["content"]
            assert "Keep port 8443." in await find_earlier(store, session.id, "port 8443")
        rows = await store.get_all_messages(session.id, include_archived=True)
        assert len(rows) == 160 + len(counts) * 2
        assert [r.message.content for r in rows if r.message.role == "user"] == [
            "Build this exactly.\nKeep port 8443.", *(f"Check part {n}." for n in range(2, len(counts) + 1)),
        ]


async def test_missing_context_shortens_on_next_question_even_after_restart(tmp_path: Path) -> None:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".g", online_token_cap=1_000_000)
    layout = WorkspaceLayout(tmp_path, config.global_config_dir)
    layout.ensure_initialized()
    await StandIn(models=MODELS).connect(BY_ID["sarvam"]).list_models()
    for _ in range(2):
        store = SessionStore(layout.sessions_db_path)
        await store.initialize()
        try:
            session = await _long_chat(store, tmp_path, [5, 40, 40])
            model = Model("Done.", away=True)
            loop = AgentLoop(config=config, layout=layout, store=store, adapter=model)
            events = [event async for event in loop.run_turn(session=session, user_text="Check the newest result.")]
            assert any(e.type == "rollover" and e.data["triggered"] for e in events)
            telemetry = next(e.data for e in events if e.type == "telemetry")
            assert telemetry["soft_token_cap"] == 96_000 and telemetry["engine_context_length"] == 128_000
            assert "Check the newest result." in model.asked[-1].messages[-1]["content"]
        finally:
            await store.close()
        cloud._lists.clear()


async def test_long_first_request_survives_and_checkpoint_clears_summary(tmp_path: Path) -> None:
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".g", online_token_cap=1_000_000)
    app = create_app(cfg, adapter_overrides={ProviderType.OPENAI_COMPAT: Model()})
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        store = app.state.store
        session = await store.create_session(
            workspace_root=tmp_path, provider=ProviderType.OPENAI_COMPAT, active_model_id="cloud/sarvam/cheap",
        )
        url = f"/sessions/{session.id}"
        request = "Follow every rule.\n" + "Keep this line exactly as written.\n" * 950 + "End of the original request."
        await store.append_message(session.id, ChatMessage(role="user", content=request), 1)
        await store.append_message(session.id, ChatMessage(role="assistant", content="First part finished."), 1)
        await store.append_message(session.id, ChatMessage(role="user", content="What's next?"), 2)
        await store.append_message(session.id, ChatMessage(role="assistant", content="Review."), 2)
        done = (await client.post(url + "/compress", json={"mode": "fast", "context_length": 128_000})).json()
        assert request in done["manifest"] and done["after_tokens"] > 6_000
        assert "6,000" in done["kept_reason"] and "user text" in done["kept_reason"]
        await client.post(url + "/compress", json={"mode": "fast", "all_turns": True})
        assert not await store.get_active_messages(session.id)
        reset = (await client.post(url + "/checkpoint", json={"context_length": 64_000})).json()
        assert reset["triggered"] and reset["context_breakdown"]["free_tokens"] == 48_000 - reset["after_tokens"]
        assert "End of the original request." not in reset["manifest"]
        saved = await store.get_session(session.id)
        assert not saved.compressed_summary and not saved.compressed_summary_mode
        assert await store.search_archive_fts(session.id, "written")
        switched = await store.update_session_settings(session.id, active_model_id="cloud/sarvam/different")
        assert chat_limits(cfg, None, switched)[0] == 1_000_000


async def test_service_contexts_are_separate_and_refresh_on_relisting(tmp_path: Path) -> None:
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".g", online_token_cap=1_000_000)
    sarvam = StandIn()
    groq = StandIn(models=[{"id": "shared", "context_length": 32_000}])

    class Services(Model):
        async def list_models(self) -> list[Any]:
            first = await sarvam.connect(BY_ID["sarvam"]).list_models(fresh=True)
            return first + await groq.connect(BY_ID["groq"]).list_models(fresh=True)

    app = create_app(cfg, adapter_overrides={ProviderType.OPENAI_COMPAT: Services()})
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        store = app.state.store
        sessions = [await store.create_session(
            workspace_root=tmp_path, provider=ProviderType.OPENAI_COMPAT, active_model_id=f"cloud/{service}/shared",
        ) for service in ("sarvam", "groq")]
        for size in (128_000, 64_000):
            sarvam.models = [{"id": "shared", "context_length": size}]
            assert (await client.get("/models?provider=openai_compat")).status_code == 200
            # A still-open window may send the size from before the refresh.
            current = await store.get_session(sessions[0].id)
            assert current.online_context_length == size
            assert await ChunkArchiver(config=cfg, store=store).resolve_context(current, 128_000) == size
            assert await ChunkArchiver(config=cfg, store=store).resolve_context(current, 16_000) == 16_000
            cloud._lists.clear()
            saved = [await store.get_session(s.id) for s in sessions]
            assert [s.online_context_length for s in saved] == [size, 32_000]
            assert [chat_limits(cfg, None, s)[0] for s in saved] == [size * 3 // 4, 24_000]


async def test_custom_services_with_the_same_model_keep_their_own_size(tmp_path: Path) -> None:
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".g", online_token_cap=1_000_000)
    app = create_app(cfg, adapter_overrides={ProviderType.OPENAI_COMPAT: Model()})
    async with app.router.lifespan_context(app):
        store = app.state.store
        archiver = ChunkArchiver(config=cfg, store=store)
        sizes = {"https://one.example/v1": 128_000, "https://two.example/v1": 32_000}
        session = await store.create_session(workspace_root=tmp_path, provider=ProviderType.OPENAI_COMPAT, active_model_id="shared")
        for url, size in sizes.items():
            cfg.custom_url = url
            current = await store.get_session(session.id)
            assert current.online_context_length is None
            await StandIn(models=[{"id": "shared", "context_length": size}]).connect(service_at(url)).list_models()
            assert await archiver.resolve_context(current, None) == size
        for live in (True, False):
            if not live:
                cloud._lists.clear()
            for url, size in sizes.items():
                cfg.custom_url = url
                current = await store.get_session(session.id)
                assert current.online_context_length == size
                assert chat_limits(cfg, None, current)[0] == size * 3 // 4
