"""Looking for a new version of the app. No test here talks to the real GitHub."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from harnass import __version__
from harnass.config import HarnessConfig
from harnass.runtime.app_updates import AppUpdates, is_newer
from harnass.server import create_app
from tests.fakes.github import FakeGitHub

LINK = "https://github.com/Arpit104147/harnassLLM/releases/tag/"


def release(version: str, **other: Any) -> dict[str, Any]:
    return {"tag_name": f"v{version}", "html_url": f"{LINK}v{version}", "draft": False, "prerelease": False, **other}


class Answering:
    """Stands in for GitHub: `answer` is what it says, None means there is no internet."""

    def __init__(self, answer: Any) -> None:
        self.answer = answer
        self.asked: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        if self.answer is None:
            raise httpx.ConnectError("no internet", request=request)
        if isinstance(self.answer, str):
            return httpx.Response(200, text=self.answer)
        return httpx.Response(200, json=self.answer)


def updates(tmp_path: Path, **settings: Any) -> AppUpdates:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path, **settings)
    return AppUpdates(config, current="0.9.0")


async def ask(looking: AppUpdates, github: Answering, *, refresh: bool = False):
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        return await looking.get(client, refresh=refresh)


@pytest.mark.parametrize(
    ("latest", "current", "newer"),
    [
        ("0.10.0", "0.9.0", True),
        ("0.9.0", "0.10.0", False),
        ("1.0.0", "0.99.99", True),
        ("0.9.1", "0.9.0", True),
        ("0.9.0", "0.9.0", False),
        ("0.8.0", "0.9.0", False),
        ("", "0.9.0", False),
        ("new", "0.9.0", False),
    ],
)
def test_versions_are_compared_as_numbers(latest: str, current: str, newer: bool) -> None:
    assert is_newer(latest, current) is newer


@pytest.mark.asyncio
async def test_a_newer_version_is_news(tmp_path: Path) -> None:
    github = Answering(release("0.10.0"))
    found = await ask(updates(tmp_path), github)
    assert (found.current, found.latest, found.newer) == ("0.9.0", "0.10.0", True)
    assert (found.url, found.problem) == (f"{LINK}v0.10.0", "")
    # Only the question itself is sent, not even the version in use
    request = github.asked[0]
    assert request.method == "GET"
    assert str(request.url) == "https://api.github.com/repos/Arpit104147/harnassLLM/releases/latest"
    assert "0.9.0" not in str(request.headers) and not request.content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        release("0.9.0"),
        release("0.8.0"),
        release("1.0.0", draft=True),
        release("1.0.0", prerelease=True),
        release("1.0.0-rc1"),
        release("1.0.0", html_url="https://example.com/releases/tag/v1.0.0"),
        release("1.0.0", html_url="https://github.com/Arpit104147/harnassLLM-fake/releases/tag/v1.0.0"),
        release("1.0.0", html_url=f"{LINK}../../../../someone/else"),
        release("1.0.0", html_url=f"{LINK}%2e%2e/%2e%2e"),
        release("1.0.0", html_url=None),
        {"tag_name": 5},
        {},
        [],
        "<html>not json</html>",
    ],
)
async def test_everything_else_is_no_news(tmp_path: Path, answer: Any) -> None:
    found = await ask(updates(tmp_path), Answering(answer))
    assert not found.newer and not found.url


@pytest.mark.asyncio
async def test_the_answer_is_kept_for_a_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    github = Answering(release("1.0.0"))
    await ask(updates(tmp_path), github)
    assert (await ask(updates(tmp_path), github)).newer  # after a restart too
    assert len(github.asked) == 1
    assert (await ask(updates(tmp_path), github, refresh=True)).newer
    assert len(github.asked) == 2
    later = time.time() + 24 * 3600 + 1
    monkeypatch.setattr(time, "time", lambda: later)
    await ask(updates(tmp_path), github)
    assert len(github.asked) == 3


@pytest.mark.asyncio
async def test_without_internet_the_old_answer_stays(tmp_path: Path) -> None:
    looking = updates(tmp_path)
    github = Answering(None)
    found = await ask(looking, github)
    assert (found.newer, found.problem) == (False, "GitHub could not be reached.")
    await ask(looking, github)
    assert len(github.asked) == 1  # a failed question counts for the day too
    github.answer = release("1.0.0")
    await ask(looking, github, refresh=True)
    github.answer = None
    found = await ask(looking, github, refresh=True)
    assert (found.latest, found.newer, found.problem) == ("1.0.0", True, "GitHub could not be reached.")


@pytest.mark.asyncio
async def test_switched_off_it_only_asks_when_told(tmp_path: Path) -> None:
    github = Answering(release("1.0.0"))
    looking = updates(tmp_path, check_app_updates=False)
    found = await ask(looking, github)
    assert (found.current, found.newer, github.asked) == ("0.9.0", False, [])
    assert (await ask(looking, github, refresh=True)).newer
    assert len(github.asked) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("daily", [True, False])
async def test_the_first_start_after_an_update_says_so_once(tmp_path: Path, daily: bool) -> None:
    github = Answering(release("1.0.0"))
    before = updates(tmp_path)
    await ask(before, github)
    before.note_installed("1.0.0")
    assert not (await ask(before, github)).just_installed  # the old version still runs
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path, check_app_updates=daily)
    after = AppUpdates(config, current="1.0.0")
    for _ in range(2):  # the page may ask again
        found = await ask(after, github)
        assert (found.just_installed, found.newer, found.url) == (True, False, f"{LINK}v1.0.0")
    assert not (await ask(AppUpdates(config, current="1.0.0"), github)).just_installed
    # It did not work: the old version starts again, and tells about the new one as before
    before.note_installed("1.0.0")
    assert not (await ask(updates(tmp_path), github)).just_installed


def test_the_route_and_the_switch(tmp_path: Path) -> None:
    github = FakeGitHub()
    github.app = release("99.0.0")
    config = HarnessConfig(
        workspace_root=tmp_path, global_config_dir=tmp_path, app_releases_url=f"{github.address}/app/latest"
    )
    try:
        with TestClient(create_app(config)) as client:
            assert client.get("/settings").json()["check_app_updates"] is True
            client.patch("/settings", json={"check_app_updates": False})
            assert client.get("/app/update").json()["newer"] is False
            assert github.asked == []
            found = client.get("/app/update?refresh=true").json()
            assert found == {
                "current": __version__,
                "latest": "99.0.0",
                "newer": True,
                "url": f"{LINK}v99.0.0",
                "problem": "",
                "can_install": False,  # it runs from its source code
                "just_installed": False,
            }
        assert HarnessConfig.load_with_user_settings(global_config_dir=tmp_path).check_app_updates is False
    finally:
        github.close()
