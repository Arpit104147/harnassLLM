"""Services on the internet: stand-ins that are as strict as the real ones, and what the app learns from them."""

import asyncio
import socket
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.providers import cloud, openai_compat
from harnass.providers._streaming import build_client
from harnass.providers.base import ProviderError, ProviderRequest, ProviderStreamChunk
from harnass.providers.cloud import CloudConnection
from harnass.providers.cloud_services import BY_ID, SERVICES, Service, describe, split_id
from harnass.providers.openai_compat import OpenAICompatAdapter, is_nearby, service_at
from harnass.runtime.problem_report import _without_private
from harnass.server import create_app, routes_cloud
from harnass.server.routes_cloud import clean_key

TOOL = {"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}
KEY = "secret-key-1234567"


@pytest.fixture(autouse=True)
def nothing_known(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Start without memory, and do not really wait."""
    waited: list[float] = []

    async def pause(seconds: float, _cancel: Any) -> None:
        waited.append(seconds)

    for name in ("_learned", "_lists", "_kept"):
        monkeypatch.setattr(cloud, name, type(getattr(cloud, name))())
    monkeypatch.setattr(cloud, "_pause", pause)
    return waited


def sse(*events: dict[str, Any]) -> httpx.Response:
    text = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=text)


def says(text: str = "hello", **delta: Any) -> httpx.Response:
    return sse({"choices": [{"delta": {"content": text, **delta}}]}, {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2}})


class StandIn:
    """Answers like a service. `rules` looks at the body and returns a refusal, or None."""

    def __init__(self, rules: Any = lambda body: None, models: Any = None, answer: Any = None) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.headers: list[httpx.Headers] = []
        self.rules, self.models, self.answer = rules, models or [{"id": "m"}], answer or (lambda body: says())

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.headers.append(request.headers)
        if request.method == "GET":
            return httpx.Response(200, json={"data": self.models})
        self.bodies.append(body := json.loads(request.content))
        return self.rules(body) or self.answer(body)

    def connect(self, service: Service, key: str = KEY) -> CloudConnection:
        return CloudConnection(service, key, httpx.AsyncClient(transport=httpx.MockTransport(self)))


def refuse(text: str, status: int = 400) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": text}})


async def ask(link: CloudConnection, name: str = "m", **more: Any) -> list[ProviderStreamChunk]:
    messages = more.pop("messages", [{"role": "user", "content": "hi"}])
    request = ProviderRequest(model_id=f"cloud/{link.service.id}/{name}", messages=messages, **more)
    return [chunk async for chunk in link.stream_chat(request, name)]


def text_of(chunks: list[ProviderStreamChunk]) -> str:
    return "".join(c.content_delta for c in chunks)


async def test_only_what_all_know_is_sent() -> None:
    stand = StandIn()
    extra = {"chat_template_kwargs": {"enable_thinking": False}}
    assert text_of(await ask(stand.connect(BY_ID["sarvam"]), tools=[TOOL], extra_body=extra)) == "hello"
    assert set(stand.bodies[0]) == {"model", "messages", "stream", "stream_options", "max_tokens", "tools", "tool_choice"}
    assert stand.headers[0]["authorization"] == f"Bearer {KEY}"


async def test_a_refused_field_is_changed_once_and_then_remembered() -> None:
    def strict(body: dict[str, Any]) -> httpx.Response | None:
        if "stream_options" in body:
            return httpx.Response(422, json={"detail": [{"loc": ["body", "stream_options"], "msg": "Extra inputs are not permitted"}]})
        if "max_tokens" in body:
            return refuse("Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead.")
        if body["max_completion_tokens"] > 2048:
            return refuse("`max_completion_tokens` must be less than or equal to `2048`, the maximum value for this model")
        return None

    stand = StandIn(strict)
    link = stand.connect(BY_ID["groq"])
    assert text_of(await ask(link)) == "hello"
    assert len(stand.bodies) == 4 and stand.bodies[-1]["max_completion_tokens"] == 2048
    assert text_of(await ask(link)) == "hello"
    assert len(stand.bodies) == 5  # right from the start


async def test_openai_models_that_do_not_think_with_tools() -> None:
    def rules(body: dict[str, Any]) -> httpx.Response | None:
        if body.get("tools") and body.get("reasoning_effort") != "none":
            return refuse("Function tools with reasoning_effort are not supported for gpt-5.6 in /v1/chat/completions. "
                          "Please use /v1/responses or set reasoning_effort to 'none'.")  # fmt: skip
        return None

    stand = StandIn(rules, models=[{"id": "gpt-5.6"}])
    link = stand.connect(BY_ID["openai"])
    [model] = await link.list_models()
    assert model.reasoning_levels == ["low", "medium", "high"]
    await ask(link, "gpt-5.6", tools=[TOOL], extra_body={"reasoning_effort": "high"})
    assert [b.get("reasoning_effort") for b in stand.bodies] == ["high", "none"]


CALL = {"index": 0, "id": "call_7", "type": "function", "function": {"name": "read", "arguments": "{}"}}
AFTER = [
    {"role": "user", "content": "look"},
    {"role": "assistant", "content": "", "tool_calls": [{k: v for k, v in CALL.items() if k != "index"}]},
    {"role": "tool", "tool_call_id": "call_7", "content": "done"},
]


async def test_the_thinking_of_a_step_goes_back_where_it_is_wanted() -> None:
    def answer(body: dict[str, Any]) -> httpx.Response:
        return sse({"choices": [{"delta": {"reasoning_content": "I look first."}}]}, {"choices": [{"delta": {"tool_calls": [CALL]}}]})

    deepseek = StandIn(answer=answer)
    link = deepseek.connect(BY_ID["deepseek"])
    await ask(link, tools=[TOOL])
    await ask(link, tools=[TOOL], messages=AFTER)
    assert deepseek.bodies[1]["messages"][1]["reasoning_content"] == "I look first."

    # Nobody told the app about this one: it learns that the thinking is wanted
    def wants(body: dict[str, Any]) -> httpx.Response | None:
        missing = any(m.get("tool_calls") and not m.get("reasoning_content") for m in body["messages"])
        return refuse("thinking is enabled but reasoning_content is missing in assistant tool call message at index 1") if missing else None

    other = StandIn(wants)
    assert text_of(await ask(other.connect(BY_ID["together"]), tools=[TOOL], messages=AFTER)) == "hello"
    # And this one does not want it
    picky = StandIn(lambda b: refuse("property 'reasoning_content' is unsupported") if "reasoning_content" in str(b) else None)
    assert text_of(await ask(picky.connect(BY_ID["moonshot"]), tools=[TOOL], messages=AFTER)) == "hello"
    assert "reasoning_content" not in str(picky.bodies[-1])


async def test_google_gets_its_signature_back() -> None:
    signed = {**CALL, "extra_content": {"google": {"thought_signature": "abc"}}}
    stand = StandIn(answer=lambda body: sse({"choices": [{"delta": {"tool_calls": [signed]}}]}))
    link = stand.connect(BY_ID["google"])
    await ask(link, tools=[TOOL])
    await ask(link, tools=[TOOL], messages=AFTER)
    assert stand.bodies[1]["messages"][1]["tool_calls"][0]["extra_content"] == {"google": {"thought_signature": "abc"}}


async def test_claude_speaks_its_own_language() -> None:
    caps = {"effort": {"supported": True, "low": {"supported": True}, "high": {"supported": True}, "max": {"supported": False}},
            "image_input": {"supported": True}}  # fmt: skip
    models = [{"type": "model", "id": "claude-x", "display_name": "Claude X", "max_input_tokens": 200_000, "max_tokens": 64_000, "capabilities": caps}]
    events = [
        {"type": "message_start", "message": {"usage": {"input_tokens": 3, "cache_read_input_tokens": 7}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Hm"}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig"}},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "call_7", "name": "read"}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": "{}"}},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 4}},
    ]
    stand = StandIn(models=models, answer=lambda body: sse(*events))
    link = stand.connect(BY_ID["anthropic"])
    [model] = await link.list_models()
    assert (model.context_length, model.max_answer_tokens, model.reasoning_levels) == (200_000, 64_000, ["low", "high"])
    assert model.supports_vision and model.display_name == "Claude X"
    chunks = await ask(link, "claude-x", tools=[TOOL], extra_body={"reasoning_effort": "low"})
    assert "".join(c.thinking_delta for c in chunks) == "Hm" and chunks[0].prompt_tokens == 10
    body = stand.bodies[0]
    assert "temperature" not in body and body["output_config"] == {"effort": "low"} and body["tools"][0]["name"] == "read"
    assert stand.headers[0]["x-api-key"] == KEY and "authorization" not in stand.headers[0]
    await ask(link, "claude-x", tools=[TOOL], messages=AFTER)
    thinking, call = stand.bodies[1]["messages"][1]["content"]
    assert thinking == {"type": "thinking", "thinking": "Hm", "signature": "sig"} and call["type"] == "tool_use"
    # Something before it was changed, so the service does not take the thinking back
    stand.rules = lambda b: refuse("thinking blocks cannot be modified") if '"signature"' in json.dumps(b) else None
    await ask(link, "claude-x", tools=[TOOL], messages=AFTER)
    assert [b["type"] for b in stand.bodies[-1]["messages"][1]["content"]] == ["tool_use"]


async def test_a_busy_service_is_asked_again_and_an_empty_account_is_not(nothing_known: list[float]) -> None:
    answers = [httpx.Response(429, headers={"retry-after": "7"}, json={"error": {"message": "slow down"}}), refuse("overloaded", 503), None]
    stand = StandIn(lambda body: answers.pop(0))
    assert text_of(await ask(stand.connect(BY_ID["openrouter"]))) == "hello"
    assert nothing_known == [7, 10]
    for refusal, words in [
        (refuse("You exceeded your current quota", 429), "no credits left at Sarvam"),
        (refuse("Insufficient Balance", 402), "no credits left at Sarvam"),
        (refuse(f"Incorrect API key provided: {KEY}", 401), r"does not accept your key.*provided: \(key\)"),
        (refuse("model does not support tools"), "cannot use tools"),
        (refuse("this is a text-only model, image input is not supported"), "cannot see pictures"),
        (refuse("maximum context length is 32000 tokens"), "too long for the model"),
        (refuse("something odd"), "did not accept the question. It says: something odd"),
    ]:
        with pytest.raises(ProviderError, match=words) as problem:
            await ask(StandIn(lambda body, r=refusal: r).connect(BY_ID["sarvam"]))
        assert KEY not in str(problem.value)
    assert len(nothing_known) == 2


@pytest.mark.parametrize("service", ["openrouter", "anthropic"])
async def test_busy_in_the_middle_of_the_line_is_asked_again(nothing_known: list[float], service: str) -> None:
    """The line opens with "200 OK", and only then the service says that it is overloaded. Claude ended the whole work like this."""

    def says_in_the_stream(kind: str) -> httpx.Response:
        error = json.dumps({"type": "error", "error": {"type": kind, "message": f"{kind} {KEY}"}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=f"event: error\ndata: {error}\n\n")

    text = 'event: content_block_delta\ndata: {"index": 0, "delta": {"type": "text_delta", "text": "hello"}}\n\n'
    fine = httpx.Response(200, headers={"content-type": "text/event-stream"}, text=text) if service == "anthropic" else None
    answers = [says_in_the_stream("overloaded_error"), fine]
    assert text_of(await ask(StandIn(lambda body: answers.pop(0)).connect(BY_ID[service]))) == "hello"
    assert nothing_known == [3]
    if service == "anthropic":
        with pytest.raises(ProviderError, match=r"does not accept your key.*\(key\)") as problem:
            await ask(StandIn(lambda body: says_in_the_stream("authentication_error")).connect(BY_ID[service]))
        assert KEY not in str(problem.value) and not problem.value.passing


def test_the_lists_of_the_services_are_read() -> None:
    def model(service: str, **item: Any) -> Any:
        return describe(BY_ID[service], item)

    glm = model("sarvam", id="glm5.3-flash", display_name="GLM 5.3 Flash", type="chat", context_length=1_048_576, supports_image_input=True,
                supports_tools=True, reasoning={"can_disable": False, "efforts": ["low", "high", "max"], "default_effort": "high"},
                pricing={"currency": "INR", "input": 13.5, "output": 45.0})  # fmt: skip
    assert (glm.model_id, glm.service, glm.context_length) == ("cloud/sarvam/glm5.3-flash", "Sarvam", 1_048_576)
    assert (glm.reasoning_levels, glm.default_reasoning_level) == (["low", "high", "max"], "high")
    assert (glm.price.currency, glm.price.read, glm.price.write) == ("INR", 13.5, 45.0) and glm.supports_vision and glm.supports_tools
    routed = model("openrouter", id="deepseek/x:free", name="DeepSeek: X", context_length=8192, architecture={"input_modalities": ["text"]},
                   supported_parameters=["tools"], pricing={"prompt": "0.0000003", "completion": "0.0000012"}, top_provider={"max_completion_tokens": 900})  # fmt: skip
    assert (routed.display_name, routed.max_answer_tokens, routed.supports_vision) == ("X", 900, False)
    assert (round(routed.price.read, 3), round(routed.price.write, 3)) == (0.3, 1.2)
    assert model("google", id="models/gemini-3.7-flash").model_id == "cloud/google/gemini-3.7-flash"
    assert model("groq", id="openai/gpt-oss-120b", context_window=131_072, active=True).context_length == 131_072
    for service, item in [
        ("openai", {"id": "text-embedding-3-large"}), ("openai", {"id": "gpt-image-2"}), ("openai", {"id": "gpt-4o-mini-tts"}),
        ("together", {"id": "a/b", "type": "embedding"}), ("mistral", {"id": "ocr", "capabilities": {"completion_chat": False}}),
        ("sarvam", {"id": "kimi", "access": "provisioned"}), ("groq", {"id": "old", "active": False}), ("groq", {"id": ""}), ("groq", "text"),
    ]:  # fmt: skip
        assert describe(BY_ID[service], item) is None, item
    assert model("ollama" if "ollama" in BY_ID else "groq", id="olive-7b") is not None  # "live" is a part of the name
    service, name = split_id("cloud/openrouter/deepseek/x:free")
    assert (service.name, name) == ("OpenRouter", "deepseek/x:free") and split_id("deepseek/x") is None
    assert len({s.id for s in SERVICES}) == len(SERVICES) and all(s.url.startswith("https://") for s in SERVICES)


@pytest.mark.parametrize(("typed", "url", "name"), [
    ("https://api.sarvam.ai/v2", "https://api.sarvam.ai/v2", "Sarvam"),
    ("https://llm.example.com", "https://llm.example.com/v1", "llm.example.com"),
    ("llm.example.com/api/v3/chat/completions", "https://llm.example.com/api/v3", "llm.example.com"),
    ("https://generativelanguage.googleapis.com/v1beta/openai/", "https://generativelanguage.googleapis.com/v1beta/openai", "Google Gemini"),
])  # fmt: skip
def test_an_address_of_ones_own(typed: str, url: str, name: str) -> None:
    service = service_at(typed)
    assert (service.url, service.name, service.id) == (url, name, "own") and not is_nearby(typed)


def test_what_is_nearby_and_what_people_paste() -> None:
    assert all(is_nearby(a) for a in ("http://127.0.0.1:8080", "localhost:1234", "http://192.168.1.7:8000", "http://gpu-box:8000", "nas.local"))
    for pasted in (KEY, f"  {KEY}\n", f'export GROQ_API_KEY="{KEY}"', f"Authorization: Bearer {KEY}", f"OPENAI_API_KEY={KEY}", f"`{KEY}`"):
        assert clean_key(pasted) == KEY


async def test_an_own_server_that_wants_its_key_in_another_header(monkeypatch: pytest.MonkeyPatch) -> None:
    def server(request: httpx.Request) -> httpx.Response:
        if request.headers.get("api-key") != KEY:
            return httpx.Response(401, json={"error": "no"})
        return httpx.Response(200, json={"data": [{"id": "my-gpt"}]}) if request.method == "GET" else says("from my server")

    config = HarnessConfig(custom_url="https://me.example.com/openai/v1", custom_api_key=KEY, cloud_keys={"groq": "gsk_other-key-1"})
    groq = StandIn(models=[{"id": "fast"}])
    router = lambda r: groq(r) if r.url.host == "api.groq.com" else server(r)
    adapter = OpenAICompatAdapter(config, httpx.AsyncClient(transport=httpx.MockTransport(router)))
    assert [m.model_id for m in await adapter.list_models()] == ["my-gpt", "cloud/groq/fast"]
    for model, words in (("my-gpt", "from my server"), ("cloud/groq/fast", "hello")):
        request = ProviderRequest(model_id=model, messages=[{"role": "user", "content": "hi"}])
        assert text_of([c async for c in adapter.stream_chat(request)]) == words
    assert all(h["authorization"] == "Bearer gsk_other-key-1" for h in groq.headers)  # each key only goes to its own service
    with pytest.raises(ProviderError, match="xAI is not connected"):
        _ = [c async for c in adapter.stream_chat(ProviderRequest(model_id="cloud/xai/grok", messages=[]))]


async def test_a_service_that_is_down_does_not_hide_the_others() -> None:
    def world(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.groq.com":
            return httpx.Response(200, json={"data": [{"id": "fast"}]})
        raise httpx.ConnectError("no route")

    config = HarnessConfig(cloud_keys={"mistral": KEY, "groq": KEY})
    adapter = OpenAICompatAdapter(config, httpx.AsyncClient(transport=httpx.MockTransport(world)))
    [model] = await adapter.list_models()
    assert (model.model_id, model.provider) == ("cloud/groq/fast", ProviderType.OPENAI_COMPAT)
    config.cloud_keys = {"mistral": KEY}
    with pytest.raises(ProviderError, match="Mistral cannot be reached"):
        await adapter.list_models()


async def test_a_lost_connection_is_said_and_asked_again(nothing_known: list[float]) -> None:
    asked = 0

    def world(request: httpx.Request) -> httpx.Response:
        nonlocal asked
        if request.method == "GET":  # the prices
            return httpx.Response(200, json={"data": [{"id": "fast"}]})
        asked += 1
        if asked < 3:
            raise httpx.ReadError("[Errno 110] Connection timed out")
        return httpx.Response(200, text='data: {"choices": [{"index": 0, "delta": {"content": "Hi"}, "finish_reason": "stop"}]}\n\ndata: [DONE]\n\n')

    adapter = OpenAICompatAdapter(HarnessConfig(cloud_keys={"groq": KEY}), httpx.AsyncClient(transport=httpx.MockTransport(world)))
    used = []
    adapter.on_use = lambda use: used.append(use) or asyncio.sleep(0)
    got = [c async for c in adapter.stream_chat(ProviderRequest(model_id="cloud/groq/fast", messages=[{"role": "user", "content": "x"}]))]
    assert [c.waiting for c in got if c.waiting] == ["No connection to Groq. Asking again in 2 s", "No connection to Groq. Asking again in 5 s"]
    assert "".join(c.content_delta for c in got) == "Hi" and asked == 3 and len(used) == 1


async def test_the_system_watches_the_line_to_a_server() -> None:
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nok")

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    async with build_client() as client, client.stream("GET", f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/") as said:
        line = said.extensions["network_stream"].get_extra_info("socket")
        assert line.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
        if hasattr(socket, "TCP_USER_TIMEOUT"):
            assert line.getsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT) == 30_000
        await said.aread()
    server.close()


def test_a_proxy_of_the_user_still_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    assert any("https" in str(pattern.pattern) for pattern in build_client()._mounts)


async def test_a_web_server_of_the_user_is_left_in_peace() -> None:
    """On port 8080 often runs `python3 -m http.server 8080`, whose terminal then filled up with 404 lines."""
    asked: list[str] = []

    def world(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        return httpx.Response(200, json={"data": [{"id": "fast"}]}) if request.url.host == "api.groq.com" else httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(world))
    connected = OpenAICompatAdapter(HarnessConfig(cloud_keys={"groq": KEY}), client)
    assert [m.model_id for m in await connected.list_models()] == ["cloud/groq/fast"]
    assert asked == ["api.groq.com"]  # nobody typed the other address
    asked.clear()
    for config in (HarnessConfig(), HarnessConfig(custom_url="http://127.0.0.1:9000")):
        own = OpenAICompatAdapter(config, client)
        for _ in range(3):
            with pytest.raises(ProviderError, match="is not a model server"):
                await own.list_models()
    assert asked == ["127.0.0.1"] * 2  # each one is asked once, and then left alone for a while


@pytest.mark.parametrize(("typed", "asked"), [
    ("http://127.0.0.1:8080", "http://127.0.0.1:8080/v1"),
    ("http://127.0.0.1:8080/v1/", "http://127.0.0.1:8080/v1"),
    ("https://api.sarvam.ai/v2", "https://api.sarvam.ai/v2"),
    ("https://api.z.ai/api/paas/v4", "https://api.z.ai/api/paas/v4"),
    ("https://generativelanguage.googleapis.com/v1beta/openai", "https://generativelanguage.googleapis.com/v1beta/openai"),
])  # fmt: skip
async def test_the_version_in_an_address_stays(typed: str, asked: str) -> None:
    """`harnassllm run --base-url https://api.sarvam.ai/v2` asked /v2/v1/chat/completions, and got a 404."""
    seen: list[str] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"data": [{"id": "m"}]}) if request.method == "GET" else says()

    config = HarnessConfig(custom_url=typed, plain_server=True)
    link = OpenAICompatAdapter(config, httpx.AsyncClient(transport=httpx.MockTransport(server)))
    await link.list_models()
    assert text_of([c async for c in link.stream_chat(ProviderRequest(model_id="m", messages=[{"role": "user", "content": "hi"}]))]) == "hello"
    assert seen == [f"{asked}/models", f"{asked}/chat/completions"]


def test_the_own_server_nearby_is_still_asked_as_before(tmp_path: Path) -> None:
    assert openai_compat.OpenAICompatAdapter(HarnessConfig(custom_url="http://127.0.0.1:9"))._own_away is None
    assert openai_compat.OpenAICompatAdapter(HarnessConfig(custom_url="https://x.example", plain_server=True))._own_away is None


def test_a_key_is_tried_before_it_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def world(request: httpx.Request) -> httpx.Response:
        asked.append(f"{request.method} {request.url.host}")
        good = request.headers.get("authorization") == f"Bearer {KEY}"
        if request.method == "GET" and (good or request.url.host == "api.sarvam.ai"):  # Sarvam shows its list to everybody
            return httpx.Response(200, json={"data": [{"id": "glm5.3-flash"}, {"id": "embed-1"}]})
        return refuse("Messages cannot be empty") if good else refuse("Invalid or missing authentication credentials", 403)

    monkeypatch.setattr(routes_cloud, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(world)))
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "config")
    with TestClient(create_app(config)) as app:
        assert not any(s["connected"] for s in app.get("/cloud").json()) and asked == []  # nobody is asked without a key
        for service in ("sarvam", "groq"):
            wrong = app.put(f"/cloud/{service}", json={"key": "wrong-key-1234"})
            assert wrong.status_code == 422 and "does not accept your key" in wrong.json()["detail"]
        assert app.put("/cloud/sarvam", json={"key": "two words here"}).status_code == 422
        assert app.put("/cloud/unknown", json={"key": KEY}).status_code == 404
        assert config.cloud_keys == {}
        asked.clear()
        done = app.put("/cloud/sarvam", json={"key": f"export SARVAM_API_KEY={KEY}"}).json()
        assert (done["connected"], done["key_preview"], done["models"], done["problem"]) == (True, "secr...4567", 1, "")
        assert set(asked) == {"GET api.sarvam.ai", "POST api.sarvam.ai"}  # the key went to nobody else
        everything = app.get("/cloud").text + app.get("/settings").text
        assert KEY not in everything and "sk-ant-" in everything
        file = config.global_config_dir / "settings.json"
        assert json.loads(file.read_text())["cloud_keys"] == {"sarvam": KEY} and file.stat().st_mode & 0o077 == 0
        assert KEY not in _without_private(f"error with {KEY}", config)
        app.patch("/settings", json={"max_output_tokens": 4096})
        assert config.cloud_keys == {"sarvam": KEY}  # other settings leave it alone
        assert app.delete("/cloud/sarvam").json()["connected"] is False and config.cloud_keys == {}


async def test_the_same_service_by_address_and_by_key_is_there_once() -> None:
    """The person had typed Sarvam's address with an old key, and later connected Sarvam with the right one."""

    def sarvam(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "deepseek"}]})
        if request.headers.get("authorization") != f"Bearer {KEY}":
            return refuse("Invalid or missing authentication credentials", 403)
        return says("right key") if json.loads(request.content)["messages"] else refuse("no messages")

    client = httpx.AsyncClient(transport=httpx.MockTransport(sarvam))
    config = HarnessConfig(custom_url="https://api.sarvam.ai/v2", custom_api_key="old-wrong-key")
    with pytest.raises(ProviderError, match="does not accept your key"):  # also a list that everybody may read
        await OpenAICompatAdapter(config, client).list_models()
    config.cloud_keys = {"sarvam": KEY}
    adapter = OpenAICompatAdapter(config, client)
    assert [m.model_id for m in await adapter.list_models()] == ["cloud/sarvam/deepseek"]
    for model in ("cloud/sarvam/deepseek", "deepseek"):  # the second one is a chat from before
        request = ProviderRequest(model_id=model, messages=[{"role": "user", "content": "hi"}])
        assert text_of([c async for c in adapter.stream_chat(request)]) == "right key"


