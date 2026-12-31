"""The command line explains problems in words instead of a Python traceback."""

import json
import os
import socket
import sqlite3
import subprocess
import sys
from contextlib import closing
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


def test_the_three_ways_to_shorten_by_itself_can_be_typed(tmp_path: Path) -> None:
    typed = "/rollover smart\n/rollover fast\n/rollover off\n/quit\n"
    done = _run(tmp_path, "chat", "--model", "m", "--workspace", str(tmp_path), typed=typed)
    assert done.returncode == 0, done.stderr
    assert "Rollover mode: auto, smart compress" in done.stdout and "Rollover mode: auto, fast compress" in done.stdout
    assert "Rollover mode: off" in done.stdout
    # What Smart compress costs is said here as well as in the app, and only for it
    assert done.stdout.count("extra time and compute") == done.stdout.count("API credits") == 1


def test_a_chat_starts_with_the_choice_of_the_settings(tmp_path: Path) -> None:
    """It began with "by itself" whatever was chosen, and a way left there from before went on asking the model."""
    env = _env(tmp_path)
    settings = Path(env["HARNASS_CONFIG_DIR"]) / "settings.json"
    chosen = {"rollover_mode": "off", "auto_rollover_strategy": "smart_compress"}
    settings.write_text(json.dumps({**json.loads(settings.read_text(encoding="utf-8")), **chosen}), encoding="utf-8")
    command = [sys.executable, "-m", "harnass.cli", "chat", "--model", "m", "--workspace", str(tmp_path)]
    done = subprocess.run(command, input="/quit\n", capture_output=True, text=True, env=env, cwd=tmp_path, timeout=30)
    assert done.returncode == 0, done.stderr
    with closing(sqlite3.connect(settings.with_name("sessions.db"))) as db:
        assert db.execute("SELECT rollover_mode, auto_rollover_strategy FROM sessions").fetchall() == [("off", "")]
    done = subprocess.run(command, input="/rollover auto\n/quit\n", capture_output=True, text=True, env=env, cwd=tmp_path, timeout=30)
    assert "Rollover mode: auto, archive" in done.stdout and "API credits" not in done.stdout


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


@pytest.mark.parametrize("verbose", [False, True])
def test_serve_prints_its_password_link_last(tmp_path: Path, verbose: bool) -> None:
    command = [sys.executable, "-m", "harnass.cli", "serve", "--port", "0"]
    command += ["--workspace", str(tmp_path), *(["--verbose"] if verbose else [])]
    server = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={**_env(tmp_path), "PYTHONUNBUFFERED": "1"},
    )
    try:
        assert server.stdout is not None
        lines: list[str] = []
        while not lines or "#token=" not in lines[-1]:
            lines.append(server.stdout.readline())
            assert lines[-1], lines
        base = next(line for line in lines if "is running on" in line).split()[-1]
        token = lines[-1].split("#token=")[1].split("&")[0].strip()
        assert httpx.get(f"{base}/sessions").status_code == 401
        headers = {"Authorization": f"Bearer {token}"}
        assert httpx.get(f"{base}/sessions", headers=headers).status_code == 200
        strange = {**headers, "Host": "evil.example"}
        assert httpx.get(f"{base}/sessions", headers=strange).status_code == 403
    finally:
        server.terminate()
        after, _ = server.communicate(timeout=10)
    # Without --verbose the link stays at the bottom of the terminal
    assert ("/sessions" in after) is verbose, after
    assert verbose or not after.strip(), after


def test_a_used_port_is_explained(tmp_path: Path) -> None:
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        done = _run(tmp_path, "serve", "--no-auth", "--port", str(port), "--workspace", str(tmp_path))
    assert done.returncode == 1 and "Traceback" not in done.stderr
    assert f"127.0.0.1:{port} cannot be used" in done.stderr and "--port" in done.stderr


def test_a_prompt_in_the_letters_of_windows(tmp_path: Path) -> None:
    """The first words of a run came to a traceback. Now it only fails because no server answers."""
    prompt = tmp_path / "task.txt"
    prompt.write_bytes("Réponds en français".encode("cp1252"))
    for args in (("--prompt-file", str(prompt)), ("--prompt", "-")):
        done = subprocess.run(
            [sys.executable, "-m", "harnass.cli", "run", "--model", "m", *args, "--workspace", str(tmp_path)],
            input=prompt.read_bytes(), capture_output=True, env=_env(tmp_path), cwd=tmp_path, timeout=60, check=False,
        )
        assert b"UnicodeDecodeError" not in done.stderr, done.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="a closed pipe is something else there")
def test_a_reader_that_goes_away(tmp_path: Path) -> None:
    done = subprocess.run(
        f"{sys.executable} -m harnass.cli --version | true; exit ${{PIPESTATUS[0]}}",
        shell=True, executable="/bin/bash", capture_output=True, text=True, env=_env(tmp_path), cwd=tmp_path, timeout=60, check=False,
    )
    assert "Traceback" not in done.stderr and "BrokenPipe" not in done.stderr
