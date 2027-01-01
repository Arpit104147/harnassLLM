# Which browser can do what the app needs

**Status: not run yet.** The tables below are empty until the trial has run on GitHub's machines.

The trial compares three engines: the full Chrome for Testing 159.0.8154.112 (the yardstick), the Chromium headless shell of the same version, and Lightpanda 1.0.11. It runs on Ubuntu 22.04 and 24.04 (x64), Windows (x64) and macOS (arm64). Lightpanda has no program for Windows. It tries them with the app's own `browser` tool on twelve small pages and asks eleven questions. The code is in [benchmarks/browser](../../benchmarks/browser/README.md).

## How to run it

On GitHub, by hand only: Actions, "Engine trial", "Run workflow". The fields there choose systems, engines, pages and questions, so that a part can run again without a push. Each job keeps its result as a file, prints it into its log and shows the tables in its summary.

On your own computer, which asks first, needs about 1.1 GB on the disk and deletes the browsers at the end:

```bash
uv run python -m benchmarks.browser.trial laptop --note "the model that is loaded meanwhile"
```

To fill the tables below from the results, or from downloaded logs:

```bash
uv run python -m benchmarks.browser.trial tables ubuntu-22.04.json ubuntu-24.04.json windows.json macos.json files.json
```

## What is asked, and which step waits for it

Each answer stands under its letter in `answers` of `results.json`, such as `answers.b.shell.memory`.

| | Question | Decides |
|---|---|---|
| a | For each of the 25 actions: same, different or no, against the full Chrome | Choices 1 and 2, steps 2.1 and 7.1 |
| b | Start time, and memory with no, one and two pages | Choice 6, step 3.7 |
| c | Can Python drive Chromium over a pipe on each system, with no port open | 1.1 |
| d | Does each Chromium start with its walls from the home folder, and with one AppArmor profile on Ubuntu 24.04 | 1.3 |
| e | Which libraries of the system are missing | 1.2, 7.3 |
| f | Canvas and WebGL, in software and with the graphics chip | Choice 2, step 1.6 |
| g | Does everything that a page sends go through a proxy of its own, and what keeps a video call inside | 5.1 |
| h | Isolated worlds, tree for screen readers, live picture, files, downloads, place of an error, dialogs, closed-off spaces | 2.2, 3.1, 3.6, 4.2, 5.3 |
| i | What is left ten seconds after a hard end | 5.5 |
| j | SHA-256, size and build of every file for every system | 1.2 |
| k | What does an engine connect to that nobody asked for | 1.5, 5.1 |

**How "the same" is decided.** Each of the 124 steps is a call of the app's tool. Its text is compared with Chrome's after ports and times are taken out. About half of the steps also have a proof, a question to the page that has to be true afterwards. So a click that reports success and did nothing counts as different. Where Chrome itself fails a proof, or does not do the same twice, the step decides nothing and is listed. Where only places and sizes differ, the step counts as the same, because Lightpanda lays nothing out.

**When Lightpanda goes on.** Only if text, forms, links, console and requests are the same as in Chrome on every page that Lightpanda claims to support. Not claimed are the canvas game, the WebGL scene and the page that hangs. One step that differs is a no.

## Results

### The judgement

| Lightpanda against the full Chrome | ubuntu-22.04 | ubuntu-24.04 | windows-latest | macos-latest |
|---|---|---|---|---|
| **Go on with Lightpanda** | not run yet | not run yet | not run yet | not run yet |
| Why | not run yet | not run yet | not run yet | not run yet |
| text: steps the same | not run yet | not run yet | not run yet | not run yet |
| forms: steps the same | not run yet | not run yet | not run yet | not run yet |
| links: steps the same | not run yet | not run yet | not run yet | not run yet |
| console: steps the same | not run yet | not run yet | not run yet | not run yet |
| requests: steps the same | not run yet | not run yet | not run yet | not run yet |
| reports success and did nothing | not run yet | not run yet | not run yet | not run yet |

### a. The 25 actions

Against the full Chrome, started as the app starts it today.

