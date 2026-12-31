"""Knows whether a model on this computer reads or answers right now, so that work in the background can wait for it."""

from __future__ import annotations

import ipaddress
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

_working = 0  # requests under way


@asynccontextmanager
async def at_work(address: str) -> AsyncIterator[None]:
    """Around a request to a model. One on another computer takes nothing from this one, so it does not count."""
    global _working
    counts = _is_here(address)
    _working += counts
    try:
        yield
    finally:
        _working -= counts


def model_is_working() -> bool:
    """Whether a model on this computer reads a question or writes an answer now."""
    return _working > 0


def _is_here(address: str) -> bool:
    host = urlsplit(address).hostname or ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost" or host.endswith(".localhost")
