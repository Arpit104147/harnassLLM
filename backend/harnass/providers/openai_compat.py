"""Any other server that offers OpenAI's chat interface, such as your own llama-server or vLLM."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace

import httpx

from harnass.config import HarnessConfig, ProviderType
from harnass.models import LoadedModelInfo
from harnass.providers._streaming import (
    build_stream_timeout,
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


# Seconds before each new try, when a headless run meets a server that is busy
_WAITS = (2, 5, 15, 30, 60)


class OpenAICompatAdapter(BaseProviderAdapter):
    """Talks to the address the user entered, with the user's own key."""

    def __init__(self, config: HarnessConfig, client: httpx.AsyncClient | None = None) -> None:
        self.base_url = normalize_openai_base_url(config.custom_url)
        self._key = config.custom_api_key
        self._config = config
        self._can_count = not config.plain_server  # your own llama-server can, most others cannot
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=build_stream_timeout(config.stream_read_timeout_s)
        )

    async def close(self) -> None:
        """Close the connection."""
        if self._owns_client:
            await self._client.aclose()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key}"} if self._key else {}

    async def list_models(self) -> list[LoadedModelInfo]:
        """Return the models the server offers."""
        url = f"{self.base_url}/v1/models"
        try:
            response = await self._client.get(url, headers=self._headers(), timeout=10)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise ProviderError(f"No server answers at {self.base_url}. Is it running?") from exc
        if response.status_code in (401, 403):
            raise ProviderError("The server wants a key, or does not accept yours.")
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

    async def count_tokens(self, request: ProviderRequest) -> int | None:
        """Let the server count if it is a llama-server. Others are asked only once."""
        if not self._can_count:
            return None
        count = await count_prompt_tokens(self._client, self.base_url, self._headers(), request)
        self._can_count = count is not None
        return count

    async def stream_chat(
        self, request: ProviderRequest, cancel_event: asyncio.Event | None = None
    ) -> AsyncIterator[ProviderStreamChunk]:
        """Stream an answer from the server."""
        url = f"{self.base_url}/v1/chat/completions"
        if not self._config.plain_server:
            async for chunk in stream_openai_chat(self._client, url, self._headers(), request, cancel_event):
                yield chunk
            return
        effort = self._config.reasoning_effort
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