| Action | headless shell, as the app starts it today | headless shell over a pipe, each chat in a space of its own | Lightpanda over its socket |
|---|---|---|---|
| open | not run yet | not run yet | not run yet |
| tabs | not run yet | not run yet | not run yet |
| new_tab | not run yet | not run yet | not run yet |
| switch | not run yet | not run yet | not run yet |
| back | not run yet | not run yet | not run yet |
| forward | not run yet | not run yet | not run yet |
| reload | not run yet | not run yet | not run yet |
| dom | not run yet | not run yet | not run yet |
| styles | not run yet | not run yet | not run yet |
| screenshot | not run yet | not run yet | not run yet |
| console | not run yet | not run yet | not run yet |
| network | not run yet | not run yet | not run yet |
| click | not run yet | not run yet | not run yet |
| type | not run yet | not run yet | not run yet |
| press | not run yet | not run yet | not run yet |
| drag | not run yet | not run yet | not run yet |
| scroll | not run yet | not run yet | not run yet |
| select | not run yet | not run yet | not run yet |
| dialog | not run yet | not run yet | not run yet |
| mouse | not run yet | not run yet | not run yet |
| wait | not run yet | not run yet | not run yet |
| resize | not run yet | not run yet | not run yet |
| assert | not run yet | not run yet | not run yet |
| measure | not run yet | not run yet | not run yet |
| close | not run yet | not run yet | not run yet |

### b. Start time and memory

| Engine | ubuntu-22.04 | ubuntu-24.04 | windows-latest | macos-latest |
|---|---|---|---|---|
| full Chrome for Testing: first start, s | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: later starts, s | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: no page, MB | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: one page, MB | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: two pages, MB | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: a long table, MB | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: a WebGL scene, MB | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: first start, s | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: later starts, s | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: no page, MB | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: one page, MB | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: two pages, MB | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: a long table, MB | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: a WebGL scene, MB | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: first start, s | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: later starts, s | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: no page, MB | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: one page, MB | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: two pages, MB | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: a long table, MB | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: a WebGL scene, MB | not run yet | not run yet | not run yet | not run yet |

Kind of number: not run yet

### c. The pipe

| Engine | ubuntu-22.04 | ubuntu-24.04 | windows-latest | macos-latest |
|---|---|---|---|---|
| full Chrome for Testing: works over a pipe | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: each way | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: open ports with the pipe | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: works over a pipe | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: each way | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: open ports with the pipe | not run yet | not run yet | not run yet | not run yet |

### d. The sandbox

| Started without `--no-sandbox` | ubuntu-22.04 | ubuntu-24.04 | windows-latest | macos-latest |
|---|---|---|---|---|
| Ubuntu's rule against walls is on | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing, as the machine is: starts | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing, as the machine is: walls hold | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell, as the machine is: starts | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell, as the machine is: walls hold | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing, with a profile for this folder: starts | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing, with a profile for this folder: walls hold | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell, with a profile for this folder: starts | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell, with a profile for this folder: walls hold | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing, with a profile for every home folder: starts | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing, with a profile for every home folder: walls hold | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell, with a profile for every home folder: starts | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell, with a profile for every home folder: walls hold | not run yet | not run yet | not run yet | not run yet |

### e. Libraries of the system

| Engine | ubuntu-22.04 | ubuntu-24.04 | windows-latest | macos-latest |
|---|---|---|---|---|
| full Chrome for Testing: wants | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: missing on the machine | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: missing in a bare Ubuntu | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: wants | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: missing on the machine | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: missing in a bare Ubuntu | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: wants | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: missing on the machine | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: missing in a bare Ubuntu | not run yet | not run yet | not run yet | not run yet |
| Only the full one wants | not run yet | not run yet | not run yet | not run yet |

### f. Canvas and WebGL

