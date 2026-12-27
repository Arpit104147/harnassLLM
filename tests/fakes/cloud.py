"""Stand-ins for services on the internet, so that no test ever leaves the computer. A key with "demo" in it is right."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
from typing import Any

import httpx

_THINKS = {"can_disable": True, "efforts": ["low", "high", "max"], "default_effort": "high"}


def _model(name: str, title: str, context: int, read: float, write: float, *, sees: bool, thinks: Any = None) -> dict[str, Any]:
    return {
        "id": name, "type": "chat", "display_name": title, "context_length": context, "supports_image_input": sees,
        "supports_tools": True, "reasoning": thinks, "pricing": {"currency": "INR", "input": read, "cached_input": 0.25, "output": write},
    }  # fmt: skip


LISTS: dict[str, list[dict[str, Any]]] = {
    "api.sarvam.ai": [
        _model("deepseekv4.1-flash-1214", "DeepSeek V4.1 Flash Interactive 1214", 1_048_576, 14, 55, sees=True, thinks=_THINKS),
        _model("glm5.3-flash", "GLM 5.3 Flash", 1_048_576, 13.5, 45, sees=True, thinks={**_THINKS, "can_disable": False}),
        _model("gemma4", "Gemma 4 31B", 262_144, 35, 90, sees=True),
        _model("sarvam-105b", "Sarvam 105B", 128_000, 10, 25, sees=False, thinks=_THINKS),
        {"id": "embeddinggemma-2", "type": "embedding"},
    ],
    "api.groq.com": [
        {"id": "openai/gpt-oss-120b", "context_window": 131_072, "active": True},
        {"id": "moonshotai/kimi-k3.2-flash", "context_window": 262_144, "active": True},
        {"id": "whisper-large-v4", "active": True},
    ],
}


def _event(data: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(data)}\n\n".encode()


_USAGE = {"choices": [], "usage": {"prompt_tokens": 12_000, "completion_tokens": 1_800, "prompt_tokens_details": {"cached_tokens": 9_000}}}


class _NewFile(httpx.AsyncByteStream):
    """A new file that arrives in small pieces, the way a model writes it."""

    async def __aiter__(self) -> AsyncIterator[bytes]:
        text = json.dumps({"path": "todo.py", "old": "", "new": "".join(f"task_{n} = {n}\n" for n in range(1, 61))})
        first = {"index": 0, "id": "call_new_file", "type": "function", "function": {"name": "edit", "arguments": ""}}
        yield _event({"choices": [{"delta": {"tool_calls": [first]}}]})
        for at in range(0, len(text), 16):
            piece = {"index": 0, "function": {"arguments": text[at : at + 16]}}
            yield _event({"choices": [{"delta": {"tool_calls": [piece]}}]})
            await asyncio.sleep(0.05)
        yield _event(_USAGE)
        yield b"data: [DONE]\n\n"


def answer(request: httpx.Request) -> httpx.Response:
    """Answer like the service at this address, which only knows the fields of OpenAI's format."""
    right = "demo" in request.headers.get("authorization", "")
    refused = httpx.Response(401, json={"error": {"message": "Invalid API Key"}})
    if request.method == "GET":
        public = request.url.host == "api.sarvam.ai"
        return httpx.Response(200, json={"data": LISTS.get(request.url.host, [])}) if right or public else refused
    if not right:
        return refused
    body = json.loads(request.content)
    if odd := set(body) - {"model", "messages", "stream", "stream_options", "max_tokens", "tools", "tool_choice", "reasoning_effort"}:
        return httpx.Response(400, json={"error": {"message": f"Unsupported parameter(s): {', '.join(sorted(odd))}"}})
    if not body["messages"]:
        return httpx.Response(400, json={"error": {"message": "messages must not be empty"}})
    kind = {"content-type": "text/event-stream"}
    if body["messages"][-1]["role"] == "user" and "write a new file" in str(body["messages"][-1]["content"]):
        return httpx.Response(200, headers=kind, stream=_NewFile())
    words = {"choices": [{"delta": {"content": f"Hello from {body['model']}."}}]}
    return httpx.Response(200, headers=kind, content=_event(words) + _event(_USAGE) + b"data: [DONE]\n\n")


def client() -> httpx.AsyncClient:
    """A connection that only reaches the stand-ins."""
    return httpx.AsyncClient(transport=httpx.MockTransport(answer))
