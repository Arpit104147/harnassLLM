"""Fixtures that several test files share."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from harnass.engine import token_scale
from tests.fakes.project import Project


@pytest.fixture(autouse=True)
def nothing_learned_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts like a fresh app, which does not know yet how a model counts tokens."""
    monkeypatch.setattr(token_scale, "_scales", {})


@pytest.fixture
async def shop(tmp_path: Path) -> AsyncIterator[Project]:
    """An empty project where edits are accepted and every question is answered with no."""
    project = Project(tmp_path)
    await project.open()
    yield project
    await project.close()
