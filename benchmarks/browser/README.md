# The engine trial

Tries three browsers with the app's own `browser` tool: the full Chrome for Testing, the Chromium headless shell and Lightpanda. The questions, the results and how to run it are in [docs/browser/engines.md](../../docs/browser/engines.md). It is no part of the app, and nothing starts it by itself.

## On your own computer

```bash
uv run python -m benchmarks.browser.trial laptop
```

It first says what it will do and begins only after you type yes:

- It downloads the three browsers from Google and GitHub, about 430 MB, into `harnass-engine-trial` in your home folder.
- It needs about 1.1 GB on the disk while it runs, and stops before the question when less than 1.6 GB are free.
- It deletes the browsers at the end. The result stays in `harnass-engine-trial-results`. Nothing is sent anywhere.
- Ubuntu 23.10 and newer let only programs that they know build walls around web pages. There it loads one AppArmor rule for its own folder, for which `sudo` asks for your password, and removes it at the end.

To measure the memory beside a local model, load the model first and say which one: `--note "Qwen 4B, 8k"`. `--questions b,f` asks only for start time, memory and frame numbers.

## The twelve pages

All are small, written by hand and call only this computer. Two of them stand for something larger:

| Page | What it is |
|---|---|
| `text`, `form`, `table`, `dialogs`, `menu`, `header` | Plain text, a form, a table of 1,000 rows, the three kinds of dialogs, a hover menu, a fixed header |
| `game` | A canvas game with a loop, keys and a box to drag |
| `webgl` | **Stands for three.js.** That library is not in the repository, so a scene by hand uses what it uses of the browser: WebGL2, a shader, buffers, the depth test and a loop that draws 200 cubes |
| `app` | A small React app, without JSX, on the dev server (vite) of the app's own interface. Without `frontend/node_modules` **a page by hand with the same elements stands for it**, and the result says so |
| `hangs`, `errors`, `socket` | A loop that never ends, a page with mistakes and missing files, a page with a WebSocket |

`probes/` holds the pages for single questions, such as every way out of a page.

## The files

| File | What it does |
|---|---|
| `trial.py` | The command, the order of the questions, and cleaning up |
| `steps.py`, `app_tool.py`, `compare.py` | The 124 steps, running them with the app's tool, and the verdict by rule |
| `questions.py`, `ways_out.py`, `gate.py`, `system.py`, `lonely.py` | The single questions |
| `start.py`, `wire.py`, `processes.py` | Starting the engines, one connection for many pages, looking at processes |
| `files.py` | The addresses, downloads and checksums |
| `book.py`, `report.py` | Keeping the answers, and the tables |
| `stand_in.py` | Takes the place of all engines in `tests/test_browser_trial.py`. What it answers says nothing about a browser |

What the trial may do on the machine: the app's own way to start a browser is used unchanged for two of the runs, Chromium never starts without its walls, Ubuntu's rule is never switched off, and the only process it ends is one whose program lies in its own folder.
