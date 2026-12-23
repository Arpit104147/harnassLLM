"""The command line explains problems in words instead of a Python traceback."""

import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest


def _env(tmp_path: Path) -> dict[str, str]:
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    # Port 9 is reserved for discarding data, so no model server answers there
    (config / "settings.json").write_text(json.dumps({"lmstudio_url": "http://127.0.0.1:9"}))
    env = {k: v for k, v in os.environ.items() if k != "HARNASS_AUTH_TOKEN"}
    return {**env, "HARNASS_CONFIG_DIR": str(config), "HOME": str(tmp_path)}


def _run(tmp_path: Path, *args: str, typed: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "harnass.cli", *args],
        input=typed,
        capture_output=True,
        text=True,
        env=_env(tmp_path),
        cwd=tmp_path,
        timeout=30,
    )


def test_a_mistyped_mode_does_not_end_the_chat(tmp_path: Path) -> None:
    typed = "/mode foo\n/rollover foo\n/mode basic\n/quit\n"
    done = _run(tmp_path, "chat", "--model", "m", "--workspace", str(tmp_path), typed=typed)
    assert done.returncode == 0, done.stderr
    assert done.stdout.count("Unknown option `foo`") == 2
    assert "basic, advanced, accept_edits, bypass" in done.stdout
    assert "Terminal mode: basic" in done.stdout


def test_a_missing_model_server_is_explained(tmp_path: Path) -> None:
    for args in (["models"], ["chat", "-m", "hi", "--workspace", str(tmp_path)]):
        done = _run(tmp_path, *args, "--provider", "lmstudio")
        assert done.returncode == 1
        assert "Traceback" not in done.stderr
        assert "Could not reach local inference server" in done.stderr


@pytest.mark.parametrize("extra", [["--host", "0.0.0.0"], ["--auth-token", "x"]])
def test_no_auth_is_only_for_this_computer(tmp_path: Path, extra: list[str]) -> None:
    done = _run(tmp_path, "serve", "--no-auth", *extra)
    assert done.returncode == 2 and "--no-auth only works" in done.stderr


def test_serve_makes_its_own_password(tmp_path: Path) -> None:
    server = subprocess.Popen(
        [sys.executable, "-m", "harnass.cli", "serve", "--port", "0", "--workspace", str(tmp_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env={**_env(tmp_path), "PYTHONUNBUFFERED": "1"},
    )
    try:
        assert server.stdout is not None
        base = server.stdout.readline().split()[-1]
        link = [server.stdout.readline() for _ in range(2)][-1]
        token = link.split("#token=")[1].split("&")[0].strip()
        assert httpx.get(f"{base}/sessions").status_code == 401
        headers = {"Authorization": f"Bearer {token}"}
        assert httpx.get(f"{base}/sessions", headers=headers).status_code == 200
        strange = {**headers, "Host": "evil.example"}
        assert httpx.get(f"{base}/sessions", headers=strange).status_code == 403
    finally:
        server.terminate()
        server.wait(timeout=10)
