# What is new to set in 0.9.4

Every new part is off where it costs time or money, and nothing needs a new model or a download. Settings saved
by 0.9.3 load unchanged, and so do saved chats and long jobs.

Names in `code` are the keys in `settings.json`. **Added in 0.9.4 phase N** says which part of the upgrade a thing
came with.

## Every new setting

"File only" means that there is no switch: close the app, write the key into `settings.json` and start it again.

| Setting | Default | Where to change it | What it does |
|---|---|---|---|
| `lsp_enabled` | on | Settings, General | Uses language servers that are already installed (phase 2) |
| `lsp_idle_seconds` | 300 | File only | A language server that nobody asked for so long ends (phase 2) |
| `retrieval_context` | on | Settings, General | In Code, names a few places in the project that fit a question (phase 3) |
| `constrained_tool_calls` | off | Settings, General: Exact tool calls | `auto` asks LM Studio and the built-in engine to keep calls to their form (phase 5) |
| `adaptive_reasoning` | off | Settings, General | The app chooses how much the model thinks where you left it open (phase 7) |
| `mutation_testing` | off | Settings, General: Test the tests with small mistakes | `deep`: at Deep and Extreme checks. `extreme`: only at Extreme (phase 9) |
| `mutation_max_mutants` | 20 | File only | So many small mistakes are tried in one run (phase 9) |
| `mutation_max_seconds` | 300 | File only | How long one such run may take (phase 9) |
| `browser_evidence` | off | File only. Deep and Extreme checks turn it on by themselves | What the browser found counts in the checks (phase 10) |
| `browser_gpu` | off | Settings, General | The model's browser draws with the graphics card, for real frame numbers (phase 10) |
| `multi_agent_enabled` | off | Settings, Multi-Agent Mode, after its warning | Several agents at a service work on one goal (phase 11) |
| `multi_agent_confirmed` | empty | Kept by the app | When you accepted the warning (phase 11) |
| `multi_agent_mode` | sequential | Settings, Multi-Agent Mode | `sequential`: in turn. `parallel`: side by side (phase 11) |
| `multi_agent_max_agents` | 4 | Settings, Multi-Agent Mode | Most agents in one run (phase 11) |
| `multi_agent_max_parallel` | 2 | Settings, Multi-Agent Mode | Most agents at the same time (phase 11) |
| `multi_agent_max_tokens` | 200,000 | Settings, Multi-Agent Mode | Tokens of one run (phase 11) |
| `multi_agent_max_cost` | 1.0 | Settings, Multi-Agent Mode | Estimated spend of one run, in the currency of the service (phase 11) |
| `multi_agent_max_minutes` | 30 | Settings, Multi-Agent Mode | Minutes of one run (phase 11) |

An older setting has a new value: `auto_rollover_strategy` can be `smart_compress` (phase 6, see below).

## Context: five ways to shorten a long chat

When a chat grows past the limit, the app can do one of five things. Choose it under **Settings, Long chats**, or for
one chat under **Details, Context**. In `harnassllm chat`, type `/rollover archive`, `fast`, `smart`, `ask` or `off`.

| Choice | Setting | What happens |
|---|---|---|
| Automatically archive | `rollover_mode` = `auto`, `auto_rollover_strategy` = `archive` (the default) | Older messages go to the archive, word for word. The model can look them up |
| Automatically fast compress | `rollover_mode` = `auto`, `auto_rollover_strategy` = `fast_compress` | As above, and the app writes a short summary itself, without asking the model |
| Automatically smart compress | `rollover_mode` = `auto`, `auto_rollover_strategy` = `smart_compress` (**added in 0.9.4 phase 6**) | The model of the chat writes the summary. This is one more request each time: on a laptop it takes time, at a service it costs money. When it fails, the app writes a short one itself |
| Remind me first | `rollover_mode` = `ask` | The app says once in a message that the chat got long, with the three ways as buttons |
| Do nothing | `rollover_mode` = `off` | Nothing is shortened. When the model can hold no more, the app says so |

The three automatic ways also work inside one long message and in long jobs, between two steps: long results of tools go
into a file first, and when that is not enough, the first steps of the message go to the archive with a summary in their
place. With **Remind me first** and **Do nothing**, a long job pauses when the chat is full and asks. No model is asked
for a summary there, whatever `auto_rollover_strategy` says. A headless `harnassllm run` has nobody to ask, so there
the older messages are archived in that case, without a model.

Where the limit is: `soft_token_cap` (10,000 tokens) for models on this computer, `online_token_cap` for models at
a service (0: the app decides). `rollover_keep_recent_turns` (2) messages always stay. Phase 6 also shares out the
model's real context size in one budget. It counts for a model that holds less than 16,384 tokens: there, skills,
found code, memory, requirements, the list of tasks and the results of tools each keep to a share of their own. With
more room nothing changes. Each shortening shows the size before and after, and the analytics keep both: see **Details,
Usage**, or the benchmark guide.

## Code lookups

- **Language servers (LSP)**: `lsp_enabled` (on, **added in 0.9.4 phase 2**). An idle server stops after
  `lsp_idle_seconds`. The app uses only servers that are already installed (pyright or pylsp, typescript-language-server,
  gopls, rust-analyzer, clangd). It never installs one. Without them, everything works as in 0.9.3. At most 3 run at
  once, for all projects together; the one that was not asked for the longest time ends first. A Python server is told
  where the packages of the project's `.venv` or `venv` lie (or of the environment named in `.vscode/settings.json`, or
  the active one). The Python of the project is not started for that.
