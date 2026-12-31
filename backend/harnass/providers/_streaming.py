"""Shared OpenAI and Anthropic SSE streaming helpers for local providers."""

from __future__ import annotations

import asyncio
import json
import urllib.request
import socket
from collections.abc import AsyncIterator
from typing import Any

import httpx

from harnass.letters import Joiner, whole_in
from harnass.models import IMAGE_TOKENS
from harnass.providers.at_work import at_work
from harnass.providers.base import (
    EngineTiming,
    PromptProgress,
    ProviderError,
    ProviderRequest,
    ProviderStreamChunk,
)


# Too much to do, or a hiccup on the way
_PASSING_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504, 529})


def diagnose_provider_error(raw_msg: str) -> str:
    """Attach clear remediation hints for common local Vulkan/iGPU/timeout/OOM/auth failures."""
    msg = (raw_msg or "Unknown provider stream error").strip()
    low = msg.lower()
    if any(
        k in low
        for k in (
            "erroroutofdevicememory",
            "out_of_device_memory",
            "allocatememory",
            "out of memory",
            "failed to allocate",
            "lost connection to the model server",
            "lost connection to llama-server",
            "may have crashed",
        )
    ):
        return (
            f"{msg} — The model program stopped, maybe because the memory ran out. Load the model again with a "
            "shorter context length, one answer at a time, fewer GPU layers or less thinking."
        )
    if any(k in low for k in ("errordevicelost", "waitforfences", "vk::", "queue::submit")):
        return (
            f"{msg} — The graphics chip stopped working (ErrorDeviceLost). Load the model again with a shorter "
            "context length, fewer GPU layers or less thinking."
        )
    if "not authenticated" in low or "http 401" in low or "http 403" in low or "unauthorized" in low:
        return (
            f"{msg} — Authentication failed. Verify your API key (for Unsloth Studio, copy `sk-unsloth-...` from Settings -> API into harnassLLM Settings -> Unsloth Key) and save."
        )
    if "readtimeout" in low or "read timed out" in low:
        return (
            f"{msg} — Engine took too long before streaming tokens (heavy CPU or large-prompt prefill). "
            "Lower Effort (off/low), split large prompts, or use partial GPU offload for faster first tokens."
        )
    if "connecterror" in low or "connecttimeout" in low:
        return (
            f"{msg} — Could not reach local inference server. "
            "Verify LM Studio / Unsloth Studio is running and listening."
        )
    return msg


def normalize_openai_base_url(raw_url: str) -> str:
    """Normalize provider base URL so pasting `.../v1` never requests `/v1/v1/...`."""
    cleaned = (raw_url or "").strip().rstrip("/")
    if cleaned.lower().endswith("/v1"):
        cleaned = cleaned[:-3].rstrip("/")
    return cleaned


#: After so many seconds without a sign from the other computer
LINE_IS_DEAD_S = 30


def build_stream_timeout(read_timeout_s: float | None = None) -> httpx.Timeout:
    """Fail fast on dead connects/writes while allowing slow CPU/iGPU prefill reads."""
    return httpx.Timeout(connect=15.0, write=30.0, pool=15.0, read=read_timeout_s)


def _watch_the_line() -> list[tuple[int, int, int]]:
    """Let the system notice when nobody is there any more, such as after the Wi-Fi was gone.

    A model may think for minutes, so the app cannot take silence for a loss. But the other computer
    confirms every packet at once, also while its model thinks. If it does not, the line is dead.
    """
    wanted = [
        (socket.SOL_SOCKET, "SO_KEEPALIVE", 1),
        (socket.IPPROTO_TCP, "TCP_KEEPIDLE", 15),  # ask after 15 quiet seconds whether it is still there
        (socket.IPPROTO_TCP, "TCP_KEEPALIVE", 15),  # the same on a Mac
        (socket.IPPROTO_TCP, "TCP_KEEPINTVL", 5),
        (socket.IPPROTO_TCP, "TCP_KEEPCNT", 3),
        (socket.IPPROTO_TCP, "TCP_USER_TIMEOUT", LINE_IS_DEAD_S * 1_000),  # Linux: also for what was sent
    ]
    return [(level, getattr(socket, name), value) for level, name, value in wanted if hasattr(socket, name)]


