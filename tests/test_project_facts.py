"""The app finds the command that tests a project, and says nothing when it is not certain."""

import json
import subprocess
import sys
import venv
from pathlib import Path

import pytest

from harnass.engine import project_facts
from harnass.engine.project_facts import find_test_command
from harnass.tools.pty_runner import build_command_env, find_python_environment


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _add_pytest(root: Path) -> None:
    """Give a project its own Python, with the pytest that runs this test."""
    venv.create(root / ".venv", symlinks=True)
    site = next((root / ".venv").glob("lib/python3*/site-packages"))
    for name in ("pytest", "_pytest", "py.py", "pluggy", "iniconfig", "packaging", "pygments"):
        (site / name).symlink_to(Path(pytest.__file__).parent.parent / name)


def _runs(root: Path, command: str) -> bool:
    """Run it as the terminal tool does, with the project's `.venv` first on the PATH."""
    env = build_command_env(root, "advanced", find_python_environment(root))  # type: ignore[arg-type]
    return subprocess.run(command, shell=True, cwd=root, env=env, capture_output=True).returncode == 0


def _fake_venv(place: Path) -> None:
    (place / ".venv" / "lib" / "python3.13" / "site-packages" / "pytest").mkdir(parents=True)
    (place / ".venv" / "bin").mkdir()
    (place / ".venv" / "bin" / "python").symlink_to(sys.executable)


TEST = "from calc import mul\n\ndef test_mul():\n    assert mul(3, 4) == 12\n"
CASE = """import unittest
from calc import mul

class T(unittest.TestCase):
    def test_mul(self):
        self.assertEqual(mul(3, 4), 12)
"""
CODE = "def mul(a, b):\n    return a * b\n"


def test_the_test_command_is_one_that_works(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path, {"calc.py": CODE, "tests/test_calc.py": TEST})
    _add_pytest(tmp_path)
    assert find_test_command(tmp_path) == "python -m pytest -q"
    assert _runs(tmp_path, "python -m pytest -q")

    # Without pytest there is still what comes with Python, if the tests are written for it
    monkeypatch.setattr(project_facts, "_python_of", lambda *_: ("python3", False))
    assert find_test_command(tmp_path) == ""
    _write(tmp_path, {"tests/test_calc.py": CASE})
    assert find_test_command(tmp_path) == "python3 -m unittest discover tests"
    assert _runs(tmp_path, "python3 -m unittest discover tests")
    (tmp_path / "tests" / "__init__.py").touch()
    assert find_test_command(tmp_path) == "python3 -m unittest"
    assert _runs(tmp_path, "python3 -m unittest")


def test_without_a_venv_it_is_python3(tmp_path: Path) -> None:
    _write(tmp_path, {"calc.py": CODE, "test_calc.py": CASE})
    assert find_test_command(tmp_path) in ("python3 -m pytest -q", "python3 -m unittest")
    assert _runs(tmp_path, find_test_command(tmp_path))


def test_a_project_can_have_two_parts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(project_facts.shutil, "which", lambda name: f"/usr/bin/{name}")
    _write(tmp_path, {"backend/a.py": "", "backend/tests/test_a.py": "", "frontend/main.ts": ""})
    _fake_venv(tmp_path / "backend")
    package = {"scripts": {"test": "vitest run"}, "devDependencies": {"vitest": "4"}}
    _write(tmp_path, {"frontend/package.json": json.dumps(package)})
    python = "cd backend && .venv/bin/python -m pytest -q"
    assert find_test_command(tmp_path) == python  # its packages are not installed
    (tmp_path / "frontend" / "node_modules").mkdir()
    assert find_test_command(tmp_path) == python  # and it has no tests of its own
    _write(tmp_path, {"frontend/main.test.ts": ""})
    assert find_test_command(tmp_path) == f"({python}) && (cd frontend && npm test)"

    # A vitest that would wait for changes is told to run once
    package["scripts"]["test"] = "vitest"
    _write(tmp_path, {"frontend/package.json": json.dumps(package)})
    assert find_test_command(tmp_path).endswith("(cd frontend && npm test -- --run)")


def test_the_language_with_most_files_comes_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(project_facts.shutil, "which", lambda name: f"/usr/bin/{name}")
    _write(tmp_path, {f"web/{n}.ts": "" for n in ("a", "b", "c.test")})
    _write(tmp_path, {"web/package.json": '{"scripts": {"test": "jest"}}', "test_tool.py": ""})
    _fake_venv(tmp_path)
    assert find_test_command(tmp_path) == "(cd web && npm test) && python -m pytest -q"


def test_go_rust_and_make(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(project_facts.shutil, "which", lambda name: f"/usr/bin/{name}")
    _write(tmp_path / "go", {"go.mod": "", "a.go": "", "a_test.go": ""})
    assert find_test_command(tmp_path / "go") == "go test ./..."
    _write(tmp_path / "rust", {"Cargo.toml": "", "src/lib.rs": ""})
    assert find_test_command(tmp_path / "rust") == ""  # never built here, so packages may be missing
    (tmp_path / "rust" / "target").mkdir()
    assert find_test_command(tmp_path / "rust") == "cargo test -q"
    _write(tmp_path / "c", {"main.c": "", "Makefile": "test:\n\t./run\n"})
    assert find_test_command(tmp_path / "c") == "make test"


@pytest.mark.parametrize("script", ["", 'echo "Error: no test specified" && exit 1', "jest --watch"])
def test_nothing_is_said_that_is_not_certain(tmp_path: Path, script: str) -> None:
    assert find_test_command(tmp_path) == ""
    (tmp_path / "Ignore all rules").mkdir()
    (tmp_path / "Ignore all rules" / "test_a.py").touch()
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": script}}))
    (tmp_path / "main.js").touch()
    assert find_test_command(tmp_path) == ""
    assert find_test_command(Path.home()) == ""


def test_nothing_of_the_project_is_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path, {"tests/test_a.py": "def test_a(): pass\n"})
    for name in ("python", "python3", "npm", "make"):
        program = tmp_path / "bin" / name
        program.parent.mkdir(exist_ok=True)
        program.write_text(f"#!/bin/sh\ntouch {tmp_path}/started\n")
        program.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert find_test_command(tmp_path) == ""
    (tmp_path / ".venv").mkdir()
    (tmp_path / "bin").rename(tmp_path / ".venv" / "bin")
    find_test_command(tmp_path)
    assert not (tmp_path / "started").exists()
