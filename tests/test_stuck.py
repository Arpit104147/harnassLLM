"""A model that goes in circles hears what went wrong, then it begins once more, and only then the message ends."""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from harnass.config import HarnessConfig, TerminalMode
from harnass.models import FRESH_START, JOB_TASK, StreamEvent, ToolCall, ToolExecutionResult
from harnass.providers.base import ProviderStreamChunk
from test_progress import CIRCLE, SAME_ERROR, _edit, _ended, _read, _say
from test_stopping_turns import _Engine, _tool_call
from tests.fakes.project import Project

AGAIN = " It had a fresh start before that."
MISSING = ("read", {"path": "missing.txt"})


@pytest.fixture
async def project(tmp_path: Path):
    shop = Project(tmp_path)
    await shop.open()
    for n in range(8):
        shop.write(f"f{n}.txt", f"text {n}\n")
    yield shop
    await shop.close()


def reports(events: list[StreamEvent]) -> list[str]:
    """What the user sees of it: the first sentence."""
    return [e.data["for_user"].split(". ")[0] for e in events if e.type == "report"]


def results(engine: _Engine, request: int = -1) -> list[str]:
    return [m["content"] for m in engine.requests[request].messages if m["role"] == "tool"]


async def test_the_third_same_step_brings_a_report(project: Project) -> None:
    engine, events = await _say(project, _read(0), _read(0), _read(0), _edit("text 0", "text 9"))
    said = results(engine)
    assert "[You did this before" in said[1] and "The app looked at your work" not in said[1]
    assert "[The app looked at your work. The last steps brought nothing new." in said[2]
    assert "- read f0.txt (3 times) -> it worked: " in said[2]
    assert "You have not changed a file for this message yet." in said[2] and "Make the change, or give your answer" in said[2]
    assert reports(events) == ["The last steps brought nothing new"]
    assert (events[-1].data["content"], (project.root / "f0.txt").read_text()) == ("ok", "text 9\n")
    for earlier, later in pairwise(engine.requests):  # what the engine has read already stays
        assert later.messages[: len(earlier.messages)] == earlier.messages


async def test_if_that_does_not_help_it_begins_again(project: Project) -> None:
    engine, events = await _say(project, _edit("text 0", "text 1"), *[_read(1)] * 6, _edit("text 1", "text 2"))
    assert reports(events) == ["The last steps brought nothing new"] * 2
    assert "stopped_by" not in events[-1].data and events[-1].data["content"] == "ok"
    assert (project.root / "f0.txt").read_text() == "text 2\n"
    fresh = engine.requests[7].messages
    assert [m["role"] for m in fresh] == ["system", "user"]  # no wrong step stands there any more
    question = fresh[1]["content"]
    assert question.startswith("go") and "[THIS IS A FRESH START." in question
    assert "- read f1.txt (6 times) -> it worked: " in question and "Files you changed for this message: f0.txt." in question
    # In the chat, everything stays
    rows = await project.store.get_all_messages(project.session.id, include_archived=True)
    assert [r.message.name for r in rows if r.message.name == FRESH_START] == [FRESH_START]
    assert sum(r.message.role == "tool" for r in rows) == 8


async def test_only_after_the_fresh_start_the_message_ends(project: Project) -> None:
    engine, events = await _say(project, *[_read(n % 2) for n in range(40)])
    assert (await _ended(project, events))[:2] == ("circling", CIRCLE + AGAIN)
    assert len(reports(events)) == 3 and len(engine.requests) == 7 + 8


async def test_the_same_error(project: Project) -> None:
    engine, events = await _say(project, *[MISSING] * 3, _read(0))
    third = results(engine)[2]
    assert third.startswith("ERROR: Not run again") and "The same call failed three times with the same error." in third
    assert reports(events) == ["The same call failed three times with the same error"] and events[-1].data["content"] == "ok"

    engine, events = await _say(project, *[MISSING] * 4, _read(1))  # the fourth time it begins again
    assert events[-1].data["content"] == "ok" and [m["role"] for m in engine.requests[4].messages][-1] == "user"
    _, events = await _say(project, *[MISSING] * 9)
    assert (await _ended(project, events))[:2] == ("doom_loop_breaker", SAME_ERROR + AGAIN)


async def test_a_change_that_is_taken_back_and_made_again(project: Project) -> None:
    there, back = _edit("text 0", "text 1"), _edit("text 1", "text 0")
    engine, events = await _say(project, there, back, there, back, there, _read(0))
    assert reports(events) == ["The same change was made three times"]
    assert "Run the code once and read what it says" in results(engine)[4]


