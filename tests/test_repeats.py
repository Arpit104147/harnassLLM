"""A model that writes the same lines over and over is stopped, and what was good is kept."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.repeats import Brake, mend_call, repeated, without_repeats
from harnass.models import LoadedModelInfo
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app


_TEST = "    def test_mode_with_tie(self):\n        self.assertEqual(summary([1, 2, 2, 3, 3])['mode'], 2)\n\n"
_FILE = "import unittest\n\nfrom stats import summary\n\n\nclass SummaryTest(unittest.TestCase):\n    def test_one(self):\n        self.assertEqual(summary([4])['mean'], 4)\n\n"


def test_a_loop_is_noticed_early_and_kept_once() -> None:
    text = _FILE + _TEST * 60
    brake, read = Brake(), 0
    for i in range(0, len(text), 7):
        read = i
        if brake.loops("answer", text[i : i + 7]):
            break
    assert read < len(_FILE) + 11 * len(_TEST)
    kept = without_repeats(text[:read])
    assert kept.count("test_mode_with_tie") in (1, 2) and kept.startswith(_FILE)
    compile(kept, "test", "exec")
    one_line = "The answer is " + "and so on and on we go again " * 40
    assert without_repeats(one_line).count("and so on") <= 2


def test_names_that_grow_are_a_loop_too() -> None:
    """What Qwen 4B really wrote: every test had a longer name than the one before."""
    grown = "".join(f"    def test_mode{'_and_different_modes' * n}(self):\n        self.assertEqual(summary([1, 2, 2])['mode'], {n})\n\n" for n in range(1, 40))
    brake, read = Brake(), 0
    for i in range(0, len(grown), 5):
        read = i
        if brake.loops("answer", _FILE + grown[: i + 5] if not i else grown[i : i + 5]):
            break
    assert read < len(grown) / 3
    kept = without_repeats(_FILE + grown[:read])
    compile(kept, "test", "exec")
    assert 4 < kept.count("def test_mode") < 14


@pytest.mark.parametrize(
    "text",
    [
        "names = [" + '"not available", ' * 30 + "]",
        "| nothing here " * 30 + "|",
        "\n".join(f"| {n} | Row number {n} | {n * n} |" for n in range(200)),
        "\n".join(f"    def test_number_{n}(self):\n        self.assertEqual(square({n}), {n * n})\n" for n in range(60)),
        "| --- | --- | --- | --- |\n" * 2 + "-" * 900,
        "." * 2_000,
        "\n" * 1_000,
        "<div class='cell'></div>\n" * 5,
        "0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,\n" * 60,
        "A normal text that says something new in every sentence. " * 2 + "And then it ends here.",
    ],
)
def test_what_only_looks_alike_is_no_loop(text: str) -> None:
    assert repeated(text) is None and without_repeats(text) == text


def test_only_files_are_finished_and_never_commands() -> None:
    raw = json.dumps({"path": "test_stats.py", "old": "", "new": _FILE + _TEST * 40})[:-60]
    deltas = [{"index": 0, "id": "a", "function": {"name": "edit", "arguments": raw[:900]}}, {"index": 0, "function": {"arguments": raw[900:]}}]
    mended = mend_call(deltas, frozenset({"edit"}))
    assert mended and len(mended) == 1 and mended[0]["id"] == "a"
    arguments = json.loads(mended[0]["function"]["arguments"])
    assert arguments["path"] == "test_stats.py" and arguments["new"].count("test_mode_with_tie") in (1, 2)
    compile(arguments["new"], "test", "exec")
    deltas[0]["function"]["name"] = "run"
    assert mend_call(deltas, frozenset({"edit"})) is None


class _Loops(BaseProviderAdapter):
    """Falls into a loop in its first answers."""

    def __init__(self, *answers: tuple[str, str]) -> None:
        self.answers, self.requests, self.written = list(answers), [], 0

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        self.requests.append(request)
        kind, text = self.answers.pop(0) if self.answers else ("text", "Done.")
        for i in range(0, len(text), 30):
            self.written += 30
            await asyncio.sleep(0)
            piece = text[i : i + 30]
            if kind == "text":
                yield ProviderStreamChunk(content_delta=piece)
            elif kind == "thinking":
                yield ProviderStreamChunk(thinking_delta=piece)
            else:
                yield ProviderStreamChunk(tool_call_deltas=[{"index": 0, **({"id": "c1"} if not i else {}), "function": {**({"name": kind} if not i else {}), "arguments": piece}}])


async def _send(tmp_path: Path, model: _Loops, *, chat: bool = False) -> tuple[str, list]:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "global", auto_index_graph=False)
    app = create_app(config, adapter_overrides={ProviderType.LM_STUDIO: model})
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        session = (await c.post("/sessions", json={"active_model_id": "m", "chat_only": chat, "terminal_mode": "accept_edits", **({} if chat else {"workspace_root": str(tmp_path)})})).json()["id"]
        events = (await c.post(f"/sessions/{session}/chat", json={"message": "write tests for stats.py"})).text
        return events, [r.message for r in await app.state.store.get_all_messages(session)]


async def test_a_file_survives_a_loop(tmp_path: Path) -> None:
    (tmp_path / "stats.py").write_text("def summary(numbers):\n    return {}\n")
    call = json.dumps({"path": "test_stats.py", "old": "", "new": _FILE + _TEST * 200})
    model = _Loops(("edit", call))
    _, messages = await _send(tmp_path, model)
    written = (tmp_path / "test_stats.py").read_text()
    assert written.startswith(_FILE) and written.count("test_mode_with_tie") in (1, 2)
    assert model.written < 2_500 < len(call)  # the rest was never waited for
    told = next(m.content for m in messages if m.role == "tool")
    assert "You wrote the same lines again and again" in told and messages[-1].content == "Done."


async def test_an_answer_in_a_loop_is_cut_and_the_user_is_told(tmp_path: Path) -> None:
    text = "Here is the list.\n" + "- Think about the next step of the plan\n" * 200
    events, messages = await _send(tmp_path, _Loops(("text", text)), chat=True)
    assert '"stopped_by": "repeats"' in events and "again and again" in messages[-1].content
    answer = next(m.content for m in messages if m.role == "assistant")
    assert answer.startswith("Here is the list.") and answer.count("next step") <= 2


async def test_a_command_in_a_loop_is_not_run(tmp_path: Path) -> None:
    call = json.dumps({"command": "echo start; " + "echo hello again my friend; " * 200})
    _, messages = await _send(tmp_path, _Loops(("run", call)))
    assert "this call was not run" in next(m.content for m in messages if m.role == "tool")
    assert messages[-1].content == "Done."


async def test_thinking_in_a_loop_is_asked_once_more(tmp_path: Path) -> None:
    model = _Loops(("thinking", "Wait, I should think about this once more. " * 200))
    _, messages = await _send(tmp_path, model)
    assert model.written < 2_500 and messages[-1].content == "Done." and len(model.requests) == 2


async def test_in_the_middle_of_work_it_may_go_on_once(tmp_path: Path) -> None:
    talk = ("text", "The mode is wrong. " + "I will fix the mode in the next step now. " * 100)
    model = _Loops(talk, ("text", "It is fixed."))
    events, messages = await _send(tmp_path, model)
    assert messages[-1].content == "It is fixed." and '"stopped_by"' not in events
    assert "You wrote the same lines again and again" in str(model.requests[1].messages[-1]["content"])
    # The second time, it begins again without these lines in front of it. But not for ever
    model = _Loops(talk, talk, ("text", "It is fixed."))
    events, messages = await _send(tmp_path, model)
    assert messages[-1].content == "It is fixed." and '"stopped_by"' not in events
    assert "I will fix the mode" not in str(model.requests[2].messages)
    events, _ = await _send(tmp_path, _Loops(talk, talk, talk, talk))
    assert '"stopped_by": "repeats"' in events and "It had a fresh start before that." in events


async def test_an_edit_that_changes_nothing_is_no_success(tmp_path: Path) -> None:
    """What Qwen 4B sent seven times: its text ended at the first quote that it had not escaped."""
    file = tmp_path / "test_cart.py"
    file.write_text('class CartTest:\n    def test_total(self):\n        self.check([{"price": 10}])\n')
    same = "        self.check([{"
    _, messages = await _send(tmp_path, _Loops(("edit", json.dumps({"path": "test_cart.py", "old": same, "new": same}))))
    told = next(m.content for m in messages if m.role == "tool")
    assert "Nothing changed, because old and new are the same" in told and "use ' in your new lines" in told
    assert "such as `def test_total(self):`" in told and "Edited" not in told


async def test_a_change_that_is_done_already_is_not_an_unknown_line(tmp_path: Path) -> None:
    (tmp_path / "cart.py").write_text("def total(result, discount):\n    return result - discount * result / 100\n")
    again = json.dumps({"path": "cart.py", "old": "    return result - discount\n", "new": "    return result - discount * result / 100\n"})
    _, messages = await _send(tmp_path, _Loops(("edit", again)))
    told = next(m.content for m in messages if m.role == "tool")
    assert "This is done already: the file has the new text in line 2" in told and "still missing" in told


_CARD = '    <div class="card">\n      <img src="placeholder.png" alt="Product">\n      <h3>Product name</h3>\n      <p>A short text.</p>\n    </div>\n'
_PAGES = {
    "eight cards": _CARD * 8,
    "nine long cards": _CARD.replace("card", "card rounded-lg border bg-white p-4 shadow-sm hover:shadow-md transition " * 4) * 9,
    "a chess board": '  <div class="square"></div>\n' * 64,
}


@pytest.mark.parametrize("middle", _PAGES.values(), ids=_PAGES)
@pytest.mark.parametrize("kind", ["edit", "text"])
async def test_a_page_may_hold_the_same_card_many_times(tmp_path: Path, kind: str, middle: str) -> None:
    """The file had one card, and nothing of what came after them."""
    page = f'<!doctype html>\n<body>\n  <div class="grid">\n{middle}  </div>\n  <footer>Contact us</footer>\n</body>\n'
    said = json.dumps({"path": "index.html", "old": "", "new": page}) if kind == "edit" else page
    _, messages = await _send(tmp_path, _Loops((kind, said)))
    assert ((tmp_path / "index.html").read_text() if kind == "edit" else messages[1].content + "\n") == page


@pytest.mark.parametrize("block", ["</div>\n", _CARD, _CARD * 8], ids=["ends", "cards", "whole grids"])
async def test_a_page_in_a_loop_is_still_stopped(tmp_path: Path, block: str) -> None:
    call = json.dumps({"path": "index.html", "old": "", "new": "<!doctype html>\n<body>\n" + block * 3_000})
    model = _Loops(("edit", call))
    _, messages = await _send(tmp_path, model)
    assert model.written < 14_000 and (tmp_path / "index.html").read_text().startswith("<!doctype html>\n<body>\n")
    assert "You wrote the same lines again and again" in next(m.content for m in messages if m.role == "tool")
