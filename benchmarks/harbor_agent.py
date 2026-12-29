"""Runs harnassLLM on the tasks of Harbor (https://github.com/harbor-framework/harbor), version 0.31 or newer.

    harbor run --agent-import-path benchmarks.harbor_agent:HarnassLLMAgent \\
      --model openai/<model> --dataset terminal-bench/terminal-bench-2-1 --n-tasks 5

The model's server comes from OPENAI_BASE_URL and OPENAI_API_KEY. HARNASS_VERSION picks another release,
and HARNASS_ARGS adds options such as "--effort high --context-window 200000 --max-output 64000".
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
from typing import Any

from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template

VERSION = "0.9.1"  # written by leaderboard/pin_release.py after each release
FOLDER = "/opt/harnassllm"
PROGRAM = f"{FOLDER}/harnassllm/harnassllm"
LOGS = "/logs/agent"


def install_command(version: str) -> str:
    """Fetch one released version of the command line. It brings its own Python."""
    release = f"https://github.com/Arpit104147/harnassLLM/releases/download/v{version}"
    archive = f"harnassllm-cli-{version}-linux-x86_64.tar.gz"
    return (
        f"mkdir -p {FOLDER} && cd /tmp && curl -fsSLO --retry 3 {release}/{archive} "
        f"&& curl -fsSLO --retry 3 {release}/SHA256SUMS.txt && grep ' {archive}$' SHA256SUMS.txt | sha256sum -c - "
        f"&& tar -xzf {archive} -C {FOLDER} && rm {archive} && chmod -R a+rX {FOLDER} && {PROGRAM} --version"
    )


def run_command(task: str, model: str, more: str = "") -> str:
    """Return the command for one task. A task's own time limit ends it with a signal, which it survives long enough."""
    name = model.split("/", 1)[1] if model.startswith("openai/") else model
    options = ["--full-access", "--benchmark-mode", "--no-graph", "--model", name, *shlex.split(more)]
    options += ["--atif", f"{LOGS}/trajectory.json", "--prompt", task]
    return f"{shlex.join([PROGRAM, 'run', *options])} > {LOGS}/harnassllm.txt 2>&1"


class HarnassLLMAgent(BaseInstalledAgent):
    """Installs the packed command line in the container and starts it once for the task."""

    capabilities = AgentCapabilities(atif=True)

    @staticmethod
    def name() -> str:
        return "harnassllm"

    def get_version_command(self) -> str:
        return f"{PROGRAM} --version"

    def parse_version(self, stdout: str) -> str:
        return stdout.split()[-1]

    async def install(self, environment: Any) -> None:
        await self.ensure_system_dependencies(environment, ("curl", "tar", "coreutils"))
        version = os.environ.get("HARNASS_VERSION", "") or VERSION
        await self.exec_as_root(environment, command=install_command(version))

    @with_prompt_template
    async def run(self, instruction: str, environment: Any, context: Any) -> None:
        env = {k: os.environ[k] for k in ("OPENAI_BASE_URL", "OPENAI_API_KEY") if os.environ.get(k)}
        env["HARNASS_CONFIG_DIR"] = "/tmp/harnassllm"
        command = run_command(instruction, self.model_name or "", os.environ.get("HARNASS_ARGS", ""))
        try:
            await self.exec_as_agent(environment, command=command, env=env)
        finally:
            self.populate_context_post_run(context)

    def populate_context_post_run(self, context: Any) -> None:
        """Take the tokens from the file with the steps, if the run got far enough to write it."""
        steps = Path(self.logs_dir) / "trajectory.json"
        if steps.is_file():
            total = json.loads(steps.read_text(encoding="utf-8"))["final_metrics"]
            context.n_input_tokens = total["total_prompt_tokens"]
            context.n_cache_tokens = total.get("total_cached_tokens")
            context.n_output_tokens = total["total_completion_tokens"]
