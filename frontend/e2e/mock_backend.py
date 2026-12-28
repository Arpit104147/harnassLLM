"""Live local harnassLLM FastAPI daemon backed by a deterministic scripted provider for Playwright E2E tests."""

from __future__ import annotations

import asyncio
import atexit
from collections.abc import AsyncIterator
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

from starlette.types import ASGIApp, Receive, Scope, Send
import uvicorn

# The code of this checkout, also when another copy is installed
sys.path[:0] = [str(Path(__file__).resolve().parents[2] / part) for part in ("backend", "")]
from tests.fakes import cloud, llama_server
from tests.fakes.animation_model import answer as animation_answer
from tests.fakes.github import FakeGitHub
from tests.fakes.hub import FakeHub
from tests.fakes.models import chat_model, model_bytes, write_model
from tests.fakes.research_demo import DemoWeb, research_answer

# Keep sandbox / E2E config cleanly isolated inside /tmp
_TMP_ROOT = Path(tempfile.mkdtemp(prefix="harnass_e2e_"))
atexit.register(lambda: shutil.rmtree(_TMP_ROOT, ignore_errors=True))

_WS = _TMP_ROOT / "workspace"
_WS.mkdir(parents=True, exist_ok=True)
(_WS / "src").mkdir(parents=True, exist_ok=True)
for _name in ("app", "other", "third"):  # one file per test, because tests run side by side
    (_WS / "src" / f"{_name}.py").write_text(
        "VERSION = 1\n\n\ndef greet(name: str) -> str:\n    return f'hello {name}'\n",
        encoding="utf-8",
    )
(_WS / "README.md").write_text("# harnassLLM E2E Workspace\n", encoding="utf-8")
(_WS / "AGENTS.md").write_text(
    "# How we work here\n\n- Run the tests with `make test` before you say that something works.\n"
    "- Prices are in cents.\n",
    encoding="utf-8",
)

_WS_TWO = _TMP_ROOT / "workspace_two"
_WS_TWO.mkdir(parents=True, exist_ok=True)
(_WS_TWO / "README.md").write_text("# Secondary E2E Workspace\n", encoding="utf-8")

# A project of its own for the long job, because going back changes all files in it
_NOTES = _TMP_ROOT / "notes"
_NOTES.mkdir()
(_NOTES / "notes.py").write_text('def add(notes: list[str], text: str) -> None:\n    notes.append(text)\n', encoding="utf-8")
(_NOTES / "test_notes.py").write_text(
    """import importlib.util
import unittest


class Notes(unittest.TestCase):
    def test_add(self):
        from notes import add

        notes = []
        add(notes, "milk")
        self.assertEqual(notes, ["milk"])

    def test_unknown_number(self):
        if importlib.util.find_spec("done") is None:
            self.skipTest("There is no such command yet")
        from done import done

        self.assertIn("no note", done([], 3))
""",
    encoding="utf-8",
)

# Models for the built-in engine. The files are nearly empty, but look their size
_MODELS = _TMP_ROOT / "models"
_THINKING = "{{ messages[-1].content }}{% if enable_thinking is defined and not enable_thinking %}.{% endif %}"
for _publisher, _repo, _quant, _gigabytes, _facts in (
    ("demo", "Tiny-Talker-3B", "Q4_K_M", 2.1, {"general.size_label": "3B", "tokenizer.chat_template": _THINKING}),
    ("demo", "Big-Builder-35B-A3B", "UD-Q4_K_XL", 21.7, {"general.size_label": "35B", "llama.expert_count": 64, "llama.expert_used_count": 8}),
    ("demo", "Night-Owl-7B", "Q4_K_M", 2.0, {"general.size_label": "7B"}),
    ("demo", "Huge-Thinker-200B", "Q4_K_M", 200.0, {"general.size_label": "200B"}),  # more than any memory
    ("demo", "Word-Finder", "F16", 0.3, {"general.size_label": "137M", "general.architecture": "nomic-bert"}),
):
    _file = write_model(_MODELS / _publisher / f"{_repo}-GGUF" / f"{_repo}-{_quant}.gguf", chat_model(**_facts))
    os.truncate(_file, int(_gigabytes * 1e9))  # takes no space on the disk

