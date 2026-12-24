"""The files of a release on GitHub: which there are, and getting one that is checked on arrival."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from harnass.runtime.downloads import DownloadError


class Asset(BaseModel):
    """One file to download."""

    file: str
    url: str
    size_bytes: int
    sha256: str


def read_assets(found: list[dict[str, Any]]) -> dict[str, Asset]:
    """Return the files of a release by name. One without a checksum cannot be checked, so it is left out."""
    return {
        asset["name"]: Asset(
            file=asset["name"],
            url=asset["browser_download_url"],
            size_bytes=asset["size"],
            sha256=asset["digest"].removeprefix("sha256:"),
        )
        for asset in found
        if str(asset.get("digest") or "").startswith("sha256:")
    }


async def fetch(client: httpx.AsyncClient, asset: Asset, target: Path, *, at_most: int) -> AsyncIterator[int]:
    """Download a file. Yields the bytes received so far, and fails if it is not exactly the right one."""
    checksum = hashlib.sha256()
    size = 0
    try:
        async with client.stream("GET", asset.url, follow_redirects=True) as response:
            response.raise_for_status()
            with target.open("wb") as file:
                async for block in response.aiter_bytes(1024 * 256):
                    size += len(block)
                    if size > at_most:
                        raise DownloadError("The download is larger than expected.")
                    checksum.update(block)
                    file.write(block)
                    yield size
    except httpx.HTTPError as exc:
        raise DownloadError("The download was interrupted. Try again.") from exc
    if checksum.hexdigest() != asset.sha256:
        target.unlink(missing_ok=True)
        raise DownloadError("The download is damaged, so it was deleted. Try again.")
