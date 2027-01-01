"""Fixtures that several test files share."""

from collections.abc import AsyncIterator
import os
from pathlib import Path
import sys

import pytest

import harnass
from harnass.engine import token_scale
from harnass.config import HarnessConfig
from harnass.runtime.browser_runtime import BrowserRuntime, find
from tests import real_browser as browsers
from tests.fakes.project import Project


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """On Windows and macOS, leave out the tests of things that only Linux has. The lists say why."""
    listed = {"win32": "not_on_windows.txt", "darwin": "not_on_macos.txt"}.get(sys.platform)
    if listed is None:
        return
    lines = (Path(__file__).parent / listed).read_text("utf-8").splitlines()
    names = {line for line in lines if line and not line.startswith("#")}
    for item in items:
        file, _, test = item.nodeid.split("[")[0].rpartition("/")[2].partition("::")
        if file in names or f"{file}::{test}" in names:
            item.add_marker(pytest.mark.skip(reason=f"see tests/{listed}"))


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


@pytest.fixture
def real_browser(no_real_browser: None, monkeypatch: pytest.MonkeyPatch) -> str:
    """The browser that the app finds on this computer, or the one that HARNASS_BROWSER names, for the tests that need a real one."""
    if browsers.CHOSEN is None:
        monkeypatch.delenv("HARNASS_BROWSER")
    else:
        monkeypatch.setenv("HARNASS_BROWSER", browsers.CHOSEN)
    found = None if os.environ.get("HARNASS_NO_PAGE_CHECK") else find(HarnessConfig().global_config_dir)
    if found is None:
        browsers.missing()
    monkeypatch.setenv("HARNASS_BROWSER", found.program)  # also where a test has a config folder of its own
    return found.program


@pytest.fixture
async def browser_runtime(tmp_path: Path) -> AsyncIterator[BrowserRuntime]:
    """What starts the browser for the app, with a config folder of its own."""
    runtime = BrowserRuntime(tmp_path / "browser-config")
    yield runtime
    await runtime.close()


@pytest.fixture(autouse=True)
def no_language_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The language servers installed on the machine change no test, unless it says so."""
    monkeypatch.setenv("HARNASS_LSP", "off")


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