# Models on a stand-in for Hugging Face. Only the small ones have real files behind them
_HUB = FakeHub().start()
_HUB.bytes_per_second = 3_000_000
_CARD = """---
license: apache-2.0
---
<div align="center"><img src="https://example.com/logo.png" alt="logo"><h1>{name}</h1></div>

{name} is a small model for chatting and for using tools on a normal laptop. It was made for tests.

## Highlights

- **Fast:** answers at about 12 words per second without a graphics card.
- **Pictures:** understands screenshots, charts and photos.
- **Long texts:** reads up to 32,768 tokens.

| Test | Score |
|---|---|
| Everyday questions | 71 % |
| Simple tools | 64 % |

```bash
llama-server --model model.gguf
```
"""


def _offer(repo: str, name: str, sizes: dict[str, float], *, real: str = "", total: float = 3e9, **facts: object) -> None:
    """Add a model to the stand-in. `real` is the version that can really be downloaded."""
    files: dict[str, bytes | int] = {path: int(gigabytes * 1e9) for path, gigabytes in sizes.items()}
    if real:
        files[real] = model_bytes(chat_model(**{"tokenizer.chat_template": _THINKING}), padding=12_000_000)
    _HUB.add(repo, files, card=_CARD.format(name=name), gguf={"total": total}, **facts)


_SHARED = "Pocket-Helper-4B"
_offer(
    f"demo/{_SHARED}-GGUF",
    "Pocket Helper",
    {f"{_SHARED}-{q}.gguf": s for q, s in {
        "UD-IQ2_M": 1.6, "Q3_K_M": 2.1, "Q5_K_M": 2.9, "Q6_K": 3.4, "Q8_0": 4.3, "BF16": 8.1,
    }.items()} | {f"dflash-{_SHARED}-Q8_0.gguf": 0.4, f"MTP/mtp-{_SHARED}-Q4_0.gguf": 0.3},
    real=f"{_SHARED}-Q4_K_M.gguf",
    downloads=1_204_331, likes=913, lastModified="2026-12-20T08:00:00.000Z",
    tags=["gguf", "license:apache-2.0", "base_model:quantized:demo-lab/Pocket-Helper-4B"],
)
_offer("demo/Night-Reader-3B-GGUF", "Night Reader", {}, real="Night-Reader-3B-Q4_0.gguf", downloads=48_200, likes=77,
       lastModified="2026-12-02T08:00:00.000Z")
_offer("lab-seven/Bright-Coder-9B-GGUF", "Bright Coder", {
    "Bright-Coder-9B-Q4_K_M.gguf": 5.6, "Bright-Coder-9B-Q8_0.gguf": 9.6, "mmproj-F16.gguf": 0.9,
}, total=9e9, downloads=310_552, likes=1_204, lastModified="2026-11-20T08:00:00.000Z")
_offer("lab-seven/Quiet-Giant-400B-GGUF", "Quiet Giant", {"Quiet-Giant-400B-Q4_K_M.gguf": 230.0}, total=400e9,
       downloads=9_100, likes=2_310, lastModified="2026-12-21T08:00:00.000Z")
_offer("old-house/Signed-Only-7B-GGUF", "Signed Only", {"Signed-Only-7B-Q4_0.gguf": 4.1}, total=7e9, gated="manual",
       downloads=20_400, likes=88, lastModified="2025-08-11T08:00:00.000Z")
_offer("studio/Paint-Box-GGUF", "Paint Box", {"Paint-Box-Q4_0.gguf": 6.0}, pipeline_tag="text-to-image")

