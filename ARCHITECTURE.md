# Architecture

How harnassLLM is built, from the window down to the files on your disk. Drawn for version 0.9.4.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/pictures/architecture-dark.png">
  <img src="docs/pictures/architecture.png" width="680" alt="The layers of harnassLLM from top to bottom: the window, the server, the engine, the tools, the model side and the disk. Programs and internet services outside the app stand on the right.">
</picture>

Blue blocks are parts of the app, and purple marks its core parts. Dashed grey boxes are other programs on your computer. Orange boxes are on the internet.

## The parts

| Part | Where | What it does |
|---|---|---|
| Desktop shell | `frontend/src-tauri` | Opens the window, starts the server with a new password each time, and ends it |
| The window | `frontend/src` | Chat, Research, Code, Models and Editor, with a side panel, skills and settings |
| The server | `backend/harnass/server` | The API for the window, only on your own computer. It checks the password, sends the answer while it is written, and runs one turn per chat at a time |
| The engine | `backend/harnass/engine` | The answer loop, and everything around it: the prompt, skills, memory, code search, long jobs, agents, research and the checks at the end |
| The tools | `backend/harnass/tools` | What the model may ask for: files, commands, the web, Git, a browser, language servers and extra tools (MCP) |
| The permission gate | `backend/harnass/permissions` | Decides for each call: run it, ask you, or refuse |
| The model side | `backend/harnass/providers`, `backend/harnass/runtime` | Talks to the models, local or at a service, and looks after downloads, load settings and updates |
| Storage | `backend/harnass/storage` | SQLite and plain files on your disk |
| Voice | `backend/harnass/voice` | Reads answers aloud and listens, with audio.cpp and whisper.cpp |
| Command line | `backend/harnass/cli.py` | `harnassllm chat` and `harnassllm run` use the engine directly, without the window and the server |

## One answer loop

A message, each task of a long job and each agent go through the same loop, in `backend/harnass/engine/turn`:

1. **Before the model is asked** (`opening.py`): look up older messages, memory and places in the code, take the attached files, choose skills, and save the question.
2. **One step, as often as needed** (`asking.py`, `answer.py`, `tools.py`): shorten the chat if it got long, build the prompt, ask the model, save its answer, and run the tools it called. When it called one, the loop starts again with the results.
3. **Before it may finish** (`ending.py`): check the work, compare it with your task and take a second look. When something is wrong, the model goes back to work.

The model never touches your computer itself. It can only ask for a tool, and the app decides what happens with that.

**Research** is the exception. It asks the model small questions of its own and does not use the loop.

## Where data is kept

| Place | What is in it |
|---|---|
| `~/.config/local-harness/` | Chats, memory, settings, permissions, your own skills, models and engines |
| `.harness/` in each project | For each chat its task list, requirements and undo copies, and for the project the code index, save points and worktrees |
| The password store of your system | Keys of cloud services |

Which module owns which kind of data is in [docs/upgrade-0.9.4/ownership.md](docs/upgrade-0.9.4/ownership.md). What leaves your computer is in the [README](README.md#privacy-and-safety).
