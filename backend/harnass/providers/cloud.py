"""Talks to one service on the internet with the user's key, and learns what that service does not accept.

Every service says that it speaks OpenAI's language, and each one leaves out something else. So only the
fields that all know are sent, and when a service refuses one, its own words say which one to change. That is
kept in memory, so it happens once for each model.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
import hashlib
import re
import time
from typing import Any

import httpx

from harnass.models import LoadedModelInfo, ModelPrice
from harnass.providers._streaming import (
    NO_ANSWER,
    _extract_sse_error,
    _iter_sse_json,
    build_anthropic_payload,
    read_anthropic_events,
    read_openai_chunk,
)
from harnass.providers.base import ProviderError, ProviderRequest, ProviderStreamChunk
from harnass.providers.cloud_services import LONG_CHAT, PREFIX, Service, describe

LIST_MINUTES = 15
WAITS = (3, 10, 25, 40)  # seconds, when a service is busy and does not say how long
LOST_WAITS = (2, 5, 10, 20, 30, 60, 60, 60, 60)  # when the internet is gone, which can take some minutes
ROOM_TO_THINK = 12_000  # tokens on top of the longest answer, because thinking counts as answer
SHORT_ANSWER = 8_192  # tried when a service refuses and does not say why
_BUSY = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529})
_OPTIONAL = ("stream_options", "reasoning_effort", "tool_choice", "response_format", "cache_control", "output_config")


@dataclass
class _Learned:
    """What one model of one service taught us."""

    left_out: set[str] = field(default_factory=set)
    new_name_for_length: bool = False  # `max_completion_tokens` in place of `max_tokens`
    longest: int | None = None
    thinking_back: bool | None = None
    no_thinking: bool = False
    header: int = 0  # which way to send the key works
    per_minute: int | None = None  # so many tokens may be sent in a minute


_learned: dict[tuple[str, str], _Learned] = {}
_lists: dict[tuple[str, str], tuple[float, list[LoadedModelInfo]]] = {}
# What a service wants back with a tool call, by the id of the call. Only for the running answers, so not on disk
_kept: OrderedDict[str, dict[str, Any]] = OrderedDict()


def known(model_id: str, *, own_url: str | None = None) -> LoadedModelInfo | None:
    """What the services have said about a model so far. One at an address of the user's own has no prefix in its name."""
    named = model_id.startswith(PREFIX)
    wanted = model_id if named else f"{PREFIX}own/{model_id}"
    for (url, _), (_, models) in reversed(_lists.items()):
        if not named and own_url is not None and url != own_url:
            continue
        for model in models:
            if model.model_id == wanted:
                return model
    return None


