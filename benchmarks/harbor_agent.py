"""Harbor (harborframework) BaseInstalledAgent adapter for harnassLLM.

Supports headless evaluation inside Linux Docker containers across Terminal-Bench 2.1,
DeepSWE v1.1, and custom Harbor task suites using ``harnassllm run --full-access --benchmark-mode``.

Usage with Harbor:
    harbor run \\
      --agent-import-path benchmarks.harbor_agent:HarnassLLMAgent \\
      --model openai/<model-name> \\
      --dataset terminal-bench/terminal-bench-2.1
"""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path
from typing import Any


DEFAULT_LOGS_DIR = "/logs/agent"
DEFAULT_CONFIG_DIR = "/tmp/harnass-config"


def build_run_command(
    instruction: str,
    *,
    model_name: str = "",
    workspace: str = "",
    logs_dir: str = DEFAULT_LOGS_DIR,
    benchmark_mode: bool = True,
    no_graph: bool = False,
    extra_args: list[str] | None = None,
) -> str:
    """Build the shell command executed inside the task container for one instruction."""
    parts = [
        "harnassllm",
        "run",
        "--full-access",
        "--trajectory-out",
        shlex.quote(f"{logs_dir}/trajectory.json"),
    ]
    if no_graph or os.environ.get("HARNASS_NO_GRAPH", "").strip().lower() in ("1", "true", "yes", "on"):
        parts.append("--no-graph")
    if benchmark_mode:
        parts.append("--benchmark-mode")
    if workspace:
        parts.extend(["--workspace", shlex.quote(workspace)])
    else:
        parts.extend(["--workspace", '"$PWD"'])
    if model_name:
        cleaned_model = model_name.split("/", 1)[1] if model_name.startswith("openai/") else model_name
        parts.extend(["--model", shlex.quote(cleaned_model)])
    if extra_args:
        parts.extend(shlex.quote(a) for a in extra_args)
    parts.extend(["--prompt", shlex.quote(instruction)])
    return " ".join(parts)


