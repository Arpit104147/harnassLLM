# What is new to set in 0.9.4

Every new part is off where it costs time or money, and nothing needs a new model or a download. Settings saved
by 0.9.3 load unchanged, and so do saved chats and long jobs.

Names in `code` are the keys in `settings.json`. A setting marked **added in 0.9.4 phase N** comes with that
part of the upgrade; its exact name and default are in the Settings page once that phase is in.

## Context: five ways to shorten a long chat

When a chat grows past the limit, the app can do one of five things. Choose it in **Settings** or for one chat
in its **Context** panel.

| Choice | Setting | What happens |
|---|---|---|
| Automatically archive | `rollover_mode` = `auto`, `auto_rollover_strategy` = `archive` (the default) | Older messages go to the archive, word for word. The model can look them up |
| Automatically fast compress | `rollover_mode` = `auto`, `auto_rollover_strategy` = `fast_compress` | As above, and the app writes a short summary itself, without asking the model |
| Automatically smart compress | `rollover_mode` = `auto`, `auto_rollover_strategy` = `smart_compress` (**added in 0.9.4 phase 6**) | The model writes the summary. This is one more request: on a laptop it takes time, at a service it costs money |
| Ask me | `rollover_mode` = `ask` | The app suggests it, and you choose |
| Off | `rollover_mode` = `off` | Nothing is shortened. A long chat may stop fitting |

Where the limit is: `soft_token_cap` (10,000 tokens) for models on this computer, `online_token_cap` for models at
a service (0: the app decides). `rollover_keep_recent_turns` (2) messages always stay. Phase 6 also counts all
parts of the request (instructions, skills, code, memory, requirements, tasks, recent messages, kept results and
the room for the answer) in one budget, from the model's real context size. Each shortening shows the size before
and after, and the analytics keep both (see the benchmark guide).

## Code lookups

- **Language servers (LSP)**: `lsp_enabled` (**added in 0.9.4 phase 2**), with a time after which an idle server
  stops. The app uses only servers that are already installed (pyright or pylsp, typescript-language-server,
  gopls, rust-analyzer, clangd). It never installs one. Without them, everything works as in 0.9.3.
- **Code retrieval**: one search over the code map (Graphify), language-server symbols and a word index that is
  updated by file hash (**added in 0.9.4 phase 3**). It does not search by meaning (embeddings).
- **Explore**: `explore_tool` (on). For a model on this computer, `explore` becomes a search without a model
  request (**phase 3**). The version where a model searches is kept for models at a service in Multi-Agent Mode
  (**phase 11**).

## Memory of the project

Architectural memory (**added in 0.9.4 phase 4**): notes about the architecture, conventions, API contracts,
schemas, decisions and verified bugs, each linked to its files and their hashes. When the code that a fact is
about changes, the fact is marked stale, and the model gets it only when it fits well, marked "may be out of date".
Rules, decisions and pinned notes never go stale by themselves. Notes are looked up when they fit
the work, not all sent every time. You can view, change and delete them where you
see memories now. The whole memory still switches with `memory_enabled` (on).

## Tool calls

Tool validation and constrained calls (**added in 0.9.4 phase 5**): every call is checked against the tool's
schema (name, required arguments, types). Harmless format mistakes are fixed, a missing argument that could
destroy something is never guessed. Where LM Studio, llama.cpp or the service supports it, the app can ask for
output that must follow the schema. This can slow small models, so it is a setting and on only where it was
tested.

## Reasoning suggestions

**Added in 0.9.4 phase 7**: the app suggests how much the model should think, from the size of the task, the
model, the context, the speed of this computer, earlier errors and the budget. It is only shown. A level you
chose is never changed.

## Long jobs: task order

**Added in 0.9.4 phase 8**: a task of a long job can wait for others (`depends_on`). It shows as blocked until
they are done, and the next task is chosen from the ready ones. Jobs saved by 0.9.3 have no such links and run
as before.

## Checks of the work

- `verification_level`: `auto`, `fast`, `balanced` (the default), `deep` or `extreme`, and the repair limits
  `repair_max_tries`, `repair_max_minutes`, `repair_max_tokens`, `repair_max_cost` (0: the level decides). These
  are from 0.9.3.
- **Mutation testing** (**added in 0.9.4 phase 9**, off): at Deep and Extreme, the app changes the code on purpose
  in a copy (a flipped condition, another operator) and looks whether the tests notice. The real files are never
  touched. It is slow on a laptop.
- **Browser checks** (**added in 0.9.4 phase 10**): at Deep, what the browser finds becomes a step of the checks.
  Frame numbers say whether they come from a real graphics card or from software drawing. `page_check` (on) and
  `browser_tool` (off) are from 0.9.3.

## Multi-Agent Mode (models at a service only)

**Added in 0.9.4 phase 11**, off: `multi_agent_enabled`, which needs `multi_agent_confirmed`.

Several models work on one task, one after another (architect, developer, reviewer, tester, debugger,
researcher) or side by side, each in its own copy of the project. It works only with models at a service, never
with a model on this computer. You can only turn it on yourself in **Settings**: the app shows a warning first and
you must confirm it. A model can never turn it on.

The app only believes this from the window that opened before a chat began to work, since after that a program of the
model could be running. A window or tab that opens later says so: close harnassLLM, start it again, and turn it on
first. What a program writes into `settings.json` does not count, because the app signs these settings with a key from
the password store of your computer (`multi_agent_seal`). Without such a store, the mode is off again after each
start. With `serve --no-auth` it stays off. A line in the window says whenever it was turned on. A program that runs
with your own rights and goes after the app itself, such as by controlling your mouse, is not kept out by this.

Agents cannot ask you anything, so roles that change files need **Accept edits** or **Full access**. Side by side they
need Git 2.38 or newer and a project without uncommitted changes. Work that was not merged, for example after
**Cancel all**, stays on its branch until you press **Keep** or **Discard**.

**Warning**: every agent sends its own requests, so a task can cost many times more than with one model. You
set limits for the number of agents, how many run at once, tokens, time and the estimated spend. **The spend
limit is an estimate from the service's published prices, not a cap that the service enforces: the bill can end
up a little higher**, for example for requests that were already running when the limit was reached.

Before each request, the app holds back the most that it can cost. Where a service does not tell its prices, the spend
limit cannot count, and the app says so: then only the limits for tokens and time end a run.

What each agent used shows in its progress and in the analytics (`agents`), as a part of the chat's numbers and
never added to them twice.
