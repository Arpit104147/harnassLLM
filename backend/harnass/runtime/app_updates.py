"""Whether there is a newer version of the app. It only looks: nothing is downloaded."""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import suppress
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from harnass import __version__
from harnass.config import HarnessConfig

# No other link is shown, whatever the answer says
_PAGES = "https://github.com/Arpit104147/harnassLLM/releases/"
_VERSION_RE = re.compile(r"v?(\d{1,6}\.\d{1,6}\.\d{1,6})", re.ASCII)
_KEEP_ANSWER_S = 24 * 3600
_TIME_LIMIT_S = 10.0
_FILE = "app-update.json"


class AppUpdate(BaseModel):
    """The version in use, and the newest one as far as it is known."""

    current: str
    latest: str = ""
    newer: bool = False
    url: str = ""  # the page of the newest version, only when it is newer
    problem: str = ""  # why GitHub could not be asked


class _Answer(BaseModel):
    """What GitHub said last."""

    tried: float = 0  # when it was last asked
    latest: str = ""
    url: str = ""
    problem: str = ""


def is_newer(latest: str, current: str) -> bool:
    """Compare two versions as numbers, so that 0.10.0 comes after 0.9.0."""
    found, here = _VERSION_RE.fullmatch(latest), _VERSION_RE.fullmatch(current)
    return bool(found and here) and _numbers(found[1]) > _numbers(here[1])


def _numbers(version: str) -> list[int]:
    return [int(part) for part in version.split(".")]


def _read_release(found: dict[str, Any]) -> tuple[str, str]:
    """Return the version and page of a release, or nothing if it is not a real one."""
    version = _VERSION_RE.fullmatch(str(found.get("tag_name")))
    url = str(found.get("html_url"))
    rest = url.removeprefix(_PAGES)
    # Dots and percent signs could lead away from the releases
    safe = url.startswith(_PAGES) and re.fullmatch(r"[\w./+-]+", rest) and ".." not in rest
    if not version or not safe or found.get("draft") or found.get("prerelease"):
        return "", ""
    return version[1], url


class AppUpdates:
    """Asks GitHub at most once a day, and keeps the answer on disk."""

    def __init__(self, config: HarnessConfig, current: str = __version__) -> None:
        self._config = config
        self._current = current
        self._path = config.global_config_dir.expanduser().resolve() / _FILE
        self._lock = asyncio.Lock()

    async def get(self, client: httpx.AsyncClient, *, refresh: bool = False) -> AppUpdate:
        """`refresh` is the user asking: it works even with the daily question switched off."""
        if not refresh and not self._config.check_app_updates:
            return AppUpdate(current=self._current)
        async with self._lock:  # two at once would ask twice
            answer = self._read()
            if refresh or not 0 <= time.time() - answer.tried < _KEEP_ANSWER_S:
                await self._ask(client, answer)
        newer = is_newer(answer.latest, self._current)
        return AppUpdate(
            current=self._current,
            latest=answer.latest,
            newer=newer,
            url=answer.url if newer else "",
            problem=answer.problem,
        )

    async def _ask(self, client: httpx.AsyncClient, answer: _Answer) -> None:
        answer.tried = time.time()
        try:
            response = await client.get(
                self._config.app_releases_url,
                headers={"Accept": "application/vnd.github+json"},
                timeout=_TIME_LIMIT_S,
            )
            found = response.raise_for_status().json()
            if not isinstance(found, dict):
                raise ValueError("not a release")
        except (httpx.HTTPError, httpx.InvalidURL):
            answer.problem = "GitHub could not be reached."
        except ValueError:
            answer.problem = "GitHub sent an unexpected answer."
        else:
            answer.latest, answer.url = _read_release(found)
            answer.problem = ""
        with suppress(OSError):
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(answer.model_dump_json(), encoding="utf-8")

    def _read(self) -> _Answer:
        try:
            return _Answer.model_validate_json(self._path.read_bytes())
        except (OSError, ValidationError):
            return _Answer()