def trajectory_to_atif(trajectory: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert harnassLLM trajectory.json into ATIF-compatible JSONL step records."""
    records: list[dict[str, Any]] = [
        {
            "step_id": 0,
            "source": "user",
            "message": str(trajectory.get("prompt", "")),
            "model_name": str(trajectory.get("model", "")),
            "benchmark_mode": bool(trajectory.get("benchmark_mode", False)),
        }
    ]
    step_id = 1
    for ev in trajectory.get("events") or []:
        ev_type = ev.get("type")
        if ev_type == "tool_call":
            records.append(
                {
                    "step_id": step_id,
                    "source": "agent",
                    "tool_calls": [
                        {
                            "tool_call_id": ev.get("id", ""),
                            "function_name": ev.get("name", ""),
                            "arguments": ev.get("arguments", {}),
                        }
                    ],
                }
            )
            step_id += 1
        elif ev_type == "tool_result":
            records.append(
                {
                    "step_id": step_id,
                    "source": "observation",
                    "tool_call_id": ev.get("tool_call_id", ""),
                    "function_name": ev.get("tool_name", ""),
                    "ok": bool(ev.get("ok")),
                    "content": str(ev.get("output", "") or ev.get("error", "")),
                }
            )
            step_id += 1
        elif ev_type == "test_check":
            records.append(
                {
                    "step_id": step_id,
                    "source": "observation",
                    "event": "test_check",
                    "good": bool(ev.get("good")),
                    "content": str(ev.get("for_user", "")),
                }
            )
            step_id += 1
        elif ev_type == "verify_nudge":
            records.append(
                {
                    "step_id": step_id,
                    "source": "observation",
                    "event": "verify_nudge",
                    "files": list(ev.get("files") or []),
                }
            )
            step_id += 1

    records.append(
        {
            "step_id": step_id,
            "source": "agent",
            "message": str(trajectory.get("final_response", "")),
            "metrics": {
                "prompt_tokens": int(trajectory.get("prompt_tokens", 0) or 0),
                "completion_tokens": int(trajectory.get("completion_tokens", 0) or 0),
                "thinking_tokens": int(trajectory.get("thinking_tokens", 0) or 0),
                "steps": int(trajectory.get("steps", 0) or 0),
                "status": str(trajectory.get("status", "")),
                "exit_code": int(trajectory.get("exit_code", 1)),
            },
        }
    )
    return records


def write_atif_jsonl(trajectory_path: Path, out_path: Path) -> dict[str, Any]:
    """Read trajectory.json and write trajectory.atif.jsonl, returning the raw dict."""
    data = json.loads(trajectory_path.read_text(encoding="utf-8"))
    rows = trajectory_to_atif(data)
    out_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )
    return data


try:
    from harbor.agents.installed.base import BaseInstalledAgent, ExecInput
    from harbor.environments.base import BaseEnvironment
    from harbor.models.agent.context import AgentContext
except ImportError:
    BaseInstalledAgent = object  # type: ignore[misc,assignment]
    ExecInput = Any  # type: ignore[misc,assignment]
    BaseEnvironment = Any  # type: ignore[misc,assignment]
    AgentContext = Any  # type: ignore[misc,assignment]
    _HARBOR_AVAILABLE = False
else:
    _HARBOR_AVAILABLE = True


class HarnassLLMAgent(BaseInstalledAgent):
    """Harbor installed-agent adapter running ``harnassllm run --full-access --benchmark-mode``."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if not _HARBOR_AVAILABLE:
            raise RuntimeError(
                "harborframework (`harbor`) is not installed. Install it with `pip install harbor`."
            )
        super().__init__(*args, **kwargs)

    @staticmethod
    def name() -> str:
        return "harnassllm"

    @property
    def _install_agent_template_path(self) -> Path:
        return Path(__file__).parent / "install_harnass.sh.j2"

    @property
    def install_agent_script_path(self) -> Path:
        return Path(__file__).parent / "install_harnass.sh.j2"

    def _build_env(self) -> dict[str, str]:
        env: dict[str, str] = {
            "HARNASS_CONFIG_DIR": DEFAULT_CONFIG_DIR,
            "HARNASS_BENCHMARK_MODE": "1",
        }
        for key in (
            "OPENAI_BASE_URL",
            "OPENAI_API_KEY",
            "OPENAI_MODEL",
            "HARNASS_REPO_URL",
            "HARNASS_REF",
            "HARNASS_NO_GRAPH",
        ):
            val = os.environ.get(key, "").strip()
            if val:
                env[key] = val
        return env

    def create_run_agent_commands(self, instruction: str) -> list[ExecInput]:
        logs_dir = str(getattr(self, "environment_logs_dir", DEFAULT_LOGS_DIR))
        model_name = str(getattr(self, "model_name", "") or "")
        env = self._build_env()
        cmd = build_run_command(
            instruction,
            model_name=model_name,
            logs_dir=logs_dir,
            benchmark_mode=True,
        )
        full_cmd = (
            f"set -o pipefail; mkdir -p {shlex.quote(logs_dir)} {shlex.quote(DEFAULT_CONFIG_DIR)} "
            f"&& {cmd} 2>&1 | tee {shlex.quote(logs_dir)}/stdout.log"
        )
        return [ExecInput(command=full_cmd, env=env)]

    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        logs_dir = str(getattr(self, "environment_logs_dir", DEFAULT_LOGS_DIR))
        model_name = str(getattr(self, "model_name", "") or "")
        env = self._build_env()
        cmd = build_run_command(
            instruction,
            model_name=model_name,
            logs_dir=logs_dir,
            benchmark_mode=True,
        )
        full_cmd = (
            f"set -o pipefail; mkdir -p {shlex.quote(logs_dir)} {shlex.quote(DEFAULT_CONFIG_DIR)} "
            f"&& {cmd} 2>&1 | tee {shlex.quote(logs_dir)}/stdout.log"
        )
        await self.exec_as_agent(environment, command=full_cmd, env=env)
        self.populate_context_post_run(context)

    def populate_context_post_run(self, context: AgentContext) -> None:
        logs_dir = Path(getattr(self, "logs_dir", DEFAULT_LOGS_DIR))
        traj_path = logs_dir / "trajectory.json"
        if not traj_path.is_file():
            return
        data = write_atif_jsonl(traj_path, logs_dir / "trajectory.atif.jsonl")
        context.n_input_tokens = int(data.get("prompt_tokens", 0) or 0)
        context.n_output_tokens = int(data.get("completion_tokens", 0) or 0)
        context.metadata = {
            "harness": "harnassllm",
            "status": data.get("status"),
            "stopped_by": data.get("stopped_by"),
            "steps": data.get("steps"),
            "exit_code": data.get("exit_code"),
            "benchmark_mode": data.get("benchmark_mode"),
            "thinking_tokens": data.get("thinking_tokens", 0),
            "test_checks": data.get("test_checks", 0),
            "verify_nudges": data.get("verify_nudges", 0),
            "explore_calls": data.get("explore_calls", 0),
            "explore_prompt_tokens": data.get("explore_prompt_tokens", 0),
            "explore_completion_tokens": data.get("explore_completion_tokens", 0),
        }
