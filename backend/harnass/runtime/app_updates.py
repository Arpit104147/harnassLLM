"""Whether there is a newer version of the app. This only looks, `app_installer` gets it."""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import suppress
from typing import Any, NamedTuple

import httpx
from pydantic import BaseModel, ValidationError

from harnass import __version__
from harnass.config import HarnessConfig
from harnass.runtime.release_files import Asset, read_assets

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
    url: str = ""  # the page of the newest version, when it is newer or was just installed
    problem: str = ""  # why GitHub could not be asked
    can_install: bool = False  # whether the app can get and install it by itself
    just_installed: bool = False  # this is the first start after the app updated itself


class NoAnswer(RuntimeError):
    """GitHub did not say which version is newest, with a reason for the user."""


class AppRelease(NamedTuple):
    """The newest version on GitHub."""

    version: str  # empty when it is not a finished version
    url: str
    files: dict[str, Asset]


class _Answer(BaseModel):
    """What GitHub said last."""

    tried: float = 0  # when it was last asked
    latest: str = ""
    url: str = ""
    problem: str = ""
    installed: str = ""  # the version that the app put in the place of itself, until its next start


def is_newer(latest: str, current: str) -> bool:
    """Compare two versions as numbers, so that 0.10.0 comes after 0.9.0."""
    found, here = _VERSION_RE.fullmatch(latest), _VERSION_RE.fullmatch(current)
    return bool(found and here) and _numbers(found[1]) > _numbers(here[1])


def _numbers(version: str) -> list[int]:
    return [int(part) for part in version.split(".")]


def _read_release(found: dict[str, Any]) -> AppRelease:
    """Return the version, page and files of a release, or nothing if it is not a real one."""
    version = _VERSION_RE.fullmatch(str(found.get("tag_name")))
    url = str(found.get("html_url"))
    rest = url.removeprefix(_PAGES)
    # Dots and percent signs could lead away from the releases
    safe = url.startswith(_PAGES) and re.fullmatch(r"[\w./+-]+", rest) and ".." not in rest
    if not version or not safe or found.get("draft") or found.get("prerelease"):
        return AppRelease("", "", {})
    return AppRelease(version[1], url, read_assets(found.get("assets") or []))


class AppUpdates:
    """Asks GitHub at most once a day, and keeps the answer on disk."""

    def __init__(self, config: HarnessConfig, current: str = __version__) -> None:
        self._config = config
        self._current = current
        self._path = config.global_config_dir.expanduser().resolve() / _FILE
        self._lock = asyncio.Lock()
        answer = self._read()
        self._just_installed = answer.installed == current
        if answer.installed:
            answer.installed = ""
            self._write(answer)

    async def get(self, client: httpx.AsyncClient, *, refresh: bool = False) -> AppUpdate:
        """`refresh` is the user asking: it works even with the daily question switched off."""
        wanted = refresh or self._config.check_app_updates
        if wanted:
            async with self._lock:  # two at once would ask twice
                if refresh or not 0 <= time.time() - self._read().tried < _KEEP_ANSWER_S:
                    with suppress(NoAnswer):  # it is remembered as the problem
                        await self.newest(client)
        answer = self._read()
        newer = wanted and is_newer(answer.latest, self._current)
        just_installed = self._just_installed and answer.latest == self._current
        return AppUpdate(
            current=self._current,
            latest=answer.latest,
            newer=newer,
            url=answer.url if newer or just_installed else "",
            problem=answer.problem,
            just_installed=just_installed,
        )

    async def newest(self, client: httpx.AsyncClient) -> AppRelease:
        """Ask GitHub for the newest version, and remember what it said."""
        news: dict[str, Any] = {"tried": time.time(), "problem": ""}
        try:
            release = await self._ask(client)
            news |= {"latest": release.version, "url": release.url}
            return release
        except NoAnswer as exc:
            news["problem"] = str(exc)
            raise
        finally:
            self._write(self._read().model_copy(update=news))

    async def _ask(self, client: httpx.AsyncClient) -> AppRelease:
        try:
            response = await client.get(
                self._config.app_releases_url,
                headers={"Accept": "application/vnd.github+json"},
                timeout=_TIME_LIMIT_S,
            )
            return _read_release(response.raise_for_status().json())
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise NoAnswer("GitHub could not be reached.") from exc
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise NoAnswer("GitHub sent an unexpected answer.") from exc

    def note_installed(self, version: str) -> None:
        """Remember that the app was just replaced, so that the new version can say so."""
        answer = self._read()
        answer.installed = version
        self._write(answer)

    def _write(self, answer: _Answer) -> None:
        with suppress(OSError):
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(answer.model_dump_json(), encoding="utf-8")

    def _read(self) -> _Answer:
        try:
            return _Answer.model_validate_json(self._path.read_bytes())
        except (OSError, ValidationError):
            return _Answer()
