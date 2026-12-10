# harnassLLM — Low-Overhead Local LLM Harness

A lightweight, high-accuracy local coding & research harness optimized for 26B–36B MoE models on laptop iGPUs (`~250 tok/s` prefill, `5–6 tok/s` generation), built for LM Studio and Unsloth Studio on Ubuntu Linux.

## Implemented Capabilities (Phases 1–3)

- **Core Daemon & Engine (`Phase 1`)**: FastAPI streaming daemon + CLI supporting LM Studio (`/api/v1/models`, `/v1/messages`, `/v1/chat/completions`) and Unsloth Studio across 5 local MoE dialects (`inkling-2-mini`, `ornith-1.5-35b-a3b`, `qwen4-35b-a3b`, `k2-horizon-mova-36b-a4b`, `gemma-4-26b-a4b-qat`), strictly KV-stable Slots 0–1, per-step `WORKLOG.md`/`HANDOFF.md`, secret scrubbing, mistake reflection, and 2-strike doom-loop breaking.
- **Permissions, FS & Isolated PTY (`Phase 2`)**: SQLite `PermissionManager`, deterministic 3-mode terminal isolation (`basic` / `advanced` / `bypass` with non-bypassable catastrophic guardrails), Hashline (`line:hash|`) file tools with Read-Before-Edit + pre-commit AST/syntax validation + per-step shadow undo snapshots, and isolated Linux PTY runner offloading large logs to `.harness/scratch/`.
- **Graphify AST & User-Gated Web (`Phase 3`)**: Zero-token local Tree-sitter AST indexing via `graphifyy` (`graph_query` tool with workspace/file-count safety guards) and explicit user-toggled `web` search/fetch (`ddgs` + `trafilatura` capped Markdown reader with scratch URL caching).

## Quickstart

```bash
uv sync --extra dev
.venv/bin/pytest -v
.venv/bin/harnassllm --help
```
