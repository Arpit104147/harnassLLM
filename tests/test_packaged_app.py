"""Tests for what an installed app needs, where no separate Python exists."""

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import harnass
from harnass import __main__ as program
from harnass import build_map
from harnass.tools import documents


_SERVE = [
    sys.executable, "-m", "harnass", "serve", "--port", "0", "--auth-token", "x", "--print-ready-json",
    "--stop-with-app",
]  # fmt: skip


def _is_alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def _gone_within(pid: int, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not _is_alive(pid):
            return True
        time.sleep(0.05)
    return False


def test_an_installed_app_builds_the_code_map_with_its_own_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = {"incremental": True, "force": False}
    assert build_map.command(tmp_path, **options)[:3] == [sys.executable, "-m", "harnass"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert build_map.command(tmp_path, **options) == [sys.executable, "build-map", str(tmp_path), "--incremental"]


def test_an_installed_app_reads_documents_with_its_own_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert documents.command(tmp_path, "pdf")[:3] == [sys.executable, "-m", "harnass"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert documents.command(tmp_path, "pdf") == [sys.executable, "read-document", "pdf", str(tmp_path)]


def test_the_program_builds_a_code_map(tmp_path: Path) -> None:
    (tmp_path / "shop.py").write_text("def total(prices):\n    return sum(prices)\n")
    done = subprocess.run(build_map.command(tmp_path, incremental=False, force=True), capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert "total" in (tmp_path / "graphify-out" / "graph.json").read_text()


@pytest.mark.parametrize(("before", "after"), [("/opt/own", "/opt/own"), (None, None)])
def test_other_programs_get_the_library_path_from_before(
    monkeypatch: pytest.MonkeyPatch, before: str | None, after: str | None
) -> None:
    monkeypatch.setenv("LD_LIBRARY_PATH", "/usr/lib/harnassLLM/backend/_internal")
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    if before:
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", before)
    program.give_back_library_path()
    assert os.environ.get("LD_LIBRARY_PATH") == after and "LD_LIBRARY_PATH_ORIG" not in os.environ


def test_the_backend_ends_when_the_app_crashes(tmp_path: Path) -> None:
    app = subprocess.Popen(
        [
            sys.executable, "-c",
            "import subprocess, sys, time\n"
            "backend = subprocess.Popen(sys.argv[1:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)\n"
            "print(backend.stdout.readline().strip(), flush=True)\n"
            "print(backend.pid, flush=True)\n"
            "time.sleep(60)",
            *_SERVE, "--workspace", str(tmp_path),
        ],
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "HOME": str(tmp_path), "HARNASS_CONFIG_DIR": str(tmp_path / "settings")},
    )  # fmt: skip
    assert app.stdout is not None
    assert json.loads(app.stdout.readline())["event"] == "harnassllm_ready"
    backend = int(app.stdout.readline())
    try:
        time.sleep(0.5)
        assert _is_alive(backend), "it must not stop while the app is there"
        app.send_signal(signal.SIGKILL)
        app.wait()
        assert _gone_within(backend, 10)
    finally:
        if _is_alive(backend):
            os.kill(backend, signal.SIGKILL)


def test_the_version_is_the_same_everywhere() -> None:
    root = Path(__file__).parents[1]
    frontend = root / "frontend"

    def named(file: Path, name: str) -> str:
        return re.search(rf'name = "{name}"\nversion = "([^"]+)"', file.read_text())[1]  # type: ignore[index]

    npm_lock = json.loads((frontend / "package-lock.json").read_text())
    found = {
        "pyproject.toml": named(root / "pyproject.toml", "harnassllm"),
        "uv.lock": named(root / "uv.lock", "harnassllm"),
        "Cargo.toml": named(frontend / "src-tauri" / "Cargo.toml", "harnassllm-desktop"),
        "Cargo.lock": named(frontend / "src-tauri" / "Cargo.lock", "harnassllm-desktop"),
        "tauri.conf.json": json.loads((frontend / "src-tauri" / "tauri.conf.json").read_text())["version"],
        "package.json": json.loads((frontend / "package.json").read_text())["version"],
        "package-lock.json": npm_lock["version"],
        "package-lock.json, the app itself": npm_lock["packages"][""]["version"],
    }
    assert found == dict.fromkeys(found, harnass.__version__)

    # Whoever copies a command from the README needs the name of a file that exists
    texts = "".join((root / name).read_text(encoding="utf-8") for name in ("README.md", "SECURITY.md"))
    named = re.findall(r"harnassLLM_(\d+\.\d+\.\d+)_", texts)
    assert len(named) == 4 and set(named) == {harnass.__version__}
