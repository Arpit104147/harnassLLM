"""What the other tests believe about programs: both ways to ask for it say the same."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests import programs

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows has neither /proc nor ps")


@pytest.fixture(params=["as here", "ps"])
def way(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Once as this system does it, and once as if it had no /proc."""
    if request.param == "ps":
        if not shutil.which("ps"):
            pytest.skip("no ps here")
        monkeypatch.setattr(programs, "Path", lambda place: Path(f"/nowhere{place}"))


def test_a_program_while_it_runs_and_after_it(way: None) -> None:
    child = subprocess.Popen([sys.executable, "-c", "input()", "a-word-of-mine"], stdin=subprocess.PIPE)
    assert programs.is_alive(child.pid) and programs.parent_of(child.pid) == os.getpid()
    assert programs.children_of(os.getpid(), "a-word-of-mine") == [child.pid]
    assert programs.children_of(os.getpid(), "another-word") == []
    child.kill()
    os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)  # it has ended, and nobody has picked it up
    assert not programs.is_alive(child.pid)
    child.wait()
    assert not programs.is_alive(child.pid) and programs.children_of(os.getpid(), "a-word-of-mine") == []
