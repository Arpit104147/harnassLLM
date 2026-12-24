"""The text for reporting a problem: enough to find the cause, and nothing private."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from harnass import __version__
from harnass.config import HarnessConfig
from harnass.runtime.manager import EngineManager
from harnass.runtime.problem_report import LastErrors
from harnass.server import create_app


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HarnessConfig:
    home = tmp_path / "home" / "maria"
    home.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    return HarnessConfig(workspace_root=home, global_config_dir=home / "data", custom_api_key="sk-very-secret-key")


def ask(config: HarnessConfig, *in_window: str, before=lambda: None) -> tuple[str, str]:
    with TestClient(create_app(config)) as client:
        before()
        answer = client.post("/app/report", json={"in_window": in_window}).json()
    return answer["text"], answer["system"]


def test_it_describes_the_computer_and_the_engine(config: HarnessConfig) -> None:
    text, system = ask(config, "12:00:00 The app: TypeError: x is undefined")
    assert text.startswith(f"harnassLLM {__version__}, from its source code\nSystem: ")
    for start in ("Processor: ", "Memory: ", "Graphics: ", "Engine: ", "Loaded model: none (empty)"):
        assert f"\n{start}" in text
    assert text.endswith("\n\nErrors in the window:\n12:00:00 The app: TypeError: x is undefined")
    assert " GB memory, " in system and "\n" not in system


def test_errors_of_the_app_are_kept_but_no_names_and_keys(config: HarnessConfig) -> None:
    home = Path.home()
    log = config.global_config_dir / "runtime" / "engine.log"
    log.parent.mkdir(parents=True)
    log.write_text(f"loading {home}/models/a.gguf\nand /media/maria/disk/b.gguf\nmaria-7b is a model\n" + "x" * 900)

    def fail() -> None:
        logging.getLogger("harnass.tests").warning("not worth a line")
        try:
            (home / "missing.txt").read_text()
        except OSError:
            logging.getLogger("harnass.tests").exception("Could not read with sk-very-secret-key")
        logging.getLogger("uvicorn.error").error("Authorization: Bearer abcdef1234567890")

    text, _ = ask(config, before=fail)
    assert "Errors of the app:\n" in text and "FileNotFoundError" in text and "~/missing.txt" in text
    assert "loading ~/models/a.gguf\nand /media/(you)/disk/b.gguf\nmaria-7b is a model" in text
    assert "Could not read with (key)" in text and "Bearer (key)" in text
    for private in (str(home), "sk-very", "abcdef1234567890", "not worth a line", "x" * 301):
        assert private not in text


def test_an_engine_that_writes_down_everything_is_left_out(
    config: HarnessConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = config.global_config_dir / "runtime" / "engine.log"
    log.parent.mkdir(parents=True)
    log.write_text("prompt: my secret diary")
    monkeypatch.setattr(EngineManager, "process", SimpleNamespace(arguments=["-c", "4096", "--verbose"], pid=None))
    monkeypatch.setattr(EngineManager, "close", lambda self: self.model_downloads.close())
    text, _ = ask(config)
    assert "diary" not in text and "(left out" in text


def test_only_the_end_of_a_long_error_is_kept_and_listening_ends() -> None:
    errors = LastErrors()
    errors.listen()
    logger = logging.getLogger("harnass.tests")
    logger.error("\n".join(f"line {n}" for n in range(60)))
    for n in range(20):
        logger.error("error %s", n)
    errors.close()
    logger.error("after the end")
    kept = "\n".join(errors.kept)
    assert "error 19" in kept and "error 11" not in kept and "after the end" not in kept
    errors.listen()
    logger.error("\n".join(f"line {n}" for n in range(60)))
    errors.close()
    assert "line 0" in errors.kept[-1] and "line 59" in errors.kept[-1] and "line 30" not in errors.kept[-1]
