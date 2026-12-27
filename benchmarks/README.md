# Running harnassLLM on Harbor & Hugging Face Harness Leaderboard

This directory contains the headless [Harbor](https://github.com/harbor-framework/harbor) adapter for evaluating **harnassLLM** inside isolated Linux Docker containers (e.g., **Terminal-Bench 2.1** and **DeepSWE v1.1**).

## Files

- `install_harnass.sh.j2` — installs `harnassLLM` headlessly via `uv` inside a minimal Ubuntu/Debian container (no X11, GTK, Tauri, or desktop libraries required).
- `harbor_agent.py` — `HarnassLLMAgent(BaseInstalledAgent)` wrapper that runs `harnassllm run --full-access --benchmark-mode`, captures `trajectory.json`, emits ATIF-compatible `trajectory.atif.jsonl`, and populates Harbor `AgentContext` token/metadata metrics.

## Environment Variables

| Variable | Purpose |
| --- | --- |
| `OPENAI_BASE_URL` | OpenAI-compatible inference server URL (trailing `/v1` optional) |
| `OPENAI_API_KEY` | Bearer API key for the inference server |
| `OPENAI_MODEL` | Default model ID when `--model` is omitted |
| `HARNASS_CONFIG_DIR` | Isolated config/DB directory (adapter defaults to `/tmp/harnass-config`) |
| `HARNASS_BENCHMARK_MODE` | Set to `1` to enable benchmark overrides automatically |
| `HARNASS_NO_GRAPH` | Set to `1` to disable the 10s-bounded AST `map` startup index |
| `HARNASS_REPO_URL` / `HARNASS_REF` | Override git URL / branch/tag installed inside containers |

## What `--benchmark-mode` Changes (Normal Desktop Defaults Untouched)

| Setting | Normal Desktop Mode | `--benchmark-mode` / `HARNASS_BENCHMARK_MODE=1` |
| --- | --- | --- |
| Max steps per task | `60` | `150` (still overridable with `--max-steps`) |
| Long-chat compaction threshold | `10,000` tokens | `40,000` tokens (still capped at 75% of model context length and overridable with `--soft-token-cap`) |
| `AnswerTests` (baseline → retest → 1 fix pass) | Off (opt-in in Settings) | **On** (180s timeout; cold `cargo test` allowed; override with `--no-test-after-answer`) |
| `verify_after_edit` nudge (when no test suite ran) | On | On (override with `--no-verify-after-edit`) |
| Read-only `explore` sub-agent | On (6 steps) | On (8 steps; override with `--no-explore`) |
| AST `map` startup index | On (auto-indexed) | On (10s cap + cleaned up after run; override with `--no-graph` / `HARNASS_NO_GRAPH=1`) |
| Large overwrite guardrail (`edit` with empty `old`) | Hard block every time | One-time soft warning per file; retrying that file proceeds |

## Local 5-Task Smoke Test

1. Install Harbor:
   ```bash
   pip install harbor
   ```
2. Export your OpenAI-compatible endpoint and model:
   ```bash
   export OPENAI_BASE_URL="http://127.0.0.1:8000/v1"
   export OPENAI_API_KEY="sk-..."
   export HARNASS_REF="v0.6.4"
   ```
3. Run 5 tasks headlessly:
   ```bash
   harbor run \
     --agent-import-path benchmarks.harbor_agent:HarnassLLMAgent \
     --model "openai/<model-name>" \
     --dataset terminal-bench/terminal-bench-2.1 \
     --n-tasks 5 \
     --n-concurrent 1
   ```
4. Inspect each trial's `logs/agent/trajectory.json`, `logs/agent/trajectory.atif.jsonl`, and `logs/agent/stdout.log`.

## Direct Headless CLI Usage (Without Harbor)

```bash
harnassllm run \
  --workspace /path/to/repo \
  --full-access \
  --benchmark-mode \
  --model "<model-name>" \
  --prompt-file /path/to/instruction.md \
  --trajectory-out /tmp/trajectory.json
```

Exit codes: `0` on clean completion, `1` on error/missing model or prompt, `2` on abort (`SIGINT`/`SIGTERM`).