SARVAM = "Estimated prompt tokens (5852) + max_tokens ({n}) exceed the context window of 128000 for sarvam-105b."
VLLM = "This model's maximum context length is 131072 tokens. However, you requested {sum} tokens (54300 in the messages, {n} in the completion)."
VLLM_NEW = "'max_tokens' or 'max_completion_tokens' is too large: {n}. This model's maximum context length is 131072 tokens and your request has 54300 input tokens ({n} > 131072 - 54300)."


@pytest.mark.parametrize(("said", "question", "whole"), [(SARVAM, 5_852, 128_000), (VLLM, 54_300, 131_072), (VLLM_NEW, 54_300, 131_072), ("Invalid request", 0, 0), ("", 0, 0)])
async def test_question_and_answer_have_to_fit_together(said: str, question: int, whole: int) -> None:
    """The user had set the longest answer to 66,048 tokens. At 54,300 tokens, Sarvam only said "Invalid request"."""

    def rules(body: dict[str, Any]) -> httpx.Response | None:
        n = body["max_tokens"]
        return refuse(said.replace("{n}", str(n)).replace("{sum}", str(n + question))) if n > (whole - question or 8_192) else None

    stand = StandIn(rules)
    link = stand.connect(BY_ID["sarvam"])
    assert text_of(await ask(link, max_tokens=126_000)) == "hello"
    assert [b["max_tokens"] for b in stand.bodies] == [126_000, whole - question - 256 if whole else 8_192]
    await ask(link, max_tokens=50_000)
    assert stand.bodies[2]["max_tokens"] == 50_000  # a short question may get a long answer again


