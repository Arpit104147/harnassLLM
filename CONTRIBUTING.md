# Contributing

Thank you for helping. Bug reports, ideas, better wording, skills and code are all welcome.

For anything bigger than a small fix, please open an issue first. That way nobody works on something that does not fit or that someone else is already doing.

## Set it up

You need Linux, [uv](https://docs.astral.sh/uv/) and Node.js 22.

```bash
git clone https://github.com/Arpit104147/harnassLLM.git
cd harnassLLM
uv sync --extra dev
npm --prefix frontend ci
```

Start the server and the interface in two terminals, then open the link that the first one prints:

```bash
uv run harnassllm serve --workspace .
```

```bash
npm --prefix frontend run dev
```

## Where things are

| Folder | What is in it |
|---|---|
| `backend/harnass/engine` | The loop that talks to the model, prompts, skills |
| `backend/harnass/engine/turn` | One message from its beginning to its end, in small steps. Begin to read in `run.py` |
| `backend/harnass/runtime` | The built-in engine: models on disk, load settings, llama.cpp |
| `backend/harnass/permissions` | What the model may do, and when it has to ask |
| `backend/harnass/server` | The API for the interface, one `routes_…` file for each subject |
| `backend/harnass/builtin_skills` | Skills that come with the app |
| `frontend/src/features` | The screens |
| `tests`, `frontend/src/__tests__`, `frontend/e2e` | Tests |
| `installer` | Building the `.deb` and the AppImage |

## Run the tests

```bash
uv run ruff check .
```

```bash
uv run pytest -q
```

```bash
npm --prefix frontend run build && npm --prefix frontend test
```

```bash
npx --prefix frontend playwright install chromium
npm --prefix frontend run test:e2e
```

On a slow computer, things go wrong that never do on a quick one. `E2E_SLOW_MS=400 npm --prefix frontend run test:e2e` lets every answer of the backend wait 400 ms, which finds them.

A test that measures how long something takes gets the tag `@speed`. These run last, one by one, so that no other test takes the computer's time. `npm --prefix frontend run test:e2e -- --project=speed --no-deps` runs only them.

The pictures in the README come from the same demo server: `npm --prefix frontend run pictures`.

No model is needed. The tests use a scripted model and a stand-in for llama.cpp. GitHub runs all of them on every pull request.

Tests of the model's browser use the Chrome, Chromium, Edge or Brave of your computer, or the one that `HARNASS_BROWSER` names, and are left out without one. With `HARNASS_BROWSER_TESTS=required`, as on GitHub, that is a failure.

## What makes a change easy to accept

- **One thing per pull request.** Mention other problems you find instead of fixing them on the way.
- **A test that fails without your change.** For a bug, start with that test.
- **Few tokens.** People run this on laptops, where every token the model reads costs time. Do not make prompts, tool descriptions or skills longer without showing that answers get better.
- **Plain words in the interface.** Short sentences, no jargon, and say what someone can do when something goes wrong.
- **Usable by everyone.** New buttons need a name, everything works with the keyboard, and colours come from `frontend/src/styles/theme.css`. See [ACCESSIBILITY.md](ACCESSIBILITY.md).
- **Careful tests.** Never send a dangerous command to the real terminal in a test. Give it only to the rules in `backend/harnass/permissions`.

Commit messages start with a type and a place, such as `fix(engine): explain a missing model file`.

After you changed the API, update the interface's types:

```bash
npm --prefix frontend run gen:types
```

## Add a skill

A skill is a folder in `backend/harnass/builtin_skills` with a `SKILL.md` in the [open format](https://agentskills.io/specification). The folder has the same name as the skill. Under `metadata` it has a short `title` for the interface, and says in which `group` it is shown, if it works in `code`, `chat` or `any` mode, and if it `changes` files.

- **Say only what a small model would otherwise forget.** At most 115 tokens. The tests check this.
- **Show the app when it fits.** Add a part with the name of the skill to `backend/harnass/builtin_skills/examples.txt`, with at least five messages, better thirty. Write them the way people type, short ones and long ones. The line `words:` has typical words and short phrases. The app compares every message with this file, so built-in skills need no `triggers`. Those are for the skills people write for themselves.
- **Add other messages to `evals/skill_messages.py`,** so the tests show that the right skill is chosen. Do not copy them into the examples, or the test proves nothing.
- **Does the app misread words such as "don't change …"?** Add the message to `evals/no_changes.py`, under what the person really wants.

`uv run harnassllm eval --tune` shows how many messages get the right skill, and which do not. If a message gets a wrong skill, one more line in the examples usually helps.

## License

Your contribution is published under the [MIT license](LICENSE) of this project. Please follow the [code of conduct](CODE_OF_CONDUCT.md).