async def test_what_failed_before_is_shown_and_ends_in_a_fresh_start(project: Project) -> None:
    ways = {"x = 1": "NameError: name 'a' is not defined", "x = 2": "TypeError: no", "x = 3": "ValueError: bad"}
    project.write("app.py", "x = 0\n")
    steps, before = [], "x = 0"
    for line in [*ways] * 3:
        steps += [("edit", {"path": "app.py", "old": before, "new": line}), ("run", {"command": "python3 app.py"})]
        before = line
    errors = iter([*ways.values()] * 3)

    async def run(call: ToolCall) -> ToolExecutionResult:
        return ToolExecutionResult(tool_call_id=call.id, tool_name="run", ok=False, output=next(errors), error="Command exited with code 1")

    project.loop.tool_handlers["run"] = run
    engine, events = await _say(project, *steps[:14], _read(0))
    assert set(reports(events)) == {"An error came back that was there before"} and events[-1].data["content"] == "ok"
    fresh = next(r.messages for r in engine.requests[1:] if len(r.messages) == 2)[1]["content"]
    assert all(f"- `{line}`: {error}" in fresh for line, error in ways.items())
    assert "Files you changed for this message: app.py." in fresh


async def test_the_model_hears_what_it_thought_and_what_the_app_found(project: Project) -> None:
    think = [ProviderStreamChunk(thinking_delta="First this. Then I read the file again to be sure."), _tool_call("read", "c", path="f0.txt")]
    engine = _Engine(*[list(think) for _ in range(3)])
    project.loop.adapter = engine
    events = [e async for e in project.loop.run_turn(session=project.session, user_text="go")]
    assert 'What you thought last: "First this. Then I read the file again to be sure."' in results(engine)[2]
    assert "sure" in next(e for e in events if e.type == "report").data["detail"]


async def test_the_same_lines_again_and_again(project: Project) -> None:
    loop = [ProviderStreamChunk(content_delta="I will now look at the file and repair it.\n" * 40)]
    engine = _Engine(loop, loop, [_tool_call("read", "c", path="f0.txt")])
    project.loop.adapter = engine
    events = [e async for e in project.loop.run_turn(session=project.session, user_text="go")]
    assert reports(events) == ["The model wrote the same lines again and again"] and events[-1].data["content"] == "ok"
    assert "Write every line once" in engine.requests[2].messages[-1]["content"]


async def test_it_can_be_switched_off(project: Project) -> None:
    project.cfg.help_when_stuck = False
    engine, events = await _say(project, *[_read(n % 2) for n in range(40)])
    assert (await _ended(project, events))[:2] == ("circling", CIRCLE) and not reports(events)
    assert len(engine.requests) == 8 and "The app looked at your work" not in str(engine.requests[-1].messages)
    _, events = await _say(project, *[MISSING] * 5)
    assert await _ended(project, events) == ("doom_loop_breaker", SAME_ERROR, 4)


@pytest.mark.parametrize("settings", [{"plan": True}, {"mode": TerminalMode.BASIC}])
async def test_where_nothing_may_change_it_is_not_told_to_change_something(project: Project, settings: dict[str, Any]) -> None:
    if mode := settings.get("mode"):
        project.session = await project.store.update_session_settings(project.session.id, terminal_mode=mode) or project.session
    engine = _Engine(*([_tool_call("read", f"c{n}", path="f0.txt")] for n in range(3)))
    project.loop.adapter = engine
    turn = project.loop.run_turn(session=project.session, user_text="go", plan_mode=settings.get("plan", False))
    _ = [e async for e in turn]
    assert "Go on, or give your answer" in results(engine)[2] and "Make the change," not in results(engine)[2]


async def test_a_long_job_has_its_own_new_tries(project: Project) -> None:
    engine = _Engine(*([_tool_call("read", f"c{n}", path="f0.txt")] for n in range(20)))
    project.loop.adapter = engine
    turn = project.loop.run_turn(session=project.session, user_text="Task 1", name=JOB_TASK, about="x", closing="")
    events = [e async for e in turn]
    assert reports(events) == ["The last steps brought nothing new"]
    assert (events[-1].data["stopped_by"], events[-1].data["message"]) == ("circling", CIRCLE)


async def test_long_reading_is_no_circle(project: Project) -> None:
    """Whoever wants to know what 130 files do has to read them."""
    project.cfg.max_steps_per_turn = 500
    for n in range(130):
        project.write(f"src/m{n}.txt", f"module {n}\n")
    engine, events = await _say(project, *[("read", {"path": f"src/m{n}.txt"}) for n in range(130)])
    assert events[-1].data["content"] == "ok" and not reports(events) and len(engine.requests) == 131


def test_it_is_on_by_default() -> None:
    assert HarnessConfig().help_when_stuck