async def test_a_long_question_leaves_less_room_for_the_answer() -> None:
    model = {"id": "m", "context_length": 128_000, "reasoning": {"can_disable": True, "efforts": ["low", "high"]}}
    stand = StandIn(models=[model])
    link = stand.connect(BY_ID["sarvam"])
    await link.list_models()
    for room in (128_000 - 1_000, 128_000 - 54_300, 600, None):
        await ask(link, max_tokens=66_048, room=room, extra_body={"reasoning_effort": "high"})
    sent = [b["max_tokens"] for b in stand.bodies]
    assert sent[0] == sent[3] == 66_048 + cloud.ROOM_TO_THINK  # with room to think
    assert 54_300 + sent[1] < 128_000 - 4_000 and sent[2] == 1_024


async def test_a_model_that_always_thinks_does_it_as_little_as_possible() -> None:
    model = {"id": "m", "reasoning": {"can_disable": False, "efforts": ["low", "high", "max"]}}
    stand = StandIn(models=[model])
    link = stand.connect(BY_ID["sarvam"])
    await link.list_models()
    await ask(link, extra_body={"chat_template_kwargs": {"enable_thinking": False}, "thinking_budget_tokens": 64})
    assert "thinking_budget_tokens" not in stand.bodies[0]  # only llama.cpp knows that, a service may refuse it
    assert stand.bodies[0]["reasoning_effort"] == "low"