| Engine | ubuntu-22.04 | ubuntu-24.04 | windows-latest | macos-latest |
|---|---|---|---|---|
| full Chrome for Testing, software: WebGL2 | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing, software: canvas game, frames in 3 s | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing, software: WebGL scene, frames in 3 s | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing, graphics card: WebGL2 | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing, graphics card: canvas game, frames in 3 s | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing, graphics card: WebGL scene, frames in 3 s | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell, software: WebGL2 | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell, software: canvas game, frames in 3 s | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell, software: WebGL scene, frames in 3 s | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell, graphics card: WebGL2 | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell, graphics card: canvas game, frames in 3 s | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell, graphics card: WebGL scene, frames in 3 s | not run yet | not run yet | not run yet | not run yet |
| Lightpanda, software: WebGL2 | not run yet | not run yet | not run yet | not run yet |
| Lightpanda, software: canvas game, frames in 3 s | not run yet | not run yet | not run yet | not run yet |
| Lightpanda, software: WebGL scene, frames in 3 s | not run yet | not run yet | not run yet | not run yet |

### g. The gate

| Engine | ubuntu-22.04 | ubuntu-24.04 | windows-latest | macos-latest |
|---|---|---|---|---|
| full Chrome for Testing: nothing went round the gate | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: what came where | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: password in the proxy's address | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: two spaces, two gates | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: gate with a password, what came where | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: what keeps a video call inside | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: nothing went round the gate | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: what came where | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: password in the proxy's address | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: two spaces, two gates | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: gate with a password, what came where | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: what keeps a video call inside | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: nothing went round the gate | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: what came where | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: password in the proxy's address | not run yet | not run yet | not run yet | not run yet |

### h. Single abilities

| Engine | ubuntu-22.04 | ubuntu-24.04 | windows-latest | macos-latest |
|---|---|---|---|---|
| full Chrome for Testing: isolated world | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: tree for screen readers | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: live picture | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: file into a form | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: downloads for each space | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: place of an error, with its map | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: stop an endless loop | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: answer a dialog | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: two closed-off spaces | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: isolated world | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: tree for screen readers | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: live picture | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: file into a form | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: downloads for each space | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: place of an error, with its map | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: stop an endless loop | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: answer a dialog | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: two closed-off spaces | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: isolated world | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: tree for screen readers | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: live picture | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: file into a form | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: downloads for each space | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: place of an error, with its map | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: stop an endless loop | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: answer a dialog | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: two closed-off spaces | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: pictures each second, KB each | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: pictures each second, KB each | not run yet | not run yet | not run yet | not run yet |

### i. The hard end

| Engine | ubuntu-22.04 | ubuntu-24.04 | windows-latest | macos-latest |
|---|---|---|---|---|
| full Chrome for Testing: left 10 s after: main process ended hard | not run yet | not run yet | not run yet | not run yet |
| full Chrome for Testing: left 10 s after: connection closed | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: left 10 s after: main process ended hard | not run yet | not run yet | not run yet | not run yet |
| Chromium headless shell: left 10 s after: connection closed | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: left 10 s after: main process ended hard | not run yet | not run yet | not run yet | not run yet |
| Lightpanda: left 10 s after: connection closed | not run yet | not run yet | not run yet | not run yet |

### k. Connections that nobody asked for

| Names and addresses that it asked for by itself | ubuntu-22.04 | ubuntu-24.04 | windows-latest | macos-latest |
|---|---|---|---|---|
| lightpanda as it is shipped | not run yet | not run yet | not run yet | not run yet |
| lightpanda without usage reports | not run yet | not run yet | not run yet | not run yet |

### The machines

|  | ubuntu-22.04 | ubuntu-24.04 | windows-latest | macos-latest |
|---|---|---|---|---|
| name | not run yet | not run yet | not run yet | not run yet |
| processor | not run yet | not run yet | not run yet | not run yet |
| processors | not run yet | not run yet | not run yet | not run yet |
| memory mb | not run yet | not run yet | not run yet | not run yet |
| free memory mb | not run yet | not run yet | not run yet | not run yet |
| day | not run yet | not run yet | not run yet | not run yet |
| note | not run yet | not run yet | not run yet | not run yet |
| the page `app` | not run yet | not run yet | not run yet | not run yet |
| trouble | not run yet | not run yet | not run yet | not run yet |

### j. The files

| File | For | MB | MB unpacked | SHA-256 | Same as the server's checksum | Folders at the top | Links | Files that may run |
|---|---|---|---|---|---|---|---|---|
