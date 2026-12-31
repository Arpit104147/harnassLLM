"""Any other server that speaks OpenAI's language: your own, one on the internet, and all connected services."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from dataclasses import replace
import ipaddress
import json
import logging
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from harnass.config import HarnessConfig, ProviderType
from harnass.models import CloudUse, LoadedModelInfo
from harnass.providers._streaming import (
    build_client,
    count_prompt_tokens,
    normalize_openai_base_url,
    stream_openai_chat,
)
from harnass.providers.base import (
    BaseProviderAdapter,
    ProviderError,
    ProviderRequest,
    ProviderStreamChunk,
)
from harnass.providers.cloud import CloudConnection
from harnass.providers.cloud_services import BY_ID, PREFIX, SERVICES, Service, split_id

logger = logging.getLogger(__name__)

# Seconds before each new try, when a headless run meets a server that is busy
_WAITS = (2, 5, 15, 30, 60)


def is_nearby(address: str) -> bool:
    """Whether an address is this computer or one in the same network, and not on the internet."""
    host = urlsplit(address if "://" in address else f"//{address}").hostname or ""
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return "." not in host or host.endswith((".local", ".localhost", ".lan", ".internal", ".test"))


_VERSION_RE = re.compile(r"/(v\d\w*|openai)$")


def _with_version(address: str) -> str:
    """Put /v1 behind an address that names no version. Sarvam has /v2, and Google ends with /openai."""
    return address if _VERSION_RE.search(address) else f"{address}/v1"


def service_at(address: str) -> Service:
    """Describe the server at an address that the user typed, with or without its version or a path."""
    base = re.sub(r"/(chat/completions|completions|models|messages)$", "", address.strip().rstrip("/"))
    base = base if "://" in base else f"https://{base}"
    base = _with_version(base)
    host = urlsplit(base).hostname or base
    known = next((s for s in SERVICES if urlsplit(s.url).hostname == host), None)
    if known:
        return replace(known, id="own", url=known.url if known.style == "anthropic" else base)
    return Service("own", host, base, "", "")


class _Seen:
    """How many tokens an answer took. Where the service did not say it, because it was stopped, this is a guess."""

    def __init__(self, request: ProviderRequest) -> None:
        self._request = request
        self._read: int | None = None
        self._cached: int | None = None
        self._written: int | None = None
        self._letters = 0
        self.began = False

    def add(self, chunk: ProviderStreamChunk) -> None:
        if chunk.waiting:
            return
        self.began = True
        self._read = self._read if chunk.prompt_tokens is None else chunk.prompt_tokens
        self._cached = self._cached if chunk.cached_tokens is None else chunk.cached_tokens
        self._written = self._written if chunk.completion_tokens is None else chunk.completion_tokens
        self._letters += len(chunk.content_delta) + len(chunk.thinking_delta)
        self._letters += sum(len(str((d.get("function") or {}).get("arguments") or "")) for d in chunk.tool_call_deltas)

    @property
    def guessed(self) -> bool:
        """Whether the service left out how much it read or wrote, so that the app had to guess."""
        return self._read is None or self._written is None

    def tokens(self) -> tuple[int, int, int]:
        """Return how many were read, how many of them the service still remembered, and how many were written."""
        read = self._asked() if self._read is None else self._read
        written = max(self._written or 0, 0) if self._written is not None else self._letters // 4
        return read, min(self._cached or 0, read), written

    def _asked(self) -> int:
        def letters(content: Any) -> int:
            if isinstance(content, str):
                return len(content)
            return sum(len(part.get("text") or "") for part in content or [] if isinstance(part, dict))

        asked = self._request
        calls = [m["tool_calls"] for m in asked.messages if m.get("tool_calls")]
        return (sum(letters(m.get("content")) for m in asked.messages) + len(json.dumps([asked.tools, calls]))) // 4


#: The address the app starts with. As long as it is this one, the user has typed none
NO_SERVER: str = HarnessConfig.model_fields["custom_url"].default
_QUIET_SECONDS = 300.0


class OpenAICompatAdapter(BaseProviderAdapter):
    """Talks to the address the user entered and to every connected service, each with its own key."""

    def __init__(self, config: HarnessConfig, client: httpx.AsyncClient | None = None) -> None:
        self.base_url = normalize_openai_base_url(config.custom_url)
        self._api = _with_version(self.base_url)
        self._key = config.custom_api_key
        self._config = config
        self._ask_again_at = 0.0
        self._can_count = not config.plain_server  # your own llama-server can, most others cannot
        self._owns_client = client is None
        self._client = client or build_client(config.stream_read_timeout_s)
        # A server on the internet gets only the fields that all know. A run from the command line has its own rules
        away = bool(self.base_url) and not config.plain_server and not is_nearby(self.base_url)
        self._own_away = CloudConnection(service_at(config.custom_url), self._key, self._client) if away else None
        # The same service can also be connected with a key. Then that one counts, or every model would be there twice
        host = urlsplit(self._own_away.service.url).hostname if self._own_away else ""
        self._same = next((s for s in SERVICES if urlsplit(s.url).hostname == host and config.cloud_keys.get(s.id)), None)

    def _services(self) -> list[CloudConnection]:
        if self._config.plain_server:
            return []
        keys = self._config.cloud_keys
        return [CloudConnection(BY_ID[name], key, self._client) for name, key in keys.items() if name in BY_ID and key]

    async def close(self) -> None:
        """Close the connection."""
        if self._owns_client:
            await self._client.aclose()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key}"} if self._key else {}

    async def list_models(self) -> list[LoadedModelInfo]:
        """Return the models of the user's own server and of all connected services."""
        services = self._services()
        own, *others = await asyncio.gather(
            self._own_models(), *(s.list_models() for s in services), return_exceptions=True
        )
        found = [model for answer in (own, *others) if isinstance(answer, list) for model in answer]
        if not found:
            # With services connected, nobody misses the server of their own
            problems = [a for a in ((*others, own) if services else (own,)) if isinstance(a, BaseException)]
            if problems:
                raise problems[0]
        return found

    async def _own_models(self) -> list[LoadedModelInfo]:
        if self._same:
            return []
        if self._config.custom_url == NO_SERVER and self._services():
            return []  # nobody typed this address, and on it can be the user's own web server
        if time.monotonic() < self._ask_again_at:
            raise ProviderError(f"The server at {self.base_url} is not a model server.")
        if self._own_away:
            start = f"{PREFIX}own/"
            return [m.model_copy(update={"model_id": m.model_id.removeprefix(start)}) for m in await self._own_away.list_models()]
        url = f"{self._api}/models"
        try:
            response = await self._client.get(url, headers=self._headers(), timeout=10)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise ProviderError(f"No server answers at {self.base_url}. Is it running?") from exc
        if response.status_code in (401, 403):
            raise ProviderError("The server wants a key, or does not accept yours.")
        if response.status_code in (404, 405, 501):
            # Some other server. Asking it all the time only fills the user's terminal with errors
            self._ask_again_at = time.monotonic() + _QUIET_SECONDS
            raise ProviderError(f"The server at {self.base_url} is not a model server.")
        if response.status_code >= 400:
            raise ProviderError(f"The server at {self.base_url} answered with error {response.status_code}.")
        try:
            items = response.json()["data"]
            return [self._describe(item) for item in items if item.get("id")]
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ProviderError(f"{url} does not list models the way OpenAI's servers do.") from exc

    @staticmethod
    def _describe(item: dict[str, object]) -> LoadedModelInfo:
        meta = item.get("meta")  # llama-server puts its facts here
        facts = {**item, **(meta if isinstance(meta, dict) else {})}

        def number(*names: str) -> int | None:
            return next((v for n in names if isinstance(v := facts.get(n), int) and v > 0), None)

        return LoadedModelInfo(
            model_id=str(item["id"]),
            provider=ProviderType.OPENAI_COMPAT,
            context_length=number("n_ctx", "context_length", "max_model_len"),
            max_context_length=number("n_ctx_train", "max_context_length", "max_model_len"),
            is_loaded=True,
        )

    async def health_check(self) -> bool:
        """Return whether the server answers."""
        try:
            await self.list_models()
        except ProviderError:
            return False
        return True

    def is_away(self, model_id: str) -> bool:
        """Return whether this model runs at a service on the internet."""
        return bool(self._own_away or split_id(model_id))

    async def _count(self, request: ProviderRequest, service: CloudConnection, name: str, seen: _Seen) -> None:
        """Tell the app what an answer cost. Never lets the answer fail."""
        if self.on_use is None or not seen.began:
            return
        try:
            read, cached, written = seen.tokens()
            price = await service.price(request.model_id, name)
            await self.on_use(
                CloudUse(
                    session_id=request.session_id or request.chat_id.partition(":")[0],
                    model_id=f"{PREFIX}{service.service.id}/{name}",
                    read_tokens=read,
                    cached_tokens=cached,
                    written_tokens=written,
                    currency=price.currency if price else "",
                    cost=price.cost(read, cached, written) if price else 0.0,
                    estimated=seen.guessed,
                )
            )
        except Exception:
            logger.exception("The cost of an answer could not be counted")

    async def count_tokens(self, request: ProviderRequest) -> int | None:
        """Let the server count if it is a llama-server. Others are asked only once."""
        if not self._can_count or self._own_away or split_id(request.model_id):
            return None
        count = await count_prompt_tokens(self._client, self.base_url, self._headers(), request)
        self._can_count = count is not None
        return count

    async def stream_chat(
        self, request: ProviderRequest, cancel_event: asyncio.Event | None = None
    ) -> AsyncIterator[ProviderStreamChunk]:
        """Stream an answer from the server, or from the service in the name of the model."""
        away = self._own_away and (self._own_away, request.model_id)
        if found := split_id(request.model_id):
            service, name = found
            if not (key := self._config.cloud_keys.get(service.id)):
                raise ProviderError(f"{service.name} is not connected. Add your key under Settings, Model source.")
            away = CloudConnection(service, key, self._client), name
        elif self._same:  # a chat that was begun with the address
            away = CloudConnection(self._same, self._config.cloud_keys[self._same.id], self._client), request.model_id
        if away:
            seen = _Seen(request)
            try:
                async for chunk in away[0].stream_chat(request, away[1], cancel_event):
                    seen.add(chunk)
                    yield chunk
            finally:  # an answer that was stopped has a price as well
                await self._count(request, *away, seen)
            return
        url = f"{self._api}/chat/completions"
        if not self._config.plain_server:
            async for chunk in stream_openai_chat(self._client, url, self._headers(), request, cancel_event):
                yield chunk
            return
        effort = self._config.reasoning_effort
        effort = "" if effort.strip().lower() == "auto" else effort  # the app's own word, unknown to servers
        request = replace(
            request,
            temperature=self._config.temperature,
            top_p=None,
            cache_prompt=False,
            extra_body={"reasoning_effort": effort} if effort else {},
        )
        for wait in (*_WAITS, None):
            began = False
            try:
                async for chunk in stream_openai_chat(self._client, url, self._headers(), request, cancel_event):
                    began = True
                    yield chunk
                return
            except ProviderError as exc:  # half an answer cannot be asked for again
                if began or wait is None or not exc.passing or (cancel_event and cancel_event.is_set()):
                    raise
            await asyncio.sleep(wait)
