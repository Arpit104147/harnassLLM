# Comparing 0.9.3 with the 0.9.4 upgrade

These are the commands to compare both versions on two tasks: a chess game and a 3D mower simulator. They are
written down here only; nobody has run them yet. They need a real model, and at a service they cost money.

A comparison says something about the app only when everything else is the same:

- the same model, from the same server, with the same quantization and the same context size;
- the same prompt file, byte for byte;
- the same reasoning settings: `--think` or not, the same `--effort`, `--temperature`, `--max-output` and
  `--context-window`;
- an empty project folder and an empty config folder for every run, so that no run learns from another one;
- three runs or more of each, because a model does not answer the same way twice.

The analytics check the first three themselves: `--compare` says `equivalent: false` and why, when model,
reasoning settings or task differ. It says the same when the tokens of both sides were not counted in the same way.

## 1. Both versions side by side

```bash
git clone https://github.com/Arpit104147/harnassLLM.git harnassllm-0.9.4
git -C harnassllm-0.9.4 worktree add ../harnassllm-0.9.3 v0.9.3
(cd harnassllm-0.9.3 && uv sync)
(cd harnassllm-0.9.4 && uv sync)
OLD=$PWD/harnassllm-0.9.3/.venv/bin/harnassllm
NEW=$PWD/harnassllm-0.9.4/.venv/bin/harnassllm
```

On Windows the programs are `.venv\Scripts\harnassllm.exe`, and the commands below run in Git Bash or WSL.

## 2. The two tasks

Write each prompt once and use the same file for every run. Your own wording is better than this one, as long
as it stays the same:

```bash
mkdir -p bench/prompts
cat > bench/prompts/chess.md <<'EOF'
Build a chess game for two players in the browser: index.html, a script and a stylesheet, no libraries.
All legal moves including castling, en passant and promotion, check, checkmate and stalemate.
Add tests for the move rules that run with `node --test`, and make them pass.
EOF
cat > bench/prompts/mower.md <<'EOF'
Build a 3D lawn mower simulator in the browser with three.js from a CDN: a lawn with grass that is cut where
the mower drives, steering with the arrow keys, obstacles the mower cannot drive through, and a counter of how
much of the lawn is cut. Put the logic that is not drawing into its own module and test it with `node --test`.
EOF
```

## 3. One run

The same settings for both versions. Fill in your server and model. `--effort` only goes along without `--think`: with
`--think`, the app switches the thinking on in its own way, which not every server understands.

```bash
export OPENAI_BASE_URL="http://127.0.0.1:1234/v1" OPENAI_API_KEY="..."   # LM Studio, or your service
MODEL="<model id>"
SAME=(--full-access --benchmark-mode --model "$MODEL" --effort high --temperature 0
      --context-window 32768 --max-output 16000)

bench_run() {  # bench_run <program> <name> <task> <run number>
  local dir="bench/runs/$2-$3-$4"
  mkdir -p "$dir/project" "$dir/config"
  HARNASS_CONFIG_DIR="$dir/config" "$1" run --workspace "$dir/project" "${SAME[@]}" \
    --prompt-file "bench/prompts/$3.md" --trajectory-out "$dir/trajectory.json" --atif "$dir/atif.json" \
    > "$dir/output.txt" 2> "$dir/log.txt"
}

for n in 1 2 3; do
  for task in chess mower; do
    bench_run "$OLD" 0.9.3 "$task" "$n"
    bench_run "$NEW" 0.9.4 "$task" "$n"
  done
done
```

To compare the new parts too, run 0.9.4 a second time with them on. Put them into `settings.json` in that run's
config folder before the run (or turn them on in Settings with the same `HARNASS_CONFIG_DIR`), for example:

```bash
mkdir -p bench/runs/0.9.4-full-chess-1/config
cat > bench/runs/0.9.4-full-chess-1/config/settings.json <<'EOF'
{"verification_level": "deep", "auto_rollover_strategy": "smart_compress", "lsp_enabled": true}
EOF
bench_run "$NEW" 0.9.4-full chess 1
```

All new settings with their defaults are listed in [settings.md](settings.md); `lsp_enabled` is on anyway. Keep the reasoning settings the same: a deeper check level is part of what you are
testing, a different `--effort` is not.

## 4. The numbers of each run