_GLOBAL_CFG = _TMP_ROOT / ".global"
_GLOBAL_CFG.mkdir(parents=True, exist_ok=True)
os.environ["HARNASS_CONFIG_DIR"] = str(_GLOBAL_CFG)
# What the tests of the editor delete goes into a trash of their own, not into the user's
os.environ["XDG_DATA_HOME"] = str(_TMP_ROOT / "data")

from harnass.config import HarnessConfig, ProviderType
from harnass.models import LoadedModelInfo, ModelDialect
from harnass.providers.base import (
    BaseProviderAdapter,
    ProviderError,
    PromptProgress,
    ProviderRequest,
    ProviderStreamChunk,
)
from harnass.providers._streaming import diagnose_provider_error
from harnass.providers.openai_compat import OpenAICompatAdapter
from harnass.server import create_app, routes_cloud


_TREE = "kind: tree\nvalues: 50 30 70 20 40\ninsert: 45\n"


_WEB_PAGE = """<!doctype html>
<h1>Tip calculator</h1>
<p>Bill <input id="bill" value="50"> Tip in % <input id="tip" value="10" size="3"></p>
<button onclick="total.textContent = (bill.value * (1 + tip.value / 100)).toFixed(2)">Work it out</button>
<p>Total: <b id="total">0.00</b></p>"""
_BREADTH_FIRST = itertools.cycle(
    ("kind: tree\nvalues: 42 17 68\ninsert: 29", "kind: graph\nedges: A-B, A-C, B-D\nstart: A\nshow: breadth")
)


def _question(messages: list[dict]) -> tuple[str, int]:
    """Return the text of the latest user message and how many pictures it has."""
    content = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
    if isinstance(content, str):
        return content, 0
    texts = [part["text"] for part in content if part["type"] == "text"]
    return "\n".join(texts), len(content) - len(texts)


def _edit_target(text: str) -> str:
    """Return "app" for "edit app", or an empty string when no edit is asked for."""
    match = re.match(r"edit (app|other|third)\b", text.lower())
    return match[1] if match else ""


def _endless_call(text: str, step: int) -> dict[str, str] | None:
    """Return the next call of a model that never comes to an answer."""
    if text.startswith("read it again and again"):
        return {"path": "src/app.py"}
    if text.startswith("read line after line"):
        return {"path": "src/app.py", "start": step, "end": step}
    if text.startswith("read a file that is gone"):
        return {"path": "src/gone.py"}
    return None


# The tasks of the long job: title, details, the file that the model writes, and what it says then
_JOB = (
    (
        "Keep the notes in a file",
        "store.py with load() and save(). The notes are saved as JSON.",
        ("store.py", "import json\n\n\ndef load(path):\n    return json.loads(path.read_text())\n"),
        "Added store.py, which keeps the notes as JSON.",
    ),
    (
        "Find a word in all notes",
        "search.py with find(). Capital letters do not matter.",
        ("search.py", "def find(notes, word):\n    return [n for n in notes if word.lower() in n.lower()]\n"),
        "Added find(), which shows every note with a word.",
    ),
    (
        "Tick off a note",
        "done.py with done(). An unknown number gives a clear message.",
        ("done.py", "def done(notes, number):\n    return 'Error'  # 1\n"),  # the test wants more than that
        "Added done(), which ticks off a note.",
    ),
    (
        "Write the help text",
        "HELP.md with one example for each command.",
        ("HELP.md", "# Notes\n\n- `notes add milk` writes a note\n"),
        "Wrote HELP.md with one example for each command.",
    ),
)


def _use(tool: str, **arguments: str) -> ProviderStreamChunk:
    call = {"name": tool, "arguments": json.dumps(arguments)}
    return ProviderStreamChunk(
        tool_call_deltas=[{"index": 0, "id": f"call_{tool}", "function": call}],
        prompt_tokens=420,
        completion_tokens=40,
        finish_reason="tool_calls",
    )


