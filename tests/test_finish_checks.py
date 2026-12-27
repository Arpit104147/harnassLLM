"""What the app looks at when the model says that it is finished, in a whole message."""

import asyncio
import os
from typing import Any

import pytest

from harnass.config import TerminalMode
from harnass.engine import page_check
from harnass.engine.finish_checks import FinishChecks
from harnass.engine.page_check import PageReport
from harnass.models import TEST_CHECK
from harnass.providers.base import ProviderStreamChunk
from tests.fakes.project import Project
from test_stopping_turns import _Engine, _tool_call

TASK = "Write game.js:\n- top speed is 9 km/h\n- a full tank lasts 3 minutes\n- the bag holds 100 litres"
SPEED, TANK, BAG = "export const TOP = 9;", "export const TANK = 3;", "export const BAG = 100;"


@pytest.fixture
async def shop(shop: Project) -> Project:
    shop.session = await shop.store.update_session_settings(shop.session.id, terminal_mode=TerminalMode.BYPASS)
    shop.cfg.verify_after_edit = False
    shop.loop.finish_checks = FinishChecks(shop.cfg, shop.layout, shop.session)
    return shop


def _says(text: str) -> list[ProviderStreamChunk]:
    return [ProviderStreamChunk(content_delta=text)]


def _writes(name: str, text: str, number: list[int] = [0]) -> list[ProviderStreamChunk]:
    number[0] += 1
    return [_tool_call("edit", f"w{number[0]}", path=name, new=text)]


async def _send(shop: Project, text: str, *steps: list, cancel: asyncio.Event | None = None) -> tuple[_Engine, list]:
    engine = _Engine(*steps)
    shop.loop.adapter = engine
    return engine, [e async for e in shop.loop.run_turn(session=shop.session, user_text=text, cancel_event=cancel)]


def _checks(events: list) -> list[tuple[bool, str]]:
    return [(e.data["good"], e.data["for_user"]) for e in events if e.type == "test_check"]


async def test_a_name_that_is_missing_goes_back_to_the_model(shop: Project) -> None:
    bad, good = "export const a = () => helper(1);\n", "const helper = (x) => x;\nexport const a = () => helper(1);\n"
    engine, events = await _send(shop, "go", _writes("a.js", bad), _says("Finished."), _writes("a.js", good), _says("Repaired."))
    assert _checks(events) == [(False, "Checked the names: 1 mistake")]
    note = engine.requests[2].messages[-1]["content"]
    assert note.startswith("Checked the names: 1 mistake\n\nThe app read the files of this task.")
    assert "- a.js line 1 uses `helper`, which exists nowhere" in note
    assert next(e for e in events if e.type == "test_check").data["detail"] in note
    assert events[-1].data["content"] == "Repaired."
    saved = await shop.store.get_active_messages(shop.session.id)
    assert [m.name for m in saved if m.role == "user"] == [None, TEST_CHECK]


async def test_the_same_thing_is_said_only_once(shop: Project) -> None:
    bad = "export const a = () => helper(1);\n"
    _, events = await _send(shop, "go", _writes("a.js", bad), _says("Finished."), _writes("a.js", bad + "// a\n"), _says("It is fine."))
    assert len(_checks(events)) == 1 and events[-1].data["content"] == "It is fine."


async def test_what_was_missing_before_is_not_the_fault_of_the_model(shop: Project) -> None:
    shop.write("a.js", "export const a = () => helper(1);\n")
    shop.write("b.js", "export const b = 1;\n")
    read = [_tool_call("read", "r1", path="a.js")]
    change = [_tool_call("edit", "e1", path="a.js", old="helper(1)", new="helper(2)")]
    _, events = await _send(shop, "go", read, change, _says("Finished."))
    assert _checks(events) == [] and "helper(2)" in (shop.root / "a.js").read_text()


async def test_files_that_a_command_wrote_count_too(shop: Project) -> None:
    command = [_tool_call("run", "c1", command="printf 'export const a = nobody;\\n' > a.js")]
    _, events = await _send(shop, "go", command, _says("Finished."), _says("ok"))
    assert _checks(events) == [(False, "Checked the names: 1 mistake")]


