"""The script with which GitHub gets the app's own browser, against a server of its own and with a stand-in as the browser."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from harnass.runtime.browser_builds import this_system
from tests.fakes.github import FakeGitHub

ROOT = Path(__file__).parents[1]
STAND_IN = ROOT / "tests" / "fakes" / "cdp_flat.py"
VERSION = "159.0.8154.112"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in is a shell script, which Windows does not start")


@pytest.fixture
def server() -> Iterator[FakeGitHub]:
    fake = FakeGitHub()
    yield fake
    fake.close()


def _pins(server: FakeGitHub, folder: Path, text: str, **wrong: str) -> Path:
    """Publish a build whose program is this script, and write a list of builds that names it."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as file:
        entry = zipfile.ZipInfo("shell/browser")
        entry.create_system, entry.external_attr = 3, 0o100755 << 16
        file.writestr(entry, text)
        file.writestr("shell/data", "x" * 20_000)
    data = server.app_files["build.zip"] = buffer.getvalue()
    build = {"url": f"{server.address}/files/build.zip", "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "program": "shell/browser"}
    pins = folder / "pins.json"
    pins.write_text(json.dumps({"chromium": {"version": VERSION, "builds": {this_system(): build | wrong}}}))
    return pins


def _run(folder: Path, pins: Path) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, str(ROOT / "installer" / "get_browser.py"), str(folder / "settings"), "--pins", str(pins)]
    return subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)


def test_it_prints_the_program_and_nothing_else(server: FakeGitHub, tmp_path: Path) -> None:
    pins = _pins(server, tmp_path, f"#!/bin/sh\nexec '{sys.executable}' '{STAND_IN}' \"$@\"\n")
    done = _run(tmp_path, pins)
    program = tmp_path / "settings" / "browsers" / "chromium" / VERSION / "shell" / "browser"
    assert done.returncode == 0, done.stderr
    assert done.stdout == f"{program}\n" and program.is_file()
    assert "HeadlessChrome/159.0.0.0 answered" in done.stderr and "through a pipe" in done.stderr and "MB are here" in done.stderr
    assert _run(tmp_path, pins).stdout == done.stdout  # as it is here now, it is only tried again
    assert server.asked == ["/files/build.zip"]


@pytest.mark.parametrize(
    ("program", "wrong", "said"),
    [
        ("#!/bin/sh\necho 'No usable sandbox!' >&2\nexit 7\n", {}, "It said: No usable sandbox!"),
        ("#!/bin/sh\n", {"sha256": "0" * 64}, "The download is damaged"),
    ],
)
def test_it_says_why_there_is_none(server: FakeGitHub, tmp_path: Path, program: str, wrong: dict[str, str], said: str) -> None:
    done = _run(tmp_path, _pins(server, tmp_path, program, **wrong))
    assert done.returncode == 1 and done.stdout == "" and said in done.stderr and "Traceback" not in done.stderr