def longest_answer(request: ProviderRequest, facts: LoadedModelInfo | None) -> int:
    """How many tokens a service may write for this question, with its thinking. The same as `_body` asks for."""
    levels = facts.reasoning_levels if facts else []
    thinks = bool(levels) and not ("off" in levels and _wish(request.extra_body) == "off")
    length = request.max_tokens + (ROOM_TO_THINK if thinks else 0)
    room = max(1_024, request.room - request.room // 16) if request.room else None
    return min(n for n in (length, room, facts.max_answer_tokens if facts else None) if n)


def _keep(call_id: str, **facts: Any) -> None:
    _kept.setdefault(call_id, {}).update({k: v for k, v in facts.items() if v})
    while len(_kept) > 500:
        _kept.popitem(last=False)


class _Refused(Exception):
    """The service answered with an error."""

    def __init__(self, status: int, text: str, wait: float | None = None) -> None:
        super().__init__(text)
        self.status, self.text, self.wait = status, text, wait

    @property
    def said(self) -> str:
        """The words of the service, without the packaging."""
        found = re.search(r'"(?:message|detail|error)"\s*:\s*"((?:[^"\\]|\\.)*)"', self.text)
        words = found[1].encode().decode("unicode_escape", "ignore") if found and "\\" in found[1] else found[1] if found else self.text
        return " ".join(re.sub(r"<[^>]+>", " ", words).split())[:300]


class CloudConnection:
    """One service with one key."""

    def __init__(self, service: Service, key: str, client: httpx.AsyncClient) -> None:
        self.service, self._key, self._client = service, key, client
        self._list_id = service.url, hashlib.sha256(f"{service.id} {service.url} {key}".encode()).hexdigest()

    def _headers(self, way: int = 0) -> dict[str, str]:
        if self.service.style == "anthropic":
            return {"x-api-key": self._key, "anthropic-version": "2023-06-01"}
        ways = ({"Authorization": f"Bearer {self._key}"}, {"api-key": self._key}, {"x-api-key": self._key})
        return ways[way] if self._key else {}

    def _about(self, model: str) -> _Learned:
        return _learned.setdefault((self.service.url, model), _Learned())

    # ------------------------------------------------------------ models

    async def list_models(self, *, fresh: bool = False) -> list[LoadedModelInfo]:
        """Return the models that can chat, newest first. Asks the service again after a while."""
        at, known = _lists.get(self._list_id, (0.0, []))
        if known and not fresh and time.monotonic() - at < LIST_MINUTES * 60:
            return known
        path = f"{self.service.url}/models" + ("?limit=1000" if self.service.style == "anthropic" else "")
        response = await self._get(path)
        try:
            data = response.json()
            items = data if isinstance(data, list) else data.get("data") or data.get("models") or []
        except (ValueError, AttributeError) as exc:
            raise ProviderError(f"{self.service.name} does not list its models the usual way.") from exc
        items = [i for i in items if isinstance(i, dict)]
        items.sort(key=lambda i: i["created"] if isinstance(i.get("created"), (int, float)) else 0, reverse=True)
        found = list({m.model_id: m for m in (describe(self.service, i) for i in items) if m}.values())
        if self.service.id == "own":
            await self._try_key(found)
        for model in found:
            self._keep_below(model)
        _lists.pop(self._list_id, None)  # consult the most recently refreshed list first
        _lists[self._list_id] = (time.monotonic(), found)
        return found

    def _keep_below(self, model: LoadedModelInfo) -> None:
        """A new account may send only so many tokens in a minute. One question must not need more than half of them."""
        per_minute = self._about(model.model_id.split("/", 2)[2]).per_minute
        if per_minute and model.long_chat:
            model.long_chat = min(LONG_CHAT, per_minute // 2)

    def _learn_limit(self, name: str, headers: httpx.Headers) -> None:
        said = headers.get("anthropic-ratelimit-input-tokens-limit") or headers.get("x-ratelimit-limit-tokens") or ""
        if said.isdigit() and int(said) and (facts := self._facts("", name)):
            self._about(name).per_minute = int(said)
            self._keep_below(facts)

    def _facts(self, model_id: str, name: str) -> LoadedModelInfo | None:
        ids = (model_id, f"{PREFIX}{self.service.id}/{name}")
        return next((m for m in _lists.get(self._list_id, (0.0, []))[1] if m.model_id in ids), None)

    async def price(self, model_id: str, name: str) -> ModelPrice | None:
        """What the service asks for this model, if its list says so."""
        if self._list_id not in _lists:
            try:
                await self.list_models()
            except ProviderError:
                return None
        facts = self._facts(model_id, name)
        return facts.price if facts else None

    async def _get(self, url: str) -> httpx.Response:
        about = self._about("")
        for way in range(about.header, 3 if self.service.id == "own" else about.header + 1):
            try:
                response = await self._client.get(url, headers=self._headers(way), timeout=15)
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                raise ProviderError(f"{self.service.name} cannot be reached. Is there a connection to the internet?") from exc
            if response.status_code < 400:
                about.header = way
                return response
        raise self._in_words(_Refused(response.status_code, response.text))

    async def _try_key(self, models: list[LoadedModelInfo]) -> None:
        """Raise when the key is wrong. A list that everybody may read does not tell."""
        if not (self.service.public_list and models):
            return
        name = models[0].model_id.split("/", 2)[2]
        # Without a message there is nothing to answer. A wrong key is refused before that is noticed
        try:
            response = await self._client.post(
                f"{self.service.url}/chat/completions", headers=self._headers(), json={"model": name, "messages": []}, timeout=15
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self.service.name} cannot be reached. Is there a connection to the internet?") from exc
        if response.status_code in (401, 403):
            raise self._in_words(_Refused(response.status_code, response.text))

    async def check(self) -> list[LoadedModelInfo]:
        """Find out whether the key works, without a question that costs something."""
        models = await self.list_models(fresh=True)
        if self.service.id != "own":  # there it was tried already
            await self._try_key(models)
        return models

    # ------------------------------------------------------------ answers

    async def stream_chat(
        self, request: ProviderRequest, name: str, cancel_event: asyncio.Event | None = None
    ) -> AsyncIterator[ProviderStreamChunk]:
        """Stream an answer. Asks again when a field is not accepted or the service is busy."""
        facts = self._facts(request.model_id, name)
        about, waits, changes = self._about(name), iter(WAITS), 0
        lost = iter(LOST_WAITS)
        longest: int | None = None  # only for this question
        while True:
            body = self._body(request, name, facts, about, longest)
            began = False
            try:
                async for chunk in self._ask(body, name, cancel_event):
                    began = True
                    yield chunk
                return
            except _Refused as problem:
                if began or (cancel_event and cancel_event.is_set()):
                    raise self._in_words(problem) from problem
                if changes < 8:
                    if shorter := self._shorter_answer(problem, body):
                        changes, longest = changes + 1, shorter
                        continue
                    if self._learn(problem, body, about):
                        changes += 1
                        continue
                pause = next(waits, None) if problem.status in _BUSY and not _no_credit(problem) else None
                if pause is None:
                    raise self._in_words(problem) from problem
                pause = min(problem.wait or pause, 60)
                yield ProviderStreamChunk(waiting=f"{self.service.name} is busy. Asking again in {pause:.0f} s")
                await _pause(pause, cancel_event)
            except httpx.HTTPError as exc:
                pause = None if began else next(lost, None)
                if pause is None or (cancel_event and cancel_event.is_set()):
                    raise ProviderError(f"The connection to {self.service.name} broke off ({type(exc).__name__}).", passing=True) from exc
                yield ProviderStreamChunk(waiting=f"No connection to {self.service.name}. Asking again in {pause} s")
                await _pause(pause, cancel_event)

    def _body(
        self, request: ProviderRequest, name: str, facts: LoadedModelInfo | None, about: _Learned, longest: int | None = None
    ) -> dict[str, Any]:
        levels = facts.reasoning_levels if facts else []
        wish = _wish(request.extra_body)
        level = wish if wish in levels else ""
        if wish == "off" and not level and levels:
            level = levels[0]  # it cannot be switched off, so as little as possible
        length = request.max_tokens + (ROOM_TO_THINK if levels and level != "off" and not about.no_thinking else 0)
        # Services refuse a question that does not fit into the model together with the longest answer.
        # The app only knows about how long the question is, so a little stays free
        room = max(1_024, request.room - request.room // 16) if request.room else None
        length = min(n for n in (length, room, facts.max_answer_tokens if facts else None, about.longest, longest) if n)
        if self.service.style == "anthropic":
            plain = replace(request, model_id=name, max_tokens=length, temperature=None)
            body = build_anthropic_payload(plain)
            body["cache_control"] = {"type": "ephemeral"}  # what was read before costs a tenth
            if level:
                body["output_config"] = {"effort": level}
            if "thinking" not in about.left_out:
                _give_blocks_back(body["messages"])
        else:
            body = {"model": name, "messages": self._messages(request.messages, about), "stream": True}
            body |= {"stream_options": {"include_usage": True}, "max_tokens": length}
            if request.tools:
                body |= {"tools": request.tools, "tool_choice": "auto"}
            if shape := request.extra_body.get("response_format"):
                body["response_format"] = shape
            if about.no_thinking:
                body["reasoning_effort"] = "none"
            elif level and level != "on":  # thinking is on unless somebody turns it off
                body["reasoning_effort"] = "none" if level == "off" else level
            if about.new_name_for_length:
                body["max_completion_tokens"] = body.pop("max_tokens")
        return {k: v for k, v in body.items() if k not in about.left_out}

    def _messages(self, messages: list[dict[str, Any]], about: _Learned) -> list[dict[str, Any]]:
        back = self.service.thinking_back if about.thinking_back is None else about.thinking_back
        out = []
        for message in messages:
            clean = {k: message[k] for k in ("role", "content", "tool_call_id") if message.get(k) is not None}
            clean.setdefault("content", "")
            if calls := message.get("tool_calls"):
                known = [_kept.get(call.get("id", ""), {}) for call in calls]
                clean["tool_calls"] = [
                    {"id": call.get("id"), "type": "function", "function": call.get("function")} | k.get("extra", {})
                    for call, k in zip(calls, known, strict=True)
                ]
                if back:
                    clean["reasoning_content"] = next((k["thinking"] for k in known if k.get("thinking")), "")
            elif message["role"] == "assistant" and not clean["content"]:
                clean["content"] = NO_ANSWER
            out.append(clean)
        return out

    async def _ask(self, body: dict[str, Any], name: str, cancel_event: asyncio.Event | None) -> AsyncIterator[ProviderStreamChunk]:
        claude = self.service.style == "anthropic"
        url = f"{self.service.url}/{'messages' if claude else 'chat/completions'}"
        async with self._client.stream("POST", url, headers=self._headers(self._about("").header), json=body) as response:
            self._learn_limit(name, response.headers)
            if response.status_code >= 400:
                text = (await response.aread()).decode("utf-8", errors="replace")
                raise _Refused(response.status_code, text, _seconds(response.headers.get("retry-after")))
            events = _refusals_raised(_iter_sse_json(response, cancel_event))
            if claude:
                async for chunk in read_anthropic_events(_keeping_blocks(events)):
                    yield chunk
                return
            thinking, calls = "", []
            async for _event, data in events:
                if not (chunk := read_openai_chunk(data)):
                    continue
                thinking += chunk.thinking_delta
                for call in chunk.tool_call_deltas:
                    if call.get("id"):
                        calls.append(call["id"])
                        # Google signs its calls and wants the signature back
                        _keep(call["id"], extra={k: v for k, v in call.items() if k not in ("index", "id", "type", "function")})
                yield chunk
            for call_id in calls:
                _keep(call_id, thinking=thinking)

    # ------------------------------------------------------------ learning and explaining

    def _shorter_answer(self, problem: _Refused, body: dict[str, Any]) -> int | None:
        """How long the answer to this question may be, when the question was too long to go with the longest one."""
        length = body.get("max_tokens") or body.get("max_completion_tokens") or 0
        if problem.status not in (400, 413, 422):
            return None
        if re.fullmatch(r"(invalid|bad) request\.?|", problem.said.strip(), re.I):
            return SHORT_ANSWER if length > SHORT_ANSWER else None  # Sarvam says no more than this
        text = problem.text.lower().replace(",", "")
        whole = re.search(r"context (?:length|window|size|limit)\D{0,16}(\d{4,8})", text)
        if not whole:
            return None
        numbers = {int(n) for n in re.findall(r"(?<![\d.])\d{2,8}(?![\d.])", text)} - {int(whole[1]), length}
        question = max((n for n in numbers if n < int(whole[1]) < n + length), default=0)
        room = int(whole[1]) - question - 256
        return room if question and 256 <= room < length else None

    def _learn(self, problem: _Refused, body: dict[str, Any], about: _Learned) -> bool:
        """Change what is sent after a refusal. False when the words of the service do not say how."""
        text = problem.text.lower()
        if problem.status not in (400, 404, 415, 422):
            return False
        if "reasoning_content" in text and self.service.style == "openai":
            before = self.service.thinking_back if about.thinking_back is None else about.thinking_back
            sent = any("reasoning_content" in m for m in body["messages"])
            if before == sent or not before:
                about.thinking_back = not before
                return True
        if "max_tokens" in body and "max_completion_tokens" in text:
            about.new_name_for_length = True
            return True
        length = body.get("max_tokens") or body.get("max_completion_tokens") or 0
        if "max_tokens" in text or "max_completion_tokens" in text or "maximum context" in text:
            smaller = [n for n in map(int, re.findall(r"(?<![\d.])(\d{3,7})(?![\d.])", text.replace(",", ""))) if 256 <= n < length]
            if smaller:
                about.longest = max(smaller)
                return True
        if "thinking" in text and self.service.style == "anthropic" and "thinking" not in about.left_out:
            about.left_out.add("thinking")
            return True
        if "reasoning_effort" in text and "tools" in body and not about.no_thinking and "none" in text:
            about.no_thinking = True  # OpenAI's newer models do not think in this interface when they get tools
            return True
        for name in _OPTIONAL:
            if name in body and re.search(rf"\b{name.split('_')[0]}[_ .]{name.split('_', 1)[1]}\b", text):
                about.left_out.add(name)
                about.no_thinking &= name != "reasoning_effort"
                return True
        return False

    def _in_words(self, problem: _Refused) -> ProviderError:
        name, text = self.service.name, problem.text.lower()
        said = problem.said.replace(self._key, "(key)") if self._key else problem.said  # some repeat it
        if problem.status in (401, 403) and not _no_credit(problem):
            words = f"{name} does not accept your key. Look at it under Settings, Model source."
        elif _no_credit(problem):
            words = f"There are no credits left at {name}."
        elif problem.status == 429:
            words = f"{name} says that you asked too often or reached a limit. Try again in a while."
        elif problem.status in _BUSY:
            words = f"{name} has a problem or is busy."
        elif re.search(r"tool|function", text) and re.search(r"not support|unsupported|does ?n.t support|no endpoints", text):
            words = f"This model of {name} cannot use tools. Choose another one for this."
        elif "image" in text and re.search(r"not support|unsupported|text-only|does ?n.t support", text):
            words = f"This model of {name} cannot see pictures. Choose one that can."
        elif re.search(r"context|too long|too many tokens|maximum.{0,20}length", text) and problem.status in (400, 413, 422):
            words = f"This chat is too long for the model at {name}."
        elif problem.status == 404:
            words = f"{name} does not offer this model, or not for your key."
        elif re.fullmatch(r"(invalid|bad) request\.?|", problem.said.strip(), re.I):
            words = f"{name} did not accept the question and does not say why. If the chat is long, /compress can help."
        else:
            words = f"{name} did not accept the question."
        return ProviderError(f"{words} It says: {said}" if said else words, passing=problem.status in _BUSY)


def _no_credit(problem: _Refused) -> bool:
    return problem.status == 402 or bool(
        re.search(r"insufficient[_ ](quota|balance|credit|fund)|credit balance is too low|exceeded your current quota|no credits", problem.text, re.I)
    )


def _wish(extra: dict[str, Any]) -> str:
    """How strongly the model shall think, out of what the app would tell a model on this computer."""
    said = extra.get("chat_template_kwargs") or {}
    level = extra.get("reasoning_effort") or said.get("reasoning_effort")
    if said.get("enable_thinking") is False or level == "none":
        return "off"
    return level or ("on" if said.get("enable_thinking") else "")


def _seconds(value: str | None) -> float | None:
    return float(value) if value and re.fullmatch(r"\d+(\.\d+)?", value.strip()) else None


async def _pause(seconds: float, cancel_event: asyncio.Event | None) -> None:
    if cancel_event is None:
        await asyncio.sleep(seconds)
        return
    try:
        await asyncio.wait_for(cancel_event.wait(), seconds)
    except TimeoutError:
        pass


# Claude says it in words when something goes wrong after the answer has begun
_CLAUDES_ERRORS = {
    "invalid_request_error": 400, "authentication_error": 401, "billing_error": 402, "permission_error": 403, "not_found_error": 404,
    "request_too_large": 413, "rate_limit_error": 429, "api_error": 500, "timeout_error": 504, "overloaded_error": 529,
}  # fmt: skip


async def _refusals_raised(
    events: AsyncIterator[tuple[str | None, dict[str, Any]]],
) -> AsyncIterator[tuple[str | None, dict[str, Any]]]:
    """Pass the events of an answer on. An error among them counts like an answer with this error."""
    async for event, data in events:
        if problem := _extract_sse_error(event, data):
            error = data["error"] if isinstance(data.get("error"), dict) else {}
            code = error.get("code")
            raise _Refused(code if isinstance(code, int) else _CLAUDES_ERRORS.get(str(error.get("type")), 500), problem)
        yield event, data


async def _keeping_blocks(
    events: AsyncIterator[tuple[str | None, dict[str, Any]]],
) -> AsyncIterator[tuple[str | None, dict[str, Any]]]:
    """Pass Claude's events on, and keep its signed thinking for the next step with tools."""
    blocks: dict[int, dict[str, Any]] = {}
    calls: list[str] = []
    async for event, data in events:
        index, kind = int(data.get("index") or 0), event or data.get("type")
        if kind == "content_block_start":
            block = data.get("content_block") or {}
            if block.get("type") in ("thinking", "redacted_thinking"):
                blocks[index] = dict(block)
            elif block.get("type") == "tool_use":
                calls.append(block.get("id", ""))
        elif kind == "content_block_delta" and index in blocks:
            delta = data.get("delta") or {}
            for key in ("thinking", "signature"):
                if key in delta:
                    blocks[index][key] = blocks[index].get(key, "") + delta[key]
        yield event, data
    for call_id in calls:
        _keep(call_id, blocks=[blocks[i] for i in sorted(blocks)])


def _give_blocks_back(messages: list[dict[str, Any]]) -> None:
    for message in messages:
        if message["role"] != "assistant" or not isinstance(message["content"], list):
            continue
        calls = [b.get("id", "") for b in message["content"] if b.get("type") == "tool_use"]
        if blocks := next((k["blocks"] for c in calls if (k := _kept.get(c)) and k.get("blocks")), None):
            message["content"] = [*blocks, *message["content"]]