async def test_continue_looks_at_the_whole_task_again(shop: Project) -> None:
    """The first message ended at its last step, so nothing was looked at. The next one changes nothing."""
    shop.cfg.max_steps_per_turn = 2
    task = TASK.replace("game.js", "a small game")
    _, events = await _send(shop, task, _writes("game.js", "export const TOP = nobody;\n"), _writes("other.js", "export const a = 1;\n"))
    assert events[-1].data["stopped_by"] == "max_steps_per_turn"
    shop.cfg.max_steps_per_turn = 60
    shop.loop.finish_checks = FinishChecks(shop.cfg, shop.layout, shop.session)  # every message gets a new one
    missing = "1 | MISSING | x\n2 | MISSING | y\n3 | MISSING | z"
    engine, events = await _send(shop, "continue", _says("Here is my report."), _says("Hm."), _says(missing))
    first = engine.requests[0].messages[-1]["content"]
    assert first.startswith("continue") and "[Still open. The app found this in your work so far. Begin with it]" in first
    assert "- game.js line 1 uses `nobody`, which exists nowhere" in first
    assert [text for _, text in _checks(events)][:2] == ["Checked the names: 1 mistake", "Compared with your task: 0 of 3 rules are done, 3 missing"]
    question = engine.requests[2].messages[0]["content"]
    assert "=== game.js" in question and "=== other.js" in question


async def test_a_chat_whose_files_were_never_kept(shop: Project) -> None:
    """That is how 0.8.4 left it: the rules are there, but not which files belong to them."""
    shop.loop.finish_checks.book.take(TASK, 1)
    shop.write("old.js", "export const o = nobody;\n")
    os.utime(shop.root / "old.js", (1, 1))  # from before the chat
    shop.write("game.js", "export const g = missing;\n")
    shop.loop.finish_checks = checks = FinishChecks(shop.cfg, shop.layout, shop.session)
    checks.begin("continue", 2)
    assert checks.changed == {"game.js"} and checks.compares
    assert "game.js line 1 uses `missing`" in await checks.still_open()


@pytest.mark.parametrize("text", ["ok thanks", "great!", "How do I start it?", "yes"])
async def test_a_thank_you_starts_nothing(shop: Project, text: str) -> None:
    shop.write("game.js", "export const g = missing;\n")
    checks = shop.loop.finish_checks
    checks.book.take(TASK, 1)
    checks.book.note_files(["game.js"], ["game.js"])
    checks.begin(text, 2)
    assert not checks.changed and not checks.compares and await checks.still_open() == ""


async def test_old_mistakes_in_files_that_were_there_before_stay_quiet(shop: Project) -> None:
    shop.write("old.js", "export const o = nobody;\n")
    checks = shop.loop.finish_checks
    checks.before_edit("old.js")
    checks.after_change(["old.js"])
    again = FinishChecks(shop.cfg, shop.layout, shop.session)
    again.begin("continue", 2)
    assert again.changed == {"old.js"} and await again.still_open() == ""


async def test_nothing_was_changed_so_nothing_is_looked_at(shop: Project) -> None:
    shop.write("a.js", "export const a = nobody;\n")
    engine, events = await _send(shop, "How does this work?", [_tool_call("read", "r1", path="a.js")], _says("Like this."))
    assert _checks(events) == [] and len(engine.requests) == 2


