# harnassLLM

A low-overhead, KV-cache-stable local LLM coding and research harness with a native Ubuntu desktop client (`Tauri v2` + `React/TypeScript` + `FastAPI`), engineered for 26B–36B MoE models running on laptop iGPUs (`~250 tok/s` prefill, `5–6 tok/s` generation).

---

## Supported Local Models & Inference Backends

- **Built-in engine:** the app runs official **llama.cpp** itself, so no other program is needed. The Models screen finds GGUF files in any folder (LM Studio's folder is found by itself), shows what each model can do and how much memory it needs, and has every load setting plus the raw arguments. Models load with a progress bar, free their memory when idle, and always stop with the app. It uses the llama.cpp of LM Studio or Unsloth Studio if it is there, your own `llama-server`, or downloads the official build and checks it.
- **App Engram:** the engine keeps a table on disk of which words followed which, shared by all chats, and guesses ahead from it. The app switches guessing on only where text repeats, because wrong guesses cost time.
- **Other backends:** **LM Studio** (`http://localhost:1234` via `/api/v1/models`, `/api/v0/models`, `/v1/chat/completions`, `/v1/messages`), **Unsloth Studio** (`http://127.0.0.1:8888` OpenAI & Anthropic endpoints), and any other OpenAI-compatible server with its own address and key.
- **Native Dialects (`ModelDialectRegistry`):**
  - `google/gemma-4-26b-a4b-qat` (`gemma4`) — asymmetric `<|channel>thought...<channel|>` + `<|tool_call>call:fn{...}` / `<|"|>` / Python kwargs repair
  - `unsloth/inkling-2-mini` / `thinkingmachines/inkling-2-mini` (`inkling_loop`) — reasoning field + OpenAI JSON tool calls
  - `ornith-ai/ornith-1.5-35b-a3b` (`qwen_moe`) — `<think>` tags + Qwen XML `<tool_call>`
  - `IFM/k2-horizon-mova-36b-a4b` (`k2_horizon`) — `<ifm|think>` + `<ifm|tool_calls>` + `reasoning_effort` (`low`/`high`)
  - `qwen/qwen4-35b-a3b` (`qwen4_hybrid`) — `<think>` + JSON / `<function=...><parameter=...>` XML recovery
- **iGPU Preflight:** `harnassllm preflight` warns when loaded `context_length > 32,768` and recommends `16,384–24,576` with Flash Attention + `Q8_0` KV cache.

---

## Core Architecture

- **Minimal KV-Stable Prompt Assembly (`backend/harnass/engine/prompt.py`):**
  - A system prompt of about 20 words and four short tools: `read`, `edit`, `search` and `run`. A fifth one, `map`, is added only when the project has a map. The earlier names (`fs_read`, `fs_edit`, `fs_search`, `exec_cmd`, `graph_query`) still work.
  - The context meter shows what the model really counts. llama.cpp counts a prompt before it is read; from other servers the app learns after every answer.
  - A session starts with the project's own `AGENTS.md`, or else its `CLAUDE.md`, up to about 600 tokens. Settings shows the text and can switch it off. It informs the model, but cannot change what the model may do.
  - Per-project **Agent Project Rules Prompt** (`.harness/PROJECT_RULES.md`) and **Agent Project Brief** (`.harness/PROJECT_BRIEF.md`) editable in **Settings** and isolated per workspace, injecting into Slot 3 (`[PROJECT BRIEF]` / `[PROJECT RULES — MUST FOLLOW]`) with `0` tokens when empty and byte-identical KV prefix stability across turns.
  - **Chat mode** next to Code mode (`--chat-only` in the terminal): normal chatting without a project and without file or terminal tools. It has web search, pictures and text files, retry and edit, search in all chats, and your profile (Settings, then Profile: your name, what you do and how you like answers), which Code mode gets too unless you switch that off. Its system prompt is about 15 tokens.
  - Byte-identical static prompt prefix between rollovers so iGPU KV caches remain `Warm`.
  - Per-step mistake diagnosis prompt (`[Step failed — diagnose the exact mistake before retrying]`) and deterministic 2-strike doom-loop breaker (`engine/loop.py`).
- **iGPU `10k -> 2.8k` Rollover & Lossless FTS5 Recall (`engine/archive.py`, `storage/`):**
  - All messages persist losslessly to `.harness/sessions/<id>/transcript.jsonl` and SQLite.
  - When hot context crosses `10,000` tokens (`soft_token_cap`), older turns archive automatically to `.harness/sessions/<id>/archive/*.md` indexed in SQLite FTS5 (`turns_fts`), shrinking active context toward `~2,800` tokens (`rollover_floor_tokens`); `/checkpoint` resets completed subtasks down to `~1,500` tokens.
  - Archive queries via `search` route to `turns_fts` and `read` enforces a `40–80` line slice cap (`recall_line_cap = 80`) so recalled facts never re-bloat the hot window.
- **Reading, Editing & Undo (`tools/fs.py`, `tools/outline.py`, `tools/snapshots.py`):**
  - `read` returns the plain text. A long file shows an outline of its functions, classes or headings first, so that the model reads only the part it needs.
  - `edit` replaces one text with another. It forgives wrong spaces, shows the closest place when the text is not there, checks the syntax before anything is written, and keeps the old file under `.harness/sessions/<id>/snapshots/step_N/` for the Undo button.
- **Isolated Linux PTY Terminal & Permissions (`tools/pty_runner.py`, `permissions/policy.py`):**
  - Executes workspace commands in `pty.openpty()` with secret-scrubbed environment (`PYTHONDONTWRITEBYTECODE=1`), offloading outputs over `100` lines to `.harness/scratch/cmd_<n>.log`.
  - Permissions, chosen in the message box: **Ask before edits** (`advanced`, the default), **Accept edits** (`accept_edits`), **Full access** (`bypass`) and **Only read and test** (`basic`). Commands that could destroy the system are blocked in all four.
- **Zero-Token Graphify AST & User-Gated Web (`tools/graph.py`, `tools/web.py`):**
  - Local Tree-sitter AST indexing via `graphifyy` (`map`), automatically skipped on non-code or oversized folders.
  - `web` (`ddgs` + `trafilatura`/`beautifulsoup4`/`markdownify`) is disabled and hidden offline (`0` schema tokens) until explicitly activated via `[Web: ON]` / `/web` / `--web`, enforcing SSRF checks and `100`-line bounded slices.
- **Zero-Static-Token Editable `.md` Skills & Cross-Model Handoff (`engine/skills.py`, `engine/worklog.py`):**
  - 7 editable `.md` checklists (`repo-explore`, `plan-task`, `safe-edit`, `debug-verify`, `web-research`, `chat-recall`, `model-handoff`) stored in `.harness/skills/` and `~/.config/local-harness/skills/`, injected inline only when triggered by turn intent.
  - Every step appends secret-scrubbed status & error diagnostics to `.harness/sessions/<id>/WORKLOG.md` and `.harness/HANDOFF.md` on disk (`<2 ms`) so switching models mid-task preserves prior error context without repeating failed steps.
- **Native Ubuntu Desktop App (`frontend/`):**
  - Built on **Tauri v2** (`frontend/src-tauri/`) + **React 19 / TypeScript / Vite**. A switch in the sidebar changes between **Chat** and **Code**. The model menu in the message box shows only the effort levels a model supports. While the model reads a long prompt, a bar shows how far it is. A details panel holds context use, changed files, the archive, notes, the project map and a terminal.

---

## Installation

### 1. Python Backend (`>= 3.12`)

Using `pip` with `requirements.txt`:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install --no-deps -e .
```

Or using `uv`:

```bash
uv sync --extra dev
source .venv/bin/activate
```

### 2. Desktop UI (`frontend/`)

```bash
npm --prefix frontend install
```

*(Optional — only needed if building native Ubuntu `.deb` / `.AppImage` bundles via `cargo tauri build`:)*

```bash
sudo apt install pkg-config patchelf libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev
```

---

## Usage

### CLI Commands

```bash
# Discover loaded models and dialect detection
harnassllm models --provider lmstudio

# Check loaded context length & iGPU KV recommendations
harnassllm preflight --provider lmstudio --model google/gemma-4-26b-a4b-qat

# Interactive or single-shot terminal chat
harnassllm chat --provider lmstudio --workspace /path/to/repo --terminal-mode advanced
harnassllm chat --chat-only -m "Explain Python closures concisely"
harnassllm chat -m "Trace callers of verify_token" --think --web

# Run the API by itself. It prints a random password, or takes yours from --auth-token
harnassllm serve --host 127.0.0.1 --port 8765 --workspace /path/to/repo

# Run automated 21-task eval suite + OpenAI/Anthropic dialect compare + threshold tuner
harnassllm eval --mode deterministic --dialect-compare --tune
harnassllm eval --mode live --provider llamacpp --model huggingfaceswarms/smolswarm-9b --out-md eval_report.md
```

### Desktop App (Browser Dev Mode or Native Tauri Window)

```bash
# Browser dev mode: run both, then open the link that `serve` prints
.venv/bin/harnassllm serve --workspace /path/to/repo
npm --prefix frontend run dev

# Native Ubuntu desktop window / bundle (requires apt -dev headers listed above)
npm --prefix frontend run tauri dev
npm --prefix frontend run tauri build
```

---

## Verification & Tests

```bash
# Backend unit, safety, integration, and Phase 6 deterministic eval tests
.venv/bin/pytest -v

# Frontend TypeScript check + Vite production bundle + Vitest unit suite
npm --prefix frontend run build
npm --prefix frontend test

# Browser E2E suite (Playwright Chromium against live FastAPI daemon)
npm --prefix frontend run test:e2e
```

---

## Project Layout

```text
.
├── backend/harnass/
│   ├── cli.py              # CLI commands (models, preflight, chat, serve, eval)
│   ├── config.py           # Runtime settings, iGPU caps, ~/.config/local-harness persistence
│   ├── models.py           # Pydantic domain models & SSE event schemas
│   ├── scrubber.py         # Secret redaction shared by prompts, logs, and tools
│   ├── engine/             # PromptAssembler, AgentLoop, StreamSegmenter, ChunkArchiver, Skills, Worklog
│   ├── permissions/        # PermissionManager SQLite store + 3-mode terminal policy validator
│   ├── providers/          # Adapters for the built-in engine, LM Studio, Unsloth Studio and other servers
│   ├── runtime/            # Built-in engine: model library, load settings, llama.cpp process, speed search
│   ├── server/             # Authenticated FastAPI daemon + typed REST/SSE UI endpoints
│   ├── storage/            # WorkspaceLayout, SQLite SessionStore + FTS5, JSONL TranscriptLogger
│   └── tools/              # Hashline FS tools, SnapshotManager, GraphManager, PTY runner, WebTools
├── evals/                  # 21-task eval suite, OpenAI vs Anthropic dialect comparator, iGPU threshold tuner
├── frontend/
│   ├── src/                # React 19 UI: features/ (conversation, composer, sidebar, details, settings, skills), state/, api/
│   ├── src-tauri/          # Tauri v2 Rust sidecar launcher & native folder dialog wrapper
│   └── e2e/                # Playwright E2E spec + live deterministic FastAPI backend harness
├── tests/                  # Pytest suite covering Phases 1–6
├── pyproject.toml          # Project metadata & hatchling build config
├── requirements.txt        # Lockfile-exported pip dependencies
├── uv.lock                 # Reproducible uv lockfile
└── LICENSE                 # MIT License
```

## License

[MIT](LICENSE)