Use the 0.9.4 program for all records. It reads the chats that 0.9.3 saved, too. (It adds its new columns to
that config folder's database; nothing old is changed.) Each run has one chat in its config folder:

```bash
bench_record() {  # bench_record <run folder>
  local id
  id=$(python3 -c "import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute('SELECT id FROM sessions ORDER BY created_at DESC').fetchone()[0])" "$1/config/sessions.db")
  HARNASS_CONFIG_DIR="$1/config" "$NEW" analytics "$id" --run "$1/atif.json" --run "$1/trajectory.json" \
    --out "$1/analytics.json"
}
for dir in bench/runs/*/; do bench_record "${dir%/}"; done
```

Do not leave out `--run`. A chat of 0.9.3 keeps only the tokens that were not in the cache, which would make 0.9.4 look
far more expensive for the same traffic, and it keeps no test results. Both versions write the whole counts, the effort
and the results of the tests into these two files in the same way, and `--run` takes them from there. Without them, the
input tokens of 0.9.3 are unknown and `--compare` says that the two are not comparable.

In the app, **Details, Usage** shows the same numbers for the open chat, each with where it comes from, and saves them as
JSON or CSV. The JSON file works in place of the ID of a chat in the commands below.

## 5. Side by side

```bash
"$NEW" analytics bench/runs/0.9.3-chess-1/analytics.json --compare bench/runs/0.9.4-chess-1/analytics.json --strict
"$NEW" analytics bench/runs/0.9.3-chess-1/analytics.json --compare bench/runs/0.9.4-chess-1/analytics.json --csv \
  --out bench/chess-1.csv
```

`--strict` ends with 1 when the two runs are not equivalent. For a free model at a service, the real cost is 0. For LM
Studio through `OPENAI_BASE_URL`, as above, it is "unknown": the app cannot tell that this server is on your computer, so
quality and cost are not set side by side there. To see what the same tokens would cost at a paid model, give its price for a million
tokens (reading, writing and, if it has one, reading again from the cache); it shows as `paid_equivalent` and is
never added to the cost:

```bash
"$NEW" analytics bench/runs/0.9.4-mower-1/analytics.json --paid-price 0.30,1.20,0.03 --paid-currency USD
```

## 6. What to read

| Metric | Source | Meaning |
|---|---|---|
| `tests_final`, `verification_*` | counted | What the project's tests said after the work: passed, failed, skipped, unavailable (they did not start or did not end), unverified (there are none, or nobody can tell). What mutation tests and the browser found is not in these numbers |
| `reasoning_efforts` | counted | Every effort that was sent with a question, also those that the app chose |
| `correction_rounds`, `most_correction_rounds` | counted | Failures the model had to repair, and the most in one task |
| `input_tokens`, `cached_input_tokens`, `new_input_tokens`, `cache_hit_rate` | provider, counted (from the files of the run), estimated or mixed | What the model read, the part the server still knew and the rest. Without the search helper `explore` |
| `output_tokens`, `reasoning_tokens` | provider, counted, estimated or mixed | What it wrote. The thinking is part of `output_tokens`, never added again |
| `api_requests`, `tool_calls`, `failed_tool_calls` | counted | Requests to the model and tool calls |
| `compressions_*`, `compression_tokens_before`, `compression_tokens_after` | counted, estimated | Each shortening of the context, its kind (archive, fast_compress, smart_compress), whether it was automatic, and the size before and after. `unknown` for chats from 0.9.3 |
| `compression_summary_*` | counted, provider or estimated, measured | Requests, tokens and time that the model took to write summaries (Smart compress). Not in the token numbers above; at a service, their price is in the cost |
| `ram_peak_mb`, `ram_average_mb` | measured | The memory of the app's own process, not of the model server. A 0.9.4 headless run looks every two seconds, a chat keeps it after each answer. Unknown for 0.9.3 |
| `agents_used`, `agent_<role>_*` | provider | Multi-Agent Mode only: what each role used. A part of the totals |
| `cost_<currency>`, `free_service_requests` | provider or estimated | What the service charged |
| `paid_equivalent_<currency>` | estimated | Only with `--paid-price`: never charged |
| `wall_time_ms`, `model_time_ms` | measured | Time of the whole run, and time spent waiting for the model |

Compare quality first (do the tests pass, how many repairs), then tokens, time and cost. A lower number with
`estimated` on one side and `provider` on the other is no fair difference; `--compare` warns about it.

To compare the memory with 0.9.3, use a tool of the system for both versions. On Linux, put `/usr/bin/time -v` in front
of the program in `bench_run`, and read "Maximum resident set size" in `log.txt`: the most that the app, or one of the
programs it started, took. The model is not in it. LM Studio and every other server run on their own, so look at their
memory in the task manager while a run goes on.