_COUNTER = "Build a counter:\n- it starts at zero\n- a click adds one\n- it never goes below zero"
_COUNTER_STEPS = {  # what the app said last: the file that the model writes then, and its last words
    "Build a counter": ("let count = 0;\nexport const click = () => shwo(count + 1);\n", "The counter is finished."),
    "Checked the names": ("let count = 0;\nexport const click = () => { count += 1; };\n", "Repaired. Now it is finished."),
    "Compared with your task": (
        "let count = 0;\nexport const click = () => { count += 1; };\nexport const back = () => { count = Math.max(0, count - 1); };\n",
        "Now it never goes below zero.",
    ),
}


def _build_a_counter(asked: str, used_tool: bool) -> ProviderStreamChunk | None:
    """A model that writes a name wrong, forgets a rule, and repairs both when the app tells it."""
    if asked.startswith("You check finished work"):
        forgotten = "3 | DONE | counter.js | count = Math.max(0, count - 1)" if "Math.max" in asked else "3 | MISSING | nothing goes back"
        if "1. it never goes below zero" in asked:
            forgotten = forgotten.replace("3 |", "1 |")
        said = f"1 | DONE | counter.js | let count = 0;\n2 | DONE | counter.js | count += 1;\n{forgotten}"
        return ProviderStreamChunk(content_delta=forgotten if forgotten.startswith("1 |") else said, finish_reason="stop")
    for begin, (text, words) in _COUNTER_STEPS.items():
        if asked.startswith(begin):
            return ProviderStreamChunk(content_delta=words, finish_reason="stop") if used_tool else _use("edit", path="counter.js", new=text)
    return ProviderStreamChunk(content_delta="It runs.", finish_reason="stop") if asked.startswith("[Verify changes]") else None


# A message with four tasks. The model works through them and says at the end what it could not do
_FOUR_TASKS = (
    ("read", {"path": "src/app.py"}),
    ("edit", {"path": "src/cart.js", "new": "export const total = (items) => items.reduce((sum, i) => sum + i.price, 0);\n"}),
    ("edit", {"path": "tests/cart.test.js", "new": "import { total } from '../src/cart.js';\ntest('empty', () => total([]) === 0);\n"}),
    ("edit", {"path": "docs/README.md", "new": "# Shop\n\nStart it with a double click.\n"}),
)


def _four_tasks(step: int) -> ProviderStreamChunk:
    if step > len(_FOUR_TASKS):
        words = "The cart, its tests and the readme are finished. I could not deploy it, because there is no account."
        return ProviderStreamChunk(content_delta=words, finish_reason="stop")
    tool, arguments = _FOUR_TASKS[step - 1]
    call = {"index": 0, "id": f"call_task_{step}", "function": {"name": tool, "arguments": json.dumps(arguments)}}
    return ProviderStreamChunk(tool_call_deltas=[call], prompt_tokens=420, completion_tokens=40, finish_reason="tool_calls")


async def _work_on_job(asked: str, used_tool: bool) -> AsyncIterator[ProviderStreamChunk]:
    """Answer the messages of a long job. Sends nothing for any other message."""
    if asked.startswith("Turn a plan into a list"):
        tasks = [{"title": title, "details": details} for title, details, *_ in _JOB]
        yield ProviderStreamChunk(content_delta=json.dumps({"tasks": tasks}), finish_reason="stop")
    elif "Only plan now" in asked:
        yield ProviderStreamChunk(thinking_delta="First I look at what is there.")
        await asyncio.sleep(0.5)
        if not used_tool:
            yield _use("read", path="notes.py")
        else:
            plan = "The program can only add notes so far. This is my plan:\n\n"
            plan += "\n".join(f"{n}. {title}" for n, (title, *_) in enumerate(_JOB, start=1))
            yield ProviderStreamChunk(content_delta=plan, finish_reason="stop")
    elif tasks := re.findall(r"(?:^Task|(belongs to task)) \d of \d: (.+?)(?:\n|\. Then)", asked, re.M):
        failed, title = tasks[-1]  # what was said earlier may stand above it
        _, _, (path, text), result = next(job for job in _JOB if job[0].split()[-1] in title)
        if used_tool:
            yield ProviderStreamChunk(content_delta=result, prompt_tokens=480, completion_tokens=12, finish_reason="stop")
        elif not failed:
            if path == "search.py" and "done already" not in asked:  # slow, until it was paused once
                for word in ["The notes are a list, so I go through all of them. "] + ["Still looking. "] * 60:
                    yield ProviderStreamChunk(content_delta=word)
                    await asyncio.sleep(0.2)
            yield _use("edit", path=path, new=text)
        else:  # the tests failed. Something changes with every try, but it never gets right
            at = int((_NOTES / path).read_text()[-2])
            yield _use("edit", path=path, old=f"# {at}", new=f"# {at + 1}")