- **Code retrieval**: one search over the code map (Graphify), language-server symbols and a word index that is
  updated by file hash (**added in 0.9.4 phase 3**). It does not search by meaning (embeddings), but it knows common
  words for the same thing, and it reads comments and the text at the top of a file. The files are read beside the
  answer: a message waits at most 0.3 s for the search, also in a big project, and Explore says when it does not know
  all files yet. While a model on this computer reads or answers, the reading waits.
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

When the app keeps something from what you write, or a proven repair, the chat says so in one line below that message:
"Remembered for this project: ..." or "Remembered for all projects: ...", with **Undo**. Undo takes back exactly that
memory and brings back what it had replaced, also after a restart, as long as you have not changed the memory since.
When the code of a pinned note about code changed, one line asks once for each change whether the note is **Still true**
or to **Remove** it; until then the model still gets it. The model never reads these lines. In `harnassllm chat`, type
`/memory undo`, `/memory true` or `/memory remove`.

## Tool calls

Tool validation and constrained calls (**added in 0.9.4 phase 5**): every call is checked against the tool's
schema (name, required arguments, types). Harmless format mistakes are fixed, a missing argument that could
destroy something is never guessed. With `constrained_tool_calls` = `auto`, LM Studio and the built-in engine are asked
for calls that must follow the schema. This can slow small models, so it is off.

## Reasoning suggestions

**Added in 0.9.4 phase 7**: the app suggests how much the model should think, from the size of the task, the
model, the context, the speed of this computer, earlier errors and the budget. Open the menu next to the message box,
and the effort that fits what you have written so far is marked there. A tooltip says why. A short but hard question,
such as why something crashes, counts like a normal task. The mark changes nothing. The suggested effort is used where you pick **Auto** there, and with `adaptive_reasoning` also in chats without a chosen
effort. An effort you chose is never changed.

## Long jobs: task order

**Added in 0.9.4 phase 8**: a task of a long job can wait for others (`depends_on`). It shows as blocked until
they are done, and the next task is chosen from the ready ones. Jobs saved by 0.9.3 have no such links and run
as before.

While the job does not run, you can set by hand what a task waits for: the hourglass in its row shows a box for each
other task. A circle is refused with the reason. With no box ticked in the whole list, the tasks go one after the other.
**Skip this task** leaves out a blocked task: it counts as finished then, so the tasks that wait for it go on without
it. When you untick the last box after a failure, the freed task goes on although the other one failed.

## Checks of the work

- `verification_level`: `auto`, `fast`, `balanced` (the default), `deep` or `extreme`, and the repair limits
  `repair_max_tries`, `repair_max_minutes`, `repair_max_tokens`, `repair_max_cost` (0: the level decides). They came
  after the release of 0.9.3, before the parts listed above.
- **Mutation testing** (**added in 0.9.4 phase 9**, off, see `mutation_testing`): the app changes the code on purpose
  in a copy (a flipped condition, another operator) and looks whether the tests notice. The real files are never
  touched. It is slow on a laptop, so it runs once in an answer and last, when no other check sends the model back to
  work. **Try small mistakes now** under **Details, Changes** starts it by hand for all code the chat has changed,
  whatever the setting says. It asks before it runs where a run of the tests would ask, and its result stays with the chat.
- **Browser checks** (**added in 0.9.4 phase 10**): at Deep, what the browser finds becomes a step of the checks.
  Frame numbers say whether they come from a real graphics card or from software drawing. `page_check` (on) is from
  0.9.3. `browser_tool` (off) came after it.

## Multi-Agent Mode (models at a service only)

**Added in 0.9.4 phase 11**, off: `multi_agent_enabled`, which needs `multi_agent_confirmed`. Before it is on, the app
shows this and waits until you accept it:

> **WARNING — HIGH API CREDIT CONSUMPTION**
>
> Multi-Agent Mode may significantly increase API credit usage, token consumption and execution costs by running multiple independent AI agents. Enable this feature only if you understand and accept the additional costs.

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

Tasks that run side by side can be typed, one per line, or taken from the long job of the chat: **Use the ready tasks of
the long job** fills them in, and what the agents finish is ticked there. Before you press **Start agents** you see each
task, can leave it out, and choose its role, its files and which other task it waits for. Filling in starts nothing and
asks no model.

When a run has ended, also after a cancel or an error, the chat shows what came of it: each agent, how it ended, its last
words, the files it changed, where work waits that was not merged, and what the run took. The app writes this itself. The
model of the chat reads it with your next question, marked as coming from agents and not from you.

**Warning**: every agent sends its own requests, so a task can cost many times more than with one model. You
set limits for the number of agents, how many run at once, tokens, time and the estimated spend. **The spend
limit is an estimate from the service's published prices, not a cap that the service enforces: the bill can end
up a little higher**, for example for requests that were already running when the limit was reached.

Before each request, the app holds back the most that it can cost. Where a service does not tell its prices, the spend
limit cannot count, and the app says so: then only the limits for tokens and time end a run.

What each agent used shows in its progress and in the analytics (`agents`), as a part of the chat's numbers and
never added to them twice.
