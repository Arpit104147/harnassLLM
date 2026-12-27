# harnassLLM on coding benchmarks

The headless run does one task without a window and without questions:

```bash
harnassllm run --full-access --benchmark-mode --no-graph \
  --base-url http://127.0.0.1:8000/v1 --model <model> \
  --effort high --context-window 200000 --max-output 64000 \
  --prompt-file task.md --atif trajectory.json
```

It ends with 0 when it is done, 1 after an error and 2 when it was stopped. The key of the server comes from `OPENAI_API_KEY`. Every release has the command line as a file of its own, `harnassllm-cli-VERSION-linux-x86_64.tar.gz`. It brings its own Python and is tried in empty systems before the release: it works on Debian 12, Ubuntu 22.04 and newer, but not on Debian 11, whose C library is too old.

| Option | What it does |
|---|---|
| `--context-window` | How much the model can hold. Without it, the server is asked |
| `--max-output` | The longest reply, with the thinking. Without it, 3,072 tokens, which is too little for a model that thinks |
| `--effort` | Sent as `reasoning_effort` |
| `--temperature` | Without it, the server uses its own |
| `--atif` | The steps of the run in [Harbor's format](https://docs.harborframework.com/agents/atif), also when the run is stopped |

A server that is busy or has a hiccup is asked again, up to five times.

`--benchmark-mode` changes this: up to 1,000 steps instead of 60, older messages are put away from 40,000 tokens on instead of 10,000, the project's own tests run before and after the change with one repair, a large overwrite is refused only once, there is no memory from other runs, and the app's notes are removed from the project at the end.

## Harness Leaderboard

[`leaderboard/harnassllm/`](leaderboard/harnassllm/manifest.json) describes harnassLLM for the [Harness Leaderboard](https://huggingface.co/spaces/harness-hub/harness-leaderboard), which runs harnesses from such a description and not from an adapter. After a release, this writes its version and checksum into it:

```bash
python3 benchmarks/leaderboard/pin_release.py 0.6.6
```

## Harbor

[`harbor_agent.py`](harbor_agent.py) runs harnassLLM on the tasks of [Harbor](https://github.com/harbor-framework/harbor) 0.31 or newer, on your own computer with Docker:

```bash
export OPENAI_BASE_URL="http://127.0.0.1:8000/v1" OPENAI_API_KEY="..."
export HARNASS_ARGS="--effort high --context-window 200000 --max-output 64000"
harbor run --agent-import-path benchmarks.harbor_agent:HarnassLLMAgent \
  --model "openai/<model>" --dataset terminal-bench/terminal-bench-2-1 --n-tasks 5
```

The tests check it against a stand-in for Harbor. Nobody has run it with the real one yet.