def build_client(read_timeout_s: float | None = None) -> httpx.AsyncClient:
    """A client for answers that can take long, which still notices a dead line."""
    timeout = build_stream_timeout(read_timeout_s)
    if urllib.request.getproxies():  # with a transport of its own, httpx would forget the user's proxy
        return httpx.AsyncClient(timeout=timeout)
    return httpx.AsyncClient(timeout=timeout, transport=httpx.AsyncHTTPTransport(socket_options=_watch_the_line()))


def _format_stream_http_error(exc: httpx.HTTPError) -> str:
    """Format `httpx.HTTPError` cleanly even when `str(exc)` is empty (e.g. ReadTimeout)."""
    detail = str(exc).strip()
    base = (
        f"Engine stream interrupted ({type(exc).__name__}): {detail}"
        if detail
        else f"Engine stream interrupted ({type(exc).__name__})"
    )
    return diagnose_provider_error(base)


async def _raise_for_stream_status(resp: httpx.Response, url: str) -> None:
    """Raise a diagnosed ProviderError on HTTP error responses."""
    if resp.status_code >= 400:
        body = (await resp.aread()).decode("utf-8", errors="replace")
        raise ProviderError(
            diagnose_provider_error(f"HTTP {resp.status_code} from {url}: {body[:400]}"),
            passing=resp.status_code in _PASSING_STATUS,
        )


def _extract_sse_error(event_name: str | None, data: dict[str, Any]) -> str | None:
    """Return error string if an OpenAI/Anthropic/LM Studio SSE frame holds an error."""
    err = data.get("error")
    if isinstance(err, dict):
        code = err.get("code")
        msg = err.get("message") or err.get("detail") or json.dumps(err)
        return f"Engine error ({code}): {msg}" if code is not None else str(msg)
    if err:
        return str(err)
    if event_name == "error" and data.get("message"):
        return str(data["message"])
    return None


