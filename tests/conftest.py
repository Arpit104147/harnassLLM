"""Fixtures that several test files share."""

from collections.abc import AsyncIterator
import os
from pathlib import Path

import pytest

import harnass
from harnass.engine import token_scale
from tests.fakes.project import Project


@pytest.fixture(autouse=True)
def nothing_learned_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts like a fresh app, which does not know yet how a model counts tokens."""
    monkeypatch.setattr(token_scale, "_scales", {})


@pytest.fixture(autouse=True)
def keys_stay_in_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test touches the real password store of the person who runs it."""
    monkeypatch.setenv("HARNASS_KEY_STORE", "off")


@pytest.fixture(autouse=True)
def no_real_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test starts the browser of the person who runs it, unless it says so."""
    monkeypatch.setenv("HARNASS_BROWSER", "off")


@pytest.fixture(autouse=True)
def the_code_of_this_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    """A program that a test starts uses the code that the test belongs to, also when another copy is installed."""
    backend = str(Path(harnass.__file__).resolve().parents[1])
    others = [path for path in os.environ.get("PYTHONPATH", "").split(os.pathsep) if path]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([backend, *others]))


@pytest.fixture
async def shop(tmp_path: Path) -> AsyncIterator[Project]:
    """An empty project where edits are accepted and every question is answered with no."""
    project = Project(tmp_path)
    await project.open()
    yield project
    await project.close()
