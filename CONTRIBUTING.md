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
| `backend/harnass/runtime` | The built-in engine: models on disk, load settings, llama.cpp |
| `backend/harnass/permissions` | What the model may do, and when it has to ask |
| `backend/harnass/server` | The API for the interface |
| `backend/harnass/builtin_skills` | Skills that come with the app |
| `frontend/src/features` | The screens |
| `tests`, `frontend/src/__tests__`, `frontend/e2e` | Tests |

## Run the tests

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

No model is needed. The tests use a scripted model and a stand-in for llama.cpp. GitHub runs all of them on every pull request.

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

A skill is a folder in `backend/harnass/builtin_skills` with a `SKILL.md` in the [open format](https://agentskills.io/specification).

- Say only what a small model would otherwise forget. At most 115 tokens.
- Put the words people really use into `triggers`. An exclamation mark makes a word count more.
- Add a few realistic messages to `evals/skill_messages.py`, so the tests show that the right skill is chosen.

## License

Your contribution is published under the [MIT license](LICENSE) of this project. Please follow the [code of conduct](CODE_OF_CONDUCT.md).