def build_openai_payload(request: ProviderRequest) -> dict[str, Any]:
    """Translate ProviderRequest into an OpenAI `/v1/chat/completions` JSON body."""
    payload: dict[str, Any] = {
        "model": request.model_id,
        "messages": request.messages,
        "max_tokens": request.max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if request.temperature is not None:
        payload["temperature"] = request.temperature
    if request.top_p is not None:
        payload["top_p"] = request.top_p
    if request.tools:
        payload["tools"] = request.tools
        payload["tool_choice"] = "auto"
    if request.cache_prompt:
        payload["cache_prompt"] = True
    if request.extra_body:
        payload.update(request.extra_body)
        # What a short thought takes must not be missing in the answer
        payload["max_tokens"] += payload.get("thinking_budget_tokens", 0)
    return whole_in(payload)


def _anthropic_parts(content: Any) -> list[dict[str, Any]]:
    """Translate OpenAI text and image parts into Anthropic content blocks."""
    if not isinstance(content, list):
        return [{"type": "text", "text": str(content or "")}]
    blocks: list[dict[str, Any]] = []
    for part in content:
        if part.get("type") != "image_url":
            blocks.append({"type": "text", "text": part.get("text", "")})
            continue
        header, _, data = part["image_url"]["url"].partition(",")
        mime = header.removeprefix("data:").removesuffix(";base64")
        source = {"type": "base64", "media_type": mime, "data": data}
        blocks.append({"type": "image", "source": source})
    return blocks


def _parse_prompt_progress(data: dict[str, Any]) -> PromptProgress | None:
    """Read llama.cpp's `prompt_progress`, sent while it reads a long prompt."""
    raw = data.get("prompt_progress")
    if not isinstance(raw, dict) or not raw.get("total"):
        return None
    total, done, cached = raw["total"], raw.get("processed", 0), raw.get("cache", 0)
    fresh = done - cached
    seconds = raw.get("time_ms", 0) / 1000 * (total - done) / fresh if fresh > 0 else None
    return PromptProgress(fraction=min(1.0, done / total), seconds_left=seconds)


def _parse_timing(data: dict[str, Any]) -> EngineTiming | None:
    """Read llama.cpp's `timings`, sent with the last piece of an answer."""
    raw = data.get("timings")
    if not isinstance(raw, dict):
        return None
    numbers = [raw.get(key) for key in ("prompt_n", "prompt_ms", "predicted_n", "predicted_ms")]
    if not all(isinstance(n, (int, float)) for n in numbers):
        return None
    read_tokens, read_ms, written_tokens, write_ms = numbers
    guessed = raw.get("draft_n_accepted")
    return EngineTiming(
        int(read_tokens), read_ms, int(written_tokens), write_ms, guessed if isinstance(guessed, int) else 0
    )


NO_ANSWER = "(no answer)"  # for a step in which a model only thought. Some services refuse a message without text


def build_anthropic_payload(request: ProviderRequest) -> dict[str, Any]:
    """Translate ProviderRequest into an Anthropic `/v1/messages` JSON body."""
    system_parts: list[str] = []
    anthropic_messages: list[dict[str, Any]] = []

    for msg in request.messages:
        role = msg.get("role")
        if role == "system":
            if msg.get("content"):
                system_parts.append(str(msg["content"]))
            continue

        if role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": msg.get("tool_call_id") or "call_0",
                "content": str(msg.get("content", "")),
            }
            if anthropic_messages and anthropic_messages[-1].get("role") == "user":
                prev_content = anthropic_messages[-1]["content"]
                if isinstance(prev_content, list):
                    prev_content.append(block)
                else:
                    anthropic_messages[-1]["content"] = [
                        {"type": "text", "text": str(prev_content)},
                        block,
                    ]
            else:
                anthropic_messages.append({"role": "user", "content": [block]})
            continue

        if role == "assistant" and (msg.get("tool_calls") or msg.get("reasoning_content")):
            blocks: list[dict[str, Any]] = []
            if msg.get("reasoning_content"):
                blocks.append({"type": "thinking", "thinking": str(msg["reasoning_content"])})
            if msg.get("content"):
                blocks.append({"type": "text", "text": str(msg["content"])})
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function", {})
                raw_args = fn.get("arguments", "{}")
                try:
                    parsed_args = (
                        json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    )
                except json.JSONDecodeError:
                    parsed_args = {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": tc.get("id") or "call_0",
                        "name": fn.get("name", ""),
                        "input": parsed_args if isinstance(parsed_args, dict) else {},
                    }
                )
            anthropic_messages.append({"role": "assistant", "content": blocks})
            continue

        if isinstance(msg.get("content"), list):
            parts = _anthropic_parts(msg["content"])
            last = anthropic_messages[-1] if anthropic_messages else None
            if role == "user" and last and last["role"] == "user" and isinstance(last["content"], list):
                last["content"].extend(parts)  # a tool's picture goes with its result
            else:
                anthropic_messages.append({"role": role, "content": parts})
            continue

        text_content = str(msg.get("content", "")) or (NO_ANSWER if role == "assistant" else "")
        if (
            role == "user"
            and anthropic_messages
            and anthropic_messages[-1].get("role") == "user"
        ):
            prev_content = anthropic_messages[-1]["content"]
            if isinstance(prev_content, list):
                prev_content.append({"type": "text", "text": text_content})
            else:
                anthropic_messages[-1]["content"] = (
                    f"{prev_content}\n\n{text_content}" if prev_content else text_content
                )
            continue

        anthropic_messages.append({"role": role, "content": text_content})

    payload: dict[str, Any] = {
        "model": request.model_id,
        "messages": anthropic_messages,
        "max_tokens": request.max_tokens,
        "stream": True,
    }
    if request.temperature is not None:
        payload["temperature"] = request.temperature
    if system_parts:
        payload["system"] = "\n\n".join(system_parts)
    if request.tools:
        payload["tools"] = [
            {
                "name": t["function"]["name"],
                "description": t["function"].get("description", ""),
                "input_schema": t["function"].get("parameters", {"type": "object"}),
            }
            for t in request.tools
        ]
    return whole_in(payload)


