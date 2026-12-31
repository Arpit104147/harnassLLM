"""What a headless run says about itself: how it ended, what the project's tests said, and how many tokens it used."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
from pathlib import Path
import sys
from typing import Any
from unittest.mock import patch

import pytest

from harnass import cli
from harnass.config import HarnessConfig, ProviderType
from harnass.models import LoadedModelInfo
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk

CALC = "def add(a, b):\n    return a + b\n"
TESTS = "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"


def edit(path: str, new: str, old: str = "") -> tuple[str, dict[str, str]]:
    return "edit", {"path": path, "old": old, "new": new}


BREAK, REPAIR = edit("calc.py", "a - b", "a + b"), edit("calc.py", "a + b", "a - b")


class Script(BaseProviderAdapter):
    """Plays back answers: a call of a tool, or a text. Call number n reads n * 100 tokens and writes 10."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.calls = 0

    async def list_models(self) -> list[LoadedModelInfo]:
        return [LoadedModelInfo(model_id="demo", provider=ProviderType.OPENAI_COMPAT, context_length=32_768)]

    async def health_check(self) -> bool:
        return True

    async def stream_chat(
        self, request: ProviderRequest, cancel_event: asyncio.Event | None = None
    ) -> AsyncIterator[ProviderStreamChunk]:
        self.calls += 1
        answer = self.answers.pop(0) if self.answers else "Done."
        said: dict[str, Any] = {"content_delta": answer}
        if not isinstance(answer, str):
            call = {"name": answer[0], "arguments": json.dumps(answer[1])}
            said = {"tool_call_deltas": [{"index": 0, "id": f"c{self.calls}", "function": call}]}
        yield ProviderStreamChunk(
            **said, prompt_tokens=100 * self.calls, cached_tokens=60 if self.calls > 1 else None, completion_tokens=10,
            finish_reason="stop" if isinstance(answer, str) else "tool_calls",
        )  # fmt: skip


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "calc.py").write_text(CALC, encoding="utf-8")
    (tmp_path / "shop" / "test_calc.py").write_text(TESTS, encoding="utf-8")
    return tmp_path


async def run(project: Path, script: Script, *flags: str) -> tuple[int, dict[str, Any], dict[str, Any]]:
    """Return how it ended, and what stands in its two files."""
    steps, atif = project / "steps.json", project / "atif.json"
    args = cli._build_parser().parse_args([
        "run", "--workspace", str(project / "shop"), "--prompt", "Change it", "--full-access", "--no-graph", "--model", "demo",
        "--base-url", "http://127.0.0.1:8000/v1", "--trajectory-out", str(steps), "--atif", str(atif), "--quiet", *flags,
    ])  # fmt: skip
    config = HarnessConfig(workspace_root=project / "shop", global_config_dir=project / "settings")
    with patch("harnass.cli.create_provider_adapter", return_value=script):
        code = await cli._cmd_run(args, config)
    return code, json.loads(steps.read_text(encoding="utf-8")), json.loads(atif.read_text(encoding="utf-8"))


async def test_both_files_count_every_token(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # As with a model at a service: its explore makes calls of its own, which count as well
    monkeypatch.setattr("harnass.engine.explore.explores_with_model", lambda *_: True)
    monkeypatch.setattr("harnass.tools.registry.may_use_llm_agents", lambda *_: (True, ""))  # Multi-Agent Mode on
    script = Script(("explore", {"question": "Where is add?"}), "calc.py:1 has it.", edit("notes.txt", "hello\n"), "Done.")
    code, steps, atif = await run(project, script)
    assert (code, steps["status"], script.calls) == (0, "completed", 4)
    # 100 + 200 of the search helper + 300 + 400
    assert (steps["prompt_tokens"], steps["cached_tokens"], steps["completion_tokens"]) == (1_000, 180, 40)
    assert (steps["largest_prompt_tokens"], steps["explore_prompt_tokens"], steps["explore_calls"]) == (400, 200, 1)
    total = atif["final_metrics"]
    assert (total["total_prompt_tokens"], total["total_cached_tokens"], total["total_completion_tokens"]) == (1_000, 180, 40)
    assert set(total["extra"].pop("harnassllm")) >= {"context_compressions", "verification", "agents"}  # 0.9.4
    assert total["extra"] == {
        "largest_prompt_tokens": 400, "explore_prompt_tokens": 200, "explore_cached_tokens": 60, "explore_completion_tokens": 10,
    }  # fmt: skip
    # Harbor refuses names that it does not know
    assert set(total) == {"total_prompt_tokens", "total_cached_tokens", "total_completion_tokens", "total_steps", "extra"}
    assert [s["metrics"].get("cached_tokens") for s in atif["steps"] if "metrics" in s] == [None, 60, 60]


@pytest.mark.parametrize(("flags", "code"), [((), 3), (("--benchmark-mode",), 0)])
async def test_a_run_that_the_app_stopped_is_not_finished(project: Path, flags: tuple[str, ...], code: int) -> None:
    script = Script(edit("notes.txt", "one\n"), "Done.")
    ended, steps, _ = await run(project, script, "--max-steps", "1", "--no-test-after-answer", *flags)
    assert (steps["status"], steps["stopped_by"], steps["tests"]) == ("stopped:max_steps_per_turn", "max_steps_per_turn", None)
    # A benchmark judges the work itself, and would take a 3 for a crash
    assert (ended, steps["exit_code"]) == (code, code)


@pytest.mark.parametrize(
    ("answers", "flags", "ended"),
    [
        ((BREAK, "Done.", "It is fine as it is."), (), (3, "tests_failed", "failed", 2)),
        ((BREAK, "Done.", "It is fine as it is."), ("--benchmark-mode",), (0, "tests_failed", "failed", 2)),
        ((BREAK, "Done.", REPAIR, "Repaired."), (), (0, "completed", "passed", 2)),
        ((edit("test_calc.py", "# later\n", TESTS), "Done.", "They are gone."), (), (3, "tests_failed", "not_checked", 2)),
    ],
)  # fmt: skip
async def test_it_says_what_the_tests_said(
    project: Path, monkeypatch: pytest.MonkeyPatch, answers: tuple[Any, ...], flags: tuple[str, ...], ended: tuple[Any, ...]
) -> None:
    monkeypatch.setattr("harnass.engine.answer_tests.find_test_command", lambda *_, **__: f"{sys.executable} -m pytest -q")
    code, steps, _ = await run(project, Script(*answers), "--test-after-answer", "--no-verify-after-edit", *flags)
    assert (code, steps["status"], steps["tests"], steps["test_checks"]) == ended


def test_the_help_names_the_real_limits(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli._build_parser().parse_args(["run", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "up to 1,000 steps" in text and "from 40,000 tokens on" in text
    assert "with 3 when the work is not finished" in text
