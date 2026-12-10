# harnassLLM — Low-Overhead Local LLM Harness

A lightweight, high-accuracy local coding & research harness optimized for 26B–36B MoE models on laptop iGPUs (`~250 tok/s` prefill, `5–6 tok/s` generation), built for LM Studio and Unsloth Studio on Ubuntu Linux.

## Implemented Architecture (Phases 1–6)

- **Core Daemon & Engine (`Phase 1`)**: FastAPI streaming daemon + CLI supporting LM Studio (`/api/v1/models`, `/v1/messages`, `/v1/chat/completions`) and Unsloth Studio across 5 local MoE dialects (`unsloth/inkling-2-mini`, `ornith-ai/ornith-1.5-35b-a3b`, `qwen/qwen4-35b-a3b`, `IFM/k2-horizon-mova-36b-a4b`, `google/gemma-4-26b-a4b-qat`), strictly KV-stable Slots 0–1, per-step `WORKLOG.md`/`HANDOFF.md`, secret scrubbing, mistake reflection, and 2-strike doom-loop breaking.
- **Permissions, FS & Isolated PTY (`Phase 2`)**: SQLite `PermissionManager`, deterministic 3-mode terminal isolation (`basic` / `advanced` / `bypass` with non-bypassable catastrophic guardrails), Hashline (`line:hash|`) file tools with Read-Before-Edit + pre-commit AST/syntax validation + per-step shadow undo snapshots, and isolated Linux PTY runner offloading large logs to `.harness/scratch/`.
- **Graphify AST & User-Gated Web (`Phase 3`)**: Zero-token local Tree-sitter AST indexing via `graphifyy` (`graph_query` tool with workspace/file-count safety guards) and explicit user-toggled `web` search/fetch (`ddgs` + `trafilatura` capped Markdown reader with scratch URL caching).
- **10k iGPU Rollover, Skills & Handoff (`Phase 4`)**: Lossless `.harness/sessions/<id>/archive/` chunk rollover (`10k -> 2.8k`) & `/checkpoint` (`~1.5k`) with SQLite FTS5 `40–80` line search-then-slice recall, zero-static-token `.md` intent skill routing, and KV-warm cross-model handoff.
- **Handcrafted Native Desktop App (`Phase 5`)**: Tauri v2 + React/TypeScript client (`frontend/`) spawning the authenticated Python sidecar on localhost (`--port 0 --auth-token`), featuring memoized block streaming, finite-state turn controls, diff/snapshot restore cards, `@file` / slash composer, and a 5-tab Inspector drawer (`Tokens`, `Worklog`, `Graph`, `Archives`, `Terminal`).
- **Automated Evals & Dialect Tuning (`Phase 6`)**: 21-task benchmark runner (`evals/`), OpenAI vs Anthropic dialect comparator across all 5 MoE models, and iGPU threshold/skill-router precision verifier.

## Quickstart & Verification

```bash
uv sync --extra dev
.venv/bin/pytest -v
.venv/bin/harnassllm eval --mode deterministic --dialect-compare --tune
```

### Desktop Frontend & E2E Tests

```bash
npm --prefix frontend run build
npm --prefix frontend test
npm --prefix frontend run test:e2e
```

To compile native Ubuntu `.deb`/AppImage bundles via `npm --prefix frontend run tauri build`, ensure system WebKitGTK dev headers are installed:
`sudo apt install pkg-config patchelf libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev`