async def test_the_page_is_opened_until_it_runs(shop: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    reports = [PageReport("index.html", ["a.js line 1: x is not defined"]), PageReport("index.html", [])]

    async def look(root: Any, page: str) -> PageReport:
        return reports.pop(0)

    monkeypatch.setattr(page_check, "look", look)
    shop.cfg.verify_after_edit = True
    page = '<h1>Hi</h1><script src="a.js"></script>'
    engine, events = await _send(
        shop, "go", _writes("index.html", page), _writes("a.js", "var a = 1;\n"), _says("Finished."), _writes("a.js", "var a = 2;\n"), _says("Now.")
    )
    assert _checks(events) == [(False, "Opened index.html: 1 mistake"), (True, "Opened index.html: it runs without a mistake")]
    assert not any(e.type == "verify_nudge" for e in events)  # the app has seen it run
    assert "a.js line 1: x is not defined" in engine.requests[3].messages[-1]["content"]
    labels = [e.data["label"] for e in events if e.type == "status" and e.data.get("stage") == "tests"]
    assert labels == ["Opening index.html"] * 2


async def test_the_work_is_compared_with_the_task(shop: Project) -> None:
    engine, events = await _send(
        shop,
        TASK,
        _writes("game.js", SPEED + "\n"),
        _says("Everything is finished."),
        _says(f"1 | DONE | game.js | {SPEED}\n2 | MISSING | no tank\n3 | DONE | game.js | const LITRES = 100;"),
        _writes("game.js", f"{SPEED}\n{TANK}\n{BAG}\n"),
        _says("Now it is finished."),
        _says(f"1 | DONE | game.js | {TANK}\n2 | DONE | game.js | {BAG}"),
    )
    assert _checks(events) == [
        (False, "Compared with your task: 1 of 3 rules are done, 2 missing"),
        (True, "Compared with your task: 3 of 3 rules are done"),
    ]
    assert events[-1].data["content"] == "Now it is finished." and "stopped_by" not in events[-1].data
    asked = engine.requests[2]
    assert asked.tools == [] and len(asked.messages) == 1 and asked.session_id == shop.session.id
    assert "=== game.js" in asked.messages[0]["content"] and "2. a full tank lasts 3 minutes" in asked.messages[0]["content"]
    told = engine.requests[3].messages[-1]["content"]
    assert "- a full tank lasts 3 minutes (no tank)" in told and "- the bag holds 100 litres (no line was found that does it)" in told
    labels = [e.data["label"] for e in events if e.type == "status" and e.data.get("stage") == "tests"]
    assert labels[:2] == ["Comparing with your task: 0 of 3 rules", "Comparing with your task: 3 of 3 rules"]


async def test_what_the_model_cannot_do_is_told_to_the_user(shop: Project) -> None:
    verdict = f"1 | DONE | game.js | {SPEED}\n2 | MISSING | no tank\n3 | SKIP | cannot tell"
    again = "1 | MISSING | still no tank"
    _, events = await _send(
        shop, TASK, _writes("game.js", SPEED), _says("Done."), _says(verdict), _says("It is done."), _says(again), _says("Really."), _says(again)
    )
    done = events[-1].data
    assert done["stopped_by"] == "rules_left"
    assert done["message"] == "1 of 3 rules of your task are still open: a full tank lasts 3 minutes"
    # "Continue" gives it new tries. What is open is known already, so the first note comes without a question
    engine, events = await _send(shop, "Continue exactly where you stopped.", _says("All is there."), _says("Hm."), _says(again), _says("Hm."), _says(again))
    assert events[-1].data["stopped_by"] == "rules_left" and len(engine.requests) == 5
    # A question in between is only a question
    engine, events = await _send(shop, "How do I start it?", _says("With a double click."))
    assert _checks(events) == [] and len(engine.requests) == 1


async def test_a_model_that_changes_nothing_any_more_is_not_asked_for_ever(shop: Project) -> None:
    task = "Do this:\n" + "\n".join(f"- The rule number {n} has to hold" for n in range(1, 18))
    missing = "\n".join(f"{n} | MISSING | no" for n in range(1, 9))
    rounds = [step for _ in range(9) for step in (_says("I cannot do more."), _says(missing))]
    engine, events = await _send(shop, task, _writes("game.js", SPEED), _says("Done."), *[_says(missing)] * 3, *rounds)
    done = events[-1].data
    assert done["stopped_by"] == "rules_left" and done["message"].startswith("17 of 17 rules of your task are still open")
    assert len(_checks(events)) == 3 and len(engine.requests) == 2 + 3 + 4  # three questions at first, then two rounds


async def test_a_model_that_does_not_understand_the_question(shop: Project) -> None:
    _, events = await _send(shop, TASK, _writes("game.js", SPEED), _says("Done."), _says("Looks great!"))
    assert _checks(events) == [] and events[-1].data["content"] == "Done."


async def test_it_can_be_switched_off(shop: Project) -> None:
    shop.cfg.rule_check = False
    engine, events = await _send(shop, TASK, _writes("game.js", SPEED), _says("Done."))
    assert _checks(events) == [] and len(engine.requests) == 2


async def test_stop_works_while_the_app_compares(shop: Project) -> None:
    cancel = asyncio.Event()

    class Slow(_Engine):
        async def stream_chat(self, request, cancel_event=None):
            if not request.tools:
                cancel.set()
            async for chunk in super().stream_chat(request, cancel_event):
                yield chunk

    engine = Slow(_writes("game.js", SPEED), _says("Done."), _says("1 | MISSING | x"))
    shop.loop.adapter = engine
    events = [e async for e in shop.loop.run_turn(session=shop.session, user_text=TASK, cancel_event=cancel)]
    assert events[-1].type == "aborted"


async def test_stop_works_while_a_page_is_open(shop: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    cancel, closed = asyncio.Event(), []

    async def look(root: Any, page: str) -> PageReport:
        cancel.set()
        try:
            await asyncio.sleep(30)
        finally:
            closed.append(page)
        raise AssertionError("nobody waits that long")

    monkeypatch.setattr(page_check, "look", look)
    _, events = await _send(shop, "go", _writes("index.html", "<h1>Hi</h1>"), _says("Finished."), cancel=cancel)
    assert events[-1].type == "aborted" and closed == ["index.html"]


async def test_a_benchmark_leaves_these_two_out() -> None:
    from harnass.config import HarnessConfig

    cfg = HarnessConfig.load_with_user_settings(benchmark_mode=True)
    assert (cfg.page_check, cfg.rule_check) == (False, False)