async def _iter_sse_json(
    response: httpx.Response, cancel_event: asyncio.Event | None
) -> AsyncIterator[tuple[str | None, dict[str, Any]]]:
    """Yield `(event_name, parsed_json)` pairs from an SSE stream."""
    event_name: str | None = None
    letters = Joiner()
    async for raw_line in response.aiter_lines():
        if cancel_event is not None and cancel_event.is_set():
            await response.aclose()
            return
        line = raw_line.strip()
        if not line:
            event_name = None
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip()
            continue
        if not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if data_str == "[DONE]":
            return
        try:
            parsed = letters.read(data_str)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            yield event_name, parsed


async def count_prompt_tokens(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], request: ProviderRequest
) -> int | None:
    """Let a llama.cpp server count a prompt with the model's own template and tokenizer.

    It only splits the text, which takes milliseconds. None means the server does not offer this.
    """
    pictures = 0
    messages = []
    for message in request.messages:
        if isinstance(parts := message.get("content"), list):
            texts = [part for part in parts if part.get("type") == "text"]
            pictures += len(parts) - len(texts)
            message = {**message, "content": texts}
        messages.append(message)
    body = {"messages": messages, **request.extra_body}
    if request.tools:
        body["tools"] = request.tools
    try:
        filled = await client.post(f"{url}/apply-template", json=body, headers=headers, timeout=5)
        text = {"content": filled.json()["prompt"], "add_special": True, "parse_special": True}
        split = await client.post(f"{url}/tokenize", json=text, headers=headers, timeout=5)
        return len(split.json()["tokens"]) + pictures * IMAGE_TOKENS
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None


def _of_parts(content: Any) -> tuple[str, str]:
    """Return what is said and what is thought. The reasoning models of Mistral send both as parts of one list."""
    if not isinstance(content, list):
        return content or "", ""
    parts = [part for part in content if isinstance(part, dict)]
    said = "".join(str(part.get("text") or "") for part in parts if part.get("type") != "thinking")
    thoughts = [part.get("thinking") for part in parts if part.get("type") == "thinking"]
    return said, "".join(_of_parts(thought)[0] for thought in thoughts)


def read_openai_chunk(data: dict[str, Any]) -> ProviderStreamChunk | None:
    """Read one piece of an answer in OpenAI's format. None when it says nothing."""
    usage = data.get("usage") or {}
    details = usage.get("completion_tokens_details") or {}
    thinking_tokens = details.get("reasoning_tokens")
    if thinking_tokens is None:
        thinking_tokens = usage.get("reasoning_tokens")
    counts: dict[str, Any] = {
        "prompt_tokens": usage.get("prompt_tokens"),
        "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "thinking_tokens": thinking_tokens,
    }
    choices = data.get("choices") or []
    if not choices:
        told = any(counts[name] is not None for name in ("prompt_tokens", "completion_tokens", "thinking_tokens"))
        return ProviderStreamChunk(**counts) if told else None
    choice = choices[0]
    delta = choice.get("delta") or {}
    said, thought = _of_parts(delta.get("content"))
    return ProviderStreamChunk(
        content_delta=said,
        thinking_delta=delta.get("reasoning") or delta.get("reasoning_content") or thought,
        tool_call_deltas=delta.get("tool_calls") or [],
        finish_reason=choice.get("finish_reason"),
        **counts,
    )


