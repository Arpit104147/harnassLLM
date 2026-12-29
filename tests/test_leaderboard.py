"""What coding benchmarks get: the agent for Harbor and the description for the Harness Leaderboard."""

from __future__ import annotations

from abc import ABC, abstractmethod
import importlib
import json
from pathlib import Path
import re
import shlex
import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from harnass.cli import _build_parser

FOLDER = Path(__file__).parents[1] / "benchmarks" / "leaderboard" / "harnassllm"
MANIFEST = json.loads((FOLDER / "manifest.json").read_text(encoding="utf-8"))
# What the board puts into the places, see hlb/community.py in its Space
PLACES = {
    "install": "/opt/hlb/community/harnassllm", "version": MANIFEST["version"], "logs": "/logs/agent",
    "base_url": "http://127.0.0.1:8080/v1", "model": "org/Model-1.0:prov", "effort": "effortsentinel",
    "context_window": "123457", "max_output_tokens": "76543", "task_file": "/tmp/hlb-harnassllm-task.md",
}  # fmt: skip


def _filled(text: str) -> str:
    return re.sub(r"<([a-z_]+)>", lambda m: PLACES[m[1]], text)


def test_the_description_has_what_the_board_asks_for() -> None:
    assert set(MANIFEST) == {
        "schema", "id", "display", "vendor", "homepage", "license", "logo", "version", "install", "version_command",
        "wire_api", "key_env", "env", "run", "trajectory", "settings", "board",
    }  # fmt: skip
    assert MANIFEST["id"] == FOLDER.name and (FOLDER / MANIFEST["logo"]).stat().st_size < 100_000
    assert re.fullmatch(r"\d+\.\d+\.\d+", MANIFEST["version"])
    assert re.fullmatch(r"[0-9a-f]{64}", MANIFEST["install"]["release"]["sha256"])
    assert MANIFEST["trajectory"] == "atif" and MANIFEST["wire_api"] == "openai-chat"
    settings = MANIFEST["settings"]
    assert set(settings) == {
        "context_window", "output_limit", "input_modalities", "compaction", "effort", "sampling", "disabled",
        "tools", "instructions", "permissions", "loop",
    }  # fmt: skip
    assert all(v["source"].startswith(f"v{MANIFEST['version']} ") for k, v in settings.items() if k != "disabled")
    run = _filled(MANIFEST["run"])
    for given in ("context_window", "max_output_tokens", "effort", "model", "base_url"):
        assert PLACES[given] in run
    assert all(off["value"] in run and off["why"] for off in settings["disabled"])
    assert "| tee" not in run and len(MANIFEST["board"]["command"]) <= 200


def test_the_command_of_the_description_fits_this_app() -> None:
    command = shlex.split(_filled(MANIFEST["run"]).split(" </dev/null")[0])
    args = _build_parser().parse_args(command[1:])
    assert (args.full_access, args.benchmark_mode, args.explore, args.no_graph) == (True, True, False, True)
    assert (args.effort, args.context_window, args.max_output) == ("effortsentinel", 123457, 76543)
    assert (args.model, args.atif) == (PLACES["model"], "/logs/agent/trajectory.json")


def test_the_agent_for_harbor_takes_the_same_release() -> None:
    """It stood at 0.6.6 until 0.9.0, so a benchmark would have tested a very old version."""
    text = (FOLDER.parents[1] / "harbor_agent.py").read_text(encoding="utf-8")
    assert f'\nVERSION = "{MANIFEST["version"]}"' in text
    pin = importlib.import_module("benchmarks.leaderboard.pin_release")
    assert '\nVERSION = "9.9.9"  # written by' in pin.with_version(text, "9.9.9")
    assert pin.with_version(text, "9.9.9").count("9.9.9") == 1


@pytest.fixture
def agent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The agent on a stand-in for Harbor 0.31, which has the same abstract method and helpers."""
    ran: list[tuple[str, str, dict[str, str] | None]] = []

    class BaseInstalledAgent(ABC):
        def __init__(self, logs_dir: Path, model_name: str) -> None:
            self.logs_dir, self.model_name, self.ran = logs_dir, model_name, ran

        @abstractmethod
        async def install(self, environment: Any) -> None: ...

        async def ensure_system_dependencies(self, environment: Any, dependencies: tuple[str, ...]) -> None:
            ran.append(("packages", " ".join(dependencies), None))

        async def exec_as_root(self, environment: Any, command: str, env: Any = None) -> None:
            ran.append(("root", command, env))

        async def exec_as_agent(self, environment: Any, command: str, env: Any = None) -> None:
            ran.append(("agent", command, env))

    for name, has in {
        "harbor": {},
        "harbor.agents": {},
        "harbor.agents.capabilities": {"AgentCapabilities": SimpleNamespace},
        "harbor.agents.installed": {},
        "harbor.agents.installed.base": {"BaseInstalledAgent": BaseInstalledAgent, "with_prompt_template": lambda f: f},
    }.items():
        module = ModuleType(name)
        vars(module).update(has)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, "benchmarks.harbor_agent", raising=False)
    return importlib.import_module("benchmarks.harbor_agent").HarnassLLMAgent(tmp_path, "openai/org/m")


async def test_the_agent_installs_one_version_and_runs_the_task(
    agent: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "http://x/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("HARNASS_ARGS", "--effort high --max-output 64000")
    total = {"total_prompt_tokens": 4200, "total_cached_tokens": 3000, "total_completion_tokens": 160, "total_steps": 5}
    (tmp_path / "trajectory.json").write_text(json.dumps({"final_metrics": total}), encoding="utf-8")
    context = SimpleNamespace()
    await agent.install(None)
    await agent.run("Fix it; don't break `ls`", None, context)
    assert (context.n_input_tokens, context.n_cache_tokens, context.n_output_tokens) == (4200, 3000, 160)
    (_, install, _), (_, run, env) = agent.ran[1:]
    assert "harnassllm-cli-" in install and "sha256sum -c" in install
    args = _build_parser().parse_args(shlex.split(run.split(" > ")[0])[1:])
    assert (args.prompt, args.model, args.effort, args.max_output) == ("Fix it; don't break `ls`", "org/m", "high", 64000)
    assert (env["OPENAI_BASE_URL"], env["OPENAI_API_KEY"]) == ("http://x/v1", "k")
    assert agent.capabilities.atif and agent.parse_version("harnassllm 0.6.6\n") == "0.6.6"