_LIST_OR_TUPLE = """Use a **list** when the items may change, and a **tuple** when they belong together and stay as they are.

| | List | Tuple |
|---|---|---|
| Written as | `[1, 2]` | `(1, 2)` |
| Can be changed | yes | no |
| Can be a key in a dictionary | no | yes, if its items can |

```python
shopping = ["bread", "milk"]
shopping.append("eggs")   # a list can grow

point = (3, 4)            # x and y always go together
x, y = point
```
"""


class _E2EMockAdapter(BaseProviderAdapter):
    """Deterministic multi-model streaming mock provider for browser E2E verification."""

    async def list_models(self) -> list[LoadedModelInfo]:
        return [
            LoadedModelInfo(
                model_id="google/gemma-4-26b-a4b-qat",
                provider=ProviderType.LM_STUDIO,
                context_length=16384,
                max_context_length=131072,
                dialect=ModelDialect.GEMMA4,
                is_loaded=True,
                approx_ram_gb=14.4,
                supports_vision=True,
            ),
            LoadedModelInfo(
                model_id="unsloth/inkling-2-mini",
                provider=ProviderType.LM_STUDIO,
                context_length=32768,
                max_context_length=131072,
                dialect=ModelDialect.INKLING_LOOP,
                is_loaded=True,
                supports_vision=False,
                capability_source="api",
                reasoning_levels=["minimal", "low", "medium", "high", "xhigh", "max"],
                default_reasoning_level="high",
            ),
            *(
                LoadedModelInfo(
                    model_id=model_id,
                    provider=ProviderType.LM_STUDIO,
                    max_context_length=131072,
                    is_loaded=False,
                )
                for model_id in (
                    "unsloth/qwen-agentworld-35b-a3b",
                    "huggingfaceswarms/smolswarm-9b",
                    "netprojects/nemotron-labs-cascade-3-30b-a3b",
                )
            ),
        ]

    async def health_check(self) -> bool:
        return True

    async def stream_chat(
        self,
        request: ProviderRequest,
        cancel_event: asyncio.Event | None = None,
    ) -> AsyncIterator[ProviderStreamChunk]:
        last_msg = request.messages[-1] if request.messages else {}
        role = str(last_msg.get("role", ""))

        if (step_of_research := research_answer(request)) is not None:
            await asyncio.sleep(0.25)
            yield ProviderStreamChunk(content_delta=step_of_research, finish_reason="stop")
            return

        asked, _ = _question(request.messages)
        if (drawn := animation_answer(asked)) is not None:
            await asyncio.sleep(float(os.environ.get("E2E_SLOW", "0.05")))
            yield ProviderStreamChunk(content_delta=drawn, finish_reason="stop")
            return
        if counter := _build_a_counter(asked, used_tool=role == "tool"):
            await asyncio.sleep(0.05)
            yield counter
            return
        worked = False
        async for chunk in _work_on_job(asked, used_tool=role == "tool"):
            if cancel_event is not None and cancel_event.is_set():
                return
            worked = True
            yield chunk
        if worked:
            return
        step = 1 + next((n for n, m in enumerate(reversed(request.messages)) if m.get("role") == "user"), 0) // 2
        if asked.lower().startswith("clean up the cart"):
            await asyncio.sleep(float(os.environ.get("E2E_SLOW", "0.1")))
            yield _four_tasks(step)
            return
        if endless := _endless_call(asked, step):
            yield ProviderStreamChunk(content_delta="Let me look. " if step == 1 else "")
            call = {"name": "read", "arguments": json.dumps(endless)}
            yield ProviderStreamChunk(
                tool_call_deltas=[{"index": 0, "id": f"call_{step}", "function": call}], finish_reason="tool_calls"
            )
            return

        # Handle tool-followup turns inside a single agent loop
        if role == "tool":
            tool_name = str(last_msg.get("name", ""))
            asked, _ = _question(request.messages)
            path = f"src/{_edit_target(asked)}.py"
            content = str(last_msg.get("content", ""))

            if tool_name == "read":
                yield ProviderStreamChunk(
                    thinking_delta=f"Changing {path}...",
                )
                await asyncio.sleep(0.02)
                yield ProviderStreamChunk(
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": "call_edit_1",
                            "function": {
                                "name": "edit",
                                "arguments": json.dumps(
                                    {"path": path, "old": "VERSION = 1", "new": "VERSION = 2"}
                                ),
                            },
                        }
                    ],
                    prompt_tokens=220,
                    completion_tokens=24,
                    finish_reason="tool_calls",
                )
                return

            if tool_name == "edit":
                if content.startswith("ERROR:") or "denied" in content.lower():
                    yield ProviderStreamChunk(
                        content_delta=f"Edit cancelled as requested: {content}",
                        prompt_tokens=260,
                        completion_tokens=16,
                        finish_reason="stop",
                    )
                else:
                    yield ProviderStreamChunk(
                        content_delta=f"Updated `{path}` cleanly.\n\n```python\nVERSION = 2\n```",
                        prompt_tokens=260,
                        completion_tokens=20,
                        finish_reason="stop",
                    )
                return

            if tool_name.endswith("_add"):
                yield ProviderStreamChunk(content_delta=f"The tool says: {content}", finish_reason="stop")
                return

        user_text, pictures = _question(request.messages)
        if pictures:
            yield ProviderStreamChunk(
                content_delta=f"I can see {pictures} picture.", finish_reason="stop"
            )
            return

        if "read this slowly" in user_text.lower():
            for step in range(1, 9):
                if cancel_event is not None and cancel_event.is_set():
                    return
                yield ProviderStreamChunk(
                    prompt_progress=PromptProgress(fraction=step / 8, seconds_left=8.0 - step)
                )
                await asyncio.sleep(0.35)
            yield ProviderStreamChunk(content_delta="All read.", finish_reason="stop")
            return

        if "Show this as a picture." in user_text or user_text.startswith("Show me how a search tree works"):
            for token in ["A search tree keeps smaller values on the left.\n\n```picture\n", _TREE, "```\n"]:
                yield ProviderStreamChunk(content_delta=token)
                await asyncio.sleep(0.02)
            yield ProviderStreamChunk(content_delta="", finish_reason="stop")
            return

        if "breadth first search" in user_text:  # like a small model, it copies an example at first
            block = next(_BREADTH_FIRST)
            yield ProviderStreamChunk(content_delta=f"Here it is.\n\n```picture\n{block}\n```\n", finish_reason="stop")
            return

        if "chart of this table" in user_text:
            if role == "tool":
                yield ProviderStreamChunk(content_delta="February was the best month, with 185.", finish_reason="stop")
                return
            code = (
                "import harnass_plot as hp\nrows = hp.load_table('sales.csv')\n"
                "hp.bar([r['month'] for r in rows], [r['sales'] for r in rows], title='Sales', filename='sales.svg')\n"
                "print('Total', sum(int(r['sales']) for r in rows))"
            )
            call = {"name": "analyze", "arguments": json.dumps({"code": code, "title": "Sales by month"})}
            yield ProviderStreamChunk(
                tool_call_deltas=[{"index": 0, "id": "call_chart", "function": call}], finish_reason="tool_calls"
            )
            return

        if "small web page" in user_text.lower():
            yield ProviderStreamChunk(content_delta=f"Here is the page.\n\n```html\n{_WEB_PAGE}\n```\n", finish_reason="stop")
            return

        if "formula test" in user_text:
            answer = "The area is \\(\\pi r^2\\), and:\n\n\\[ E = mc^2 \\]\n\nIt costs $5 and $10."
            yield ProviderStreamChunk(content_delta=answer, finish_reason="stop")
            return

        # A normal looking answer, for the pictures of the README
        if user_text.startswith("List or tuple"):
            yield ProviderStreamChunk(content_delta=_LIST_OR_TUPLE, finish_reason="stop")
            return

        if "device lost test" in user_text.lower():
            raise ProviderError(
                diagnose_provider_error(
                    "Engine error (500): decode() failed: vk::Device::waitForFences: ErrorDeviceLost"
                )
            )

        if "csharp" in user_text.lower():
            for token in ["Run ```dotnet run``` after this:\n\n", "```c#\n", "int x = 1;\n", "```\n\n## "]:
                yield ProviderStreamChunk(content_delta=token)
                await asyncio.sleep(0.02)
            yield ProviderStreamChunk(content_delta="Next steps", finish_reason="stop")
            return

        if "long answer" in user_text.lower():
            yield ProviderStreamChunk(content_delta="First half", finish_reason="length")
            return

        if "slow stream" in user_text.lower():
            yield ProviderStreamChunk(thinking_delta="Thinking before slow output...")
            for idx in range(30):
                if cancel_event is not None and cancel_event.is_set():
                    return
                await asyncio.sleep(0.15)
                if cancel_event is not None and cancel_event.is_set():
                    return
                yield ProviderStreamChunk(content_delta=f"chunk{idx} ")
            yield ProviderStreamChunk(
                prompt_tokens=140,
                completion_tokens=30,
                finish_reason="stop",
            )
            return

        # Only a session with a ticked tool of an MCP server can do this
        extra = next((t["function"]["name"] for t in request.tools if t["function"]["name"].endswith("_add")), None)
        if extra and (numbers := re.match(r"add (\d+) and (\d+)", user_text)):
            call = {"name": extra, "arguments": json.dumps({"a": int(numbers[1]), "b": int(numbers[2])})}
            yield ProviderStreamChunk(
                tool_call_deltas=[{"index": 0, "id": "call_extra", "function": call}], finish_reason="tool_calls"
            )
            return

        if target := _edit_target(user_text):
            yield ProviderStreamChunk(thinking_delta="Reading the file before editing...")
            await asyncio.sleep(0.02)
            yield ProviderStreamChunk(
                tool_call_deltas=[
                    {
                        "index": 0,
                        "id": "call_read_1",
                        "function": {
                            "name": "read",
                            "arguments": json.dumps({"path": f"src/{target}.py"}),
                        },
                    }
                ],
                prompt_tokens=160,
                completion_tokens=15,
                finish_reason="tool_calls",
            )
            return

        if "which index does postgresql use" in user_text.lower():
            yield ProviderStreamChunk(content_delta="A **B-tree**, unless you name another kind.", finish_reason="stop")
            return

        if "what is the gate code" in user_text.lower():
            answer = "The gate code for members is **4719**. It changes every spring."
            yield ProviderStreamChunk(content_delta=answer, finish_reason="stop", prompt_tokens=900, completion_tokens=18)
            return

        if "what is a search tree" in user_text.lower():
            answer = (
                "A binary search tree stores keys so every node's left subtree holds smaller values "
                "and its right subtree holds larger values. Searching, inserting, and deleting follow "
                "comparisons down from the root to the right spot."
            )
            yield ProviderStreamChunk(content_delta=answer, finish_reason="stop", prompt_tokens=120, completion_tokens=42)
            return

        # Default normal chat response with thinking + markdown + telemetry
        yield ProviderStreamChunk(thinking_delta="Checking workspace structure first.")
        await asyncio.sleep(0.03)
        for token in [
            "## Summary\n\n",
            "Active model is ",
            f"`{request.model_id}`",
            " with healthy workspace.\n\n",
            "```python\nprint('harnassLLM')\n```",
        ]:
            if cancel_event is not None and cancel_event.is_set():
                return
            await asyncio.sleep(0.02)
            yield ProviderStreamChunk(content_delta=token)

        yield ProviderStreamChunk(
            prompt_tokens=320,
            completion_tokens=28,
            finish_reason="stop",
        )