async def stream_openai_chat(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    request: ProviderRequest,
    cancel_event: asyncio.Event | None = None,
    timeout: httpx.Timeout | None = None,
) -> AsyncIterator[ProviderStreamChunk]:
    """Stream `/v1/chat/completions` responses into ProviderStreamChunks."""
    payload = build_openai_payload(request)
    stream_kwargs: dict[str, Any] = {"headers": headers, "json": payload}
    if timeout is not None:
        stream_kwargs["timeout"] = timeout
    try:
        async with at_work(url), client.stream("POST", url, **stream_kwargs) as resp:
            await _raise_for_stream_status(resp, url)
            async for event_name, data in _iter_sse_json(resp, cancel_event):
                sse_err = _extract_sse_error(event_name, data)
                if sse_err:
                    raise ProviderError(diagnose_provider_error(sse_err))
                if progress := _parse_prompt_progress(data):
                    yield ProviderStreamChunk(prompt_progress=progress)
                if timing := _parse_timing(data):
                    yield ProviderStreamChunk(timing=timing)
                if chunk := read_openai_chunk(data):
                    yield chunk
    except httpx.HTTPError as exc:
        raise ProviderError(_format_stream_http_error(exc), passing=True) from exc


async def read_anthropic_events(
    events: AsyncIterator[tuple[str | None, dict[str, Any]]],
) -> AsyncIterator[ProviderStreamChunk]:
    """Turn the events of an answer in Anthropic's format into chunks."""
    active_tools: dict[int, dict[str, Any]] = {}
    async for event_name, data in events:
        sse_err = _extract_sse_error(event_name, data)
        if sse_err:
            raise ProviderError(diagnose_provider_error(sse_err))
        etype = event_name or data.get("type")
        if etype == "message_start":
            msg = data.get("message") or {}
            usage = msg.get("usage") or {}
            if "input_tokens" in usage:
                cached = int(usage.get("cache_read_input_tokens") or 0)
                total_in = (
                    int(usage["input_tokens"])
                    + cached
                    + int(usage.get("cache_creation_input_tokens") or 0)
                )
                yield ProviderStreamChunk(
                    prompt_tokens=total_in, cached_tokens=cached or None
                )
        elif etype == "content_block_start":
            idx = int(data.get("index", 0))
            block = data.get("content_block") or {}
            if block.get("type") == "tool_use":
                active_tools[idx] = {
                    "index": idx,
                    "id": block.get("id", f"call_{idx}"),
                    "type": "function",
                    "function": {"name": block.get("name", ""), "arguments": ""},
                }
                yield ProviderStreamChunk(tool_call_deltas=[active_tools[idx]])
        elif etype == "content_block_delta":
            idx = int(data.get("index", 0))
            delta = data.get("delta") or {}
            dtype = delta.get("type")
            if dtype == "text_delta":
                yield ProviderStreamChunk(content_delta=delta.get("text", ""))
            elif dtype == "thinking_delta":
                yield ProviderStreamChunk(thinking_delta=delta.get("thinking", ""))
            elif dtype == "input_json_delta":
                partial = delta.get("partial_json", "")
                yield ProviderStreamChunk(
                    tool_call_deltas=[
                        {
                            "index": idx,
                            "function": {"arguments": partial},
                        }
                    ]
                )
        elif etype == "message_delta":
            usage = data.get("usage") or {}
            delta = data.get("delta") or {}
            yield ProviderStreamChunk(
                completion_tokens=usage.get("output_tokens"),
                finish_reason=delta.get("stop_reason"),
            )


async def stream_anthropic_messages(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    request: ProviderRequest,
    cancel_event: asyncio.Event | None = None,
    timeout: httpx.Timeout | None = None,
) -> AsyncIterator[ProviderStreamChunk]:
    """Stream Anthropic `/v1/messages` SSE responses into ProviderStreamChunks."""
    payload = build_anthropic_payload(request)
    merged_headers = {"anthropic-version": "2023-06-01", **headers}
    stream_kwargs: dict[str, Any] = {"headers": merged_headers, "json": payload}
    if timeout is not None:
        stream_kwargs["timeout"] = timeout
    try:
        async with at_work(url), client.stream("POST", url, **stream_kwargs) as resp:
            await _raise_for_stream_status(resp, url)

            async for chunk in read_anthropic_events(_iter_sse_json(resp, cancel_event)):
                yield chunk
    except httpx.HTTPError as exc:
        raise ProviderError(_format_stream_http_error(exc), passing=True) from exc
