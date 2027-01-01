"""What runs the test files one by one: nothing that goes wrong in one of them hides, and nothing hides the others."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from tests import run_files

FILES = {
    "test_a_hangs.py": "import time\n\ndef test_before(): assert 1 == 2\n\ndef test_slow(): time.sleep(60)\n",
    "test_b_fails.py": "def test_good(): pass\n\ndef test_bad():\n    left = 3\n    assert left == 4, 'the cups'\n",
    "test_c_dies.py": "import os\n\ndef test_end(): os._exit(7)\n",
    "test_d_good.py": "def test_good(): pass\n",
    "test_e_empty.py": "",
}


@pytest.mark.skipif(sys.platform == "win32", reason="there a program that hangs is only ended, without its last words")
def test_every_file_has_its_say(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    for name, text in FILES.items():
        (tmp_path / name).write_text(text)
    places = [str(tmp_path / name) for name in FILES]
    assert run_files.main([*places, "--seconds", "5", "-p", "no:cacheprovider", "--rootdir", str(tmp_path)]) == 1
    said, _ = capfd.readouterr()
    shown, _, end = said.partition("\n5 files, 4 failures\n")
    assert [line.split(" (")[0] for line in shown.splitlines() if line.startswith(("ok ", "NOT OK "))] == [
        "NOT OK test_a_hangs.py", "NOT OK test_b_fails.py", "NOT OK test_c_dies.py", "ok test_d_good.py", "ok test_e_empty.py",
    ]  # fmt: skip
    assert "assert left == 4" in shown and "Timeout (0:00:04)" in shown and "in test_slow" in shown  # where it hung
    assert [re.sub(r"(?<= )\S*/", "", line) for line in end.splitlines()] == [
        "FAILED test_a_hangs.py::test_before - assert 1 == 2",
        "FAILED test_a_hangs.py - it was not done after 5 s, so it was ended there",
        "FAILED test_b_fails.py::test_bad - AssertionError: the cups",
        "FAILED test_c_dies.py - Python ended with code 7",
    ]


def test_the_parts_are_all_files_once(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(run_files, "run", lambda file, seconds, options: (seen.append(file.name), (True, ""))[1])
    for part in range(4):
        assert run_files.main(["--part", f"{part}/4"]) == 0
    assert sorted(seen) == sorted(file.name for file in Path(__file__).parent.glob("test_*.py"))