def main() -> None:
    os.environ["HARNASS_BROWSER"] = "off"  # the pages of these tests need no look in the browser of the person who runs them
    from harnass.runtime import hardware, official
    from harnass.runtime.process import EngineProcess

    # Made-up releases of llama.cpp, and the same computer wherever the tests run
    github = FakeGitHub()
    github.publish("b7", stable="v1.0.0", machine=hardware.machine_name())
    official.detect = lambda: hardware.Hardware(
        machine=hardware.machine_name(),
        chips=[hardware.Chip(vendor="intel", name="Intel Iris Xe")],
        vulkan=True,
    )
    cfg = HarnessConfig(
        workspace_root=_WS,
        global_config_dir=_GLOBAL_CFG,
        auto_index_graph=True,
        default_provider=ProviderType.LM_STUDIO,
        model_folders=[str(_MODELS)],
        custom_engines=[llama_server.__file__],
        default_engine=llama_server.__file__,
        hub_url=_HUB.url,
        releases_url=github.url,
        app_releases_url=f"{github.address}/app/latest",  # no newer version of the app
    )
    routes_cloud._client = cloud.client  # nobody on the internet is asked
    app = create_app(
        cfg,
        adapter_overrides={
            ProviderType.OPENAI_COMPAT: OpenAICompatAdapter(cfg, cloud.client()),
            ProviderType.LM_STUDIO: _E2EMockAdapter(),
            ProviderType.UNSLOTH_STUDIO: _E2EMockAdapter(),
        },
        research_web=DemoWeb(),
        auth_token="e2e-secret-token",
    )

    async def publish(build: str, version: str) -> None:
        github.publish(build, stable=version, machine=hardware.machine_name())

    app.add_api_route("/e2e/publish", publish, methods=["POST"])

    # What the engine was last started with, so that a test can see that the settings arrived
    started: list[str] = []
    start = EngineProcess.start

    async def noted_start(process: EngineProcess, *extra: str) -> None:
        if process._log_path.name == "engine.log":  # not a memory estimate
            started[:] = process.arguments
        await start(process, *extra)

    EngineProcess.start = noted_start

    async def engine_arguments() -> list[str]:
        return started

    app.add_api_route("/e2e/arguments", engine_arguments)
    port = int(os.environ.get("HARNASS_E2E_PORT", "18765"))
    uvicorn.run(_slowly(app), host="127.0.0.1", port=port, log_level="warning")


def _slowly(app: ASGIApp) -> ASGIApp:
    """Let every answer wait, as on a slow computer: E2E_SLOW_MS=400 npm run test:e2e finds what only works when it is quick."""
    wait = int(os.environ.get("E2E_SLOW_MS", "0")) / 1000

    async def slow(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] != "/health":
            await asyncio.sleep(wait)
        await app(scope, receive, send)

    return slow if wait else app


if __name__ == "__main__":
    main()
