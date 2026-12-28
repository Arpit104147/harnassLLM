"""The connections to the model servers. Each is made when it is needed for the first time."""

from __future__ import annotations

import asyncio

from harnass.config import HarnessConfig, ProviderType
from harnass.providers import BaseProviderAdapter, create_provider_adapter
from harnass.runtime.manager import EngineManager
from harnass.storage import SessionStore


class Adapters:
    """One adapter for each kind of server. Those given from outside, as in tests, always stay."""

    def __init__(
        self,
        cfg: HarnessConfig,
        engine_manager: EngineManager,
        store: SessionStore,
        given: dict[ProviderType, BaseProviderAdapter] | None = None,
    ) -> None:
        self._cfg, self._engine_manager, self._store = cfg, engine_manager, store
        self._given = dict(given or {})
        self._made: dict[ProviderType, BaseProviderAdapter] = dict(self._given)
        for adapter in self._made.values():
            adapter.on_use = store.add_cloud_use

    def get(self, provider: ProviderType) -> BaseProviderAdapter:
        if provider not in self._made:
            self._made[provider] = create_provider_adapter(provider, self._cfg, self._engine_manager)
            self._made[provider].on_use = self._store.add_cloud_use
        return self._made[provider]

    async def forget(self) -> None:
        """Connect anew with the next question, because an address or a key has changed."""
        for provider, adapter in list(self._made.items()):
            if provider not in self._given and provider != ProviderType.LLAMA_CPP:
                self._made.pop(provider, None)
                await _close(adapter)

    async def close(self) -> None:
        for adapter in self._made.values():
            await _close(adapter)


async def _close(adapter: BaseProviderAdapter) -> None:
    close_fn = getattr(adapter, "close", None)
    if callable(close_fn):
        res = close_fn()
        if asyncio.iscoroutine(res):
            await res
