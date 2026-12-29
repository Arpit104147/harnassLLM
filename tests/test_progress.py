"""A message keeps working while it gets somewhere, and the app says why it ended one."""

import re
from itertools import pairwise
from pathlib import Path

import httpx
import pytest

from harnass.config import NO_LIMIT, HarnessConfig, TerminalMode
from harnass.engine.progress import TurnProgress
from harnass.models import CRAFT_REVIEW, StreamEvent, ToolCall, ToolExecutionResult
from harnass.providers.base import ProviderStreamChunk
from harnass.server import create_app
from test_stopping_turns import _Engine, _tool_call
from tests.fakes.project import Project

LIMIT = "Stopped after {} steps."
CIRCLE = "Stopped, because it was going in circles."
SAME_ERROR = "Stopped, because the same error kept coming back."


# ---------------------------------------------------------------- the class alone


def _step(progress: TurnProgress, *calls: tuple[str, str, str], diff: str = "", ok: bool = True) -> bool:
    """Add one step of (tool, argument, result) and return whether it goes in circles now."""
    made = [ToolCall(id=str(n), name=name, arguments={"path": arg}) for n, (name, arg, _) in enumerate(calls)]
    came_back = [
        ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=ok, output=output, diff=diff)
        for tc, (_, _, output) in zip(made, calls, strict=True)
    ]
    progress.add_step(made, came_back)
    return progress.circling


def test_six_steps_without_anything_new_are_a_circle() -> None:
    progress = TurnProgress()
    steps = [("read", "a", "text"), ("read", "b", "text")] * 4
    assert [_step(progress, step) for step in steps] == [False] * 7 + [True]


def test_a_new_result_or_one_new_call_among_known_ones_is_progress() -> None:
    progress = TurnProgress()
    assert not any(_step(progress, ("run", "pytest", f"{n} failed")) for n in range(20))
    assert not any(_step(progress, ("read", "a", "text"), ("read", f"b{n}", "text")) for n in range(20))


def test_an_edit_makes_everything_new_again() -> None:
    progress = TurnProgress()
    for _ in range(3):
        assert not any(_step(progress, ("run", "pytest", "1 failed")) for _ in range(6))
        assert not _step(progress, ("edit", "a", "Edited"), diff="--- a\n+++ a\n-1\n+2\n")
    failed_edits = [_step(progress, ("edit", "a", "not found"), ok=False) for _ in range(7)]
    assert failed_edits == [False] * 6 + [True]


@pytest.mark.parametrize(
    "result",
    [
        "1 failed in 0.{n}s",
        "Ran 3 tests in 1{n} ms",
        "Start at 10:15:{n}",
        "<Shop object at 0x7f{n}>",
        "(4 lines omitted; full log: .harness/scratch/cmd_0{n}.log)",
    ],
)
def test_what_differs_on_every_run_is_nothing_new(result: str) -> None:
    progress = TurnProgress()
    seen = [_step(progress, ("run", "pytest", result.replace("{n}", str(n)))) for n in range(10, 17)]
    assert seen == [False] * 6 + [True]


def test_the_reminder_comes_every_12_steps_without_an_edit() -> None:
    progress = TurnProgress()
    reminders = {}
    for n in range(1, 41):
        _step(progress, ("edit", "a", "Edited") if n == 26 else ("read", str(n), "text"))
        if progress.reminder:
            reminders[n] = progress.reminder
    line = "[{} steps without a change. If you know enough, make the change or give your answer now.]"
    assert reminders == {12: line.format(12), 24: line.format(24), 38: line.format(12)}


# ---------------------------------------------------------------- a scripted model with the real tools


@pytest.fixture
async def project(tmp_path: Path):
    shop = Project(tmp_path)
    await shop.open()
    for n in range(30):
        shop.write(f"f{n}.txt", f"text {n}\n")
    yield shop
    await shop.close()


async def _say(project: Project, *steps: tuple) -> tuple[_Engine, list[StreamEvent]]:
    """Let a model take these steps of (tool, arguments). After the last one it answers "ok"."""
    engine = _Engine(*([_tool_call(name, f"c{n}", **args)] for n, (name, args) in enumerate(steps)))
    project.loop.adapter = engine
    events = [e async for e in project.loop.run_turn(session=project.session, user_text="go")]
    return engine, events


def _read(n: int) -> tuple:
    return "read", {"path": f"f{n}.txt"}


def _edit(old: str, new: str) -> tuple:
    return "edit", {"path": "f0.txt", "old": old, "new": new}


async def _ended(project: Project, events: list[StreamEvent]) -> tuple[str, str, int]:
    """Return why the app ended the message, as the event and the saved message say it."""
    done = events[-1]
    saved = (await project.store.get_active_messages(project.session.id))[-1]
    assert (done.type, saved.name) == ("done", "stream_stopped")
    assert saved.content == f"[{done.data['message']}]"
    return done.data["stopped_by"], done.data["message"], done.data["steps_executed"]


async def test_twenty_different_steps_get_to_the_answer(project: Project) -> None:
    engine, events = await _say(project, *map(_read, range(20)))
    assert (events[-1].type, events[-1].data["content"]) == ("done", "ok")
    assert "stopped_by" not in events[-1].data and len(engine.requests) == 21


async def test_a_model_that_repeats_itself_is_stopped(project: Project) -> None:
    project.cfg.help_when_stuck = False  # how it goes on otherwise, see test_stuck.py
    engine, events = await _say(project, *[_read(n % 2) for n in range(40)])
    assert (await _ended(project, events))[:2] == ("circling", CIRCLE)
    assert len(engine.requests) < 12
    # The next message starts afresh, and the model can read why the last one ended
    engine, events = await _say(project, _read(0), _read(0))
    assert events[-1].data["content"] == "ok"
    assert engine.requests[0].messages[-2] == {"role": "assistant", "content": f"[{CIRCLE}]"}


async def test_the_same_test_after_an_edit_is_no_circle(project: Project) -> None:
    test = ("run", {"command": "echo 3 tests passed"})
    rounds = [[*[test] * 5, _edit(f"text {n}", f"text {n + 1}")] for n in range(4)]
    _, events = await _say(project, *sum(rounds, []))
    assert events[-1].data["content"] == "ok"
    assert (project.root / "f0.txt").read_text() == "text 4\n"


async def test_an_edit_that_changes_nothing_is_no_progress(project: Project) -> None:
    """It is an error with a reason, so the brake for repeated errors stops it."""
    _, events = await _say(project, _read(0), *[_edit("text 0", "text 0")] * 40)
    assert (await _ended(project, events))[0] == "doom_loop_breaker"


async def test_the_model_is_reminded_and_the_prompt_only_grows(project: Project) -> None:
    engine, _ = await _say(
        project, *map(_read, range(25)), _edit("text 0", "new"), *[("search", {"pattern": f"x{n}"}) for n in range(12)]
    )
    results = [m["content"] for m in engine.requests[-1].messages if m["role"] == "tool"]
    found = {n: said[1] for n, text in enumerate(results, 1) if (said := re.search(r"\n\[(\d+) steps without", text))}
    assert found == {12: "12", 24: "24", 38: "12"}
    assert not project.asked
    for earlier, later in pairwise(engine.requests):
        assert later.messages[: len(earlier.messages)] == earlier.messages  # what the engine has read already


FIX_IT = "f0.txt gives the wrong number, it has to be 1. Fix it."
DESCRIBED = "The number has to be 1:\n\n```\ntext 1\n```\n\nI will change it now."


async def _described(project: Project, text: str, *then: list, plan: bool = False) -> tuple[_Engine, list[StreamEvent]]:
    engine = _Engine([ProviderStreamChunk(content_delta=DESCRIBED)], *then)
    project.loop.adapter = engine
    turn = project.loop.run_turn(session=project.session, user_text=text, plan_mode=plan)
    return engine, [e async for e in turn]


async def test_a_change_that_was_only_described_is_asked_for_once(project: Project) -> None:
    """Small models know the right change and then forget to make it."""
    name, arguments = _edit("text 0", "text 1")
    engine, events = await _described(project, FIX_IT, [_tool_call(name, "c", **arguments)])
    assert (project.root / "f0.txt").read_text() == "text 1\n"
    assert engine.requests[1].messages[-1]["content"].startswith("[If you have not made this change yet")
    assert engine.requests[1].messages[: len(engine.requests[0].messages)] == engine.requests[0].messages
    saved = await project.store.get_active_messages(project.session.id)
    assert [(m.role, m.name) for m in saved[:3]] == [("user", None), ("assistant", None), ("user", "act_now")]
    assert [e.type for e in events].count("done") == 1

    engine, events = await _described(project, FIX_IT, [ProviderStreamChunk(content_delta=DESCRIBED)])
    assert len(engine.requests) == 2 and events[-1].type == "done"  # only once


@pytest.mark.parametrize(
    ("text", "settings"),
    [
        ("Why does f0.txt give the wrong number?", {}),
        ("What is wrong with f0.txt?", {}),
        ("f0.txt gives the wrong number, but do not change anything yet.", {}),
        ("hi", {}),
        ("hello from the second project", {}),
        (FIX_IT, {"plan": True}),
        (FIX_IT, {"terminal_mode": TerminalMode.BASIC}),
    ],
)
async def test_nothing_is_asked_for_that_the_user_did_not_want(project: Project, text: str, settings: dict) -> None:
    plan = settings.pop("plan", False)
    if settings:
        project.session = await project.store.update_session_settings(project.session.id, **settings) or project.session
    engine, events = await _described(project, text, plan=plan)
    assert len(engine.requests) == 1 and events[-1].data["content"] == DESCRIBED


async def test_after_an_edit_nothing_more_is_asked_for(project: Project) -> None:
    name, arguments = _edit("text 0", "text 1")
    engine = _Engine([_tool_call(name, "c", **arguments)], [ProviderStreamChunk(content_delta=DESCRIBED)])
    project.loop.adapter = engine
    events = [e async for e in project.loop.run_turn(session=project.session, user_text=FIX_IT)]
    assert len(engine.requests) == 2 and events[-1].data["content"] == DESCRIBED


async def test_a_repeated_step_is_named_at_once(project: Project) -> None:
    """A small model searches for the same word ten times and never gets to the edit."""
    engine, _ = await _say(project, _read(0), _read(1), _read(0), _edit("text 0", "new"), _read(0), _read(0))
    results = [m["content"] for m in engine.requests[-1].messages if m["role"] == "tool"]
    assert ["You did this before" in text for text in results] == [False, False, True, False, False, True]


async def test_the_limit_can_be_set(project: Project) -> None:
    project.cfg.max_steps_per_turn = 15
    _, events = await _say(project, *map(_read, range(30)))
    assert await _ended(project, events) == ("max_steps_per_turn", LIMIT.format(15), 15)


async def test_an_error_that_keeps_coming_back_is_saved_as_the_reason(project: Project) -> None:
    project.cfg.help_when_stuck = False  # how it goes on otherwise, see test_stuck.py
    _, events = await _say(project, *[("read", {"path": "missing.txt"})] * 5)
    assert await _ended(project, events) == ("doom_loop_breaker", SAME_ERROR, 4)


async def test_after_the_warning_a_model_that_finds_another_way_goes_on(project: Project) -> None:
    wrong = ("read", {"path": "missing.txt"})
    engine, events = await _say(project, wrong, wrong, wrong, _read(0), _edit("text 0", "text 1"), wrong, _read(1))
    assert events[-1].data["content"] == "ok" and "stopped_by" not in events[-1].data
    assert (project.root / "f0.txt").read_text() == "text 1\n"


WRITTEN = ["I will fix it.\n\n", "```python\n", 'edit("f0.txt", "text 0", "text 1")\n', "``", "`\n", "Done!", *["And so on."] * 50]


@pytest.mark.parametrize("plan", [False, True])
async def test_a_call_written_as_code_is_made_and_ends_the_answer(project: Project, plan: bool) -> None:
    """Without this, a small model describes its edit for minutes and nothing has changed."""
    engine = _Engine([ProviderStreamChunk(content_delta=part) for part in WRITTEN])
    project.loop.adapter = engine
    events = [e async for e in project.loop.run_turn(session=project.session, user_text="go", plan_mode=plan)]
    shown = "".join(e.data["delta"] for e in events if e.type == "content_delta")
    taken_back = [e.data["text"] for e in events if e.type == "content_recalled"]
    if plan:  # there it is only an example
        assert (project.root / "f0.txt").read_text() == "text 0\n"
        assert shown == "".join(WRITTEN) and not taken_back
        return
    assert (project.root / "f0.txt").read_text() == "text 1\n"
    assert shown == "".join(WRITTEN[:5]) + "ok" and taken_back == ["".join(WRITTEN[1:5])]
    said, result = engine.requests[1].messages[-2:]  # from now on, the model sees how it is done
    assert (said["content"], said["tool_calls"][0]["function"]["name"]) == ("I will fix it.", "edit")
    assert (result["role"], result["content"]) == ("tool", "Edited `f0.txt` (+1 -1, snapshot=step_1).")


CHECK = ("run", {"command": "awk '/text 3/ {found=1} END {exit !found}' f0.txt"})  # stands for a test that fails until the third edit


async def test_a_failing_test_may_run_again_after_every_edit(project: Project) -> None:
    project.session = await project.store.update_session_settings(project.session.id, terminal_mode=TerminalMode.BYPASS)
    edits = [_edit(f"text {n}", f"text {n + 1}") for n in range(3)]
    _, events = await _say(project, _read(0), CHECK, edits[0], CHECK, edits[1], CHECK, edits[2], CHECK)
    checks = [e.data["ok"] for e in events if e.type == "tool_result" and e.data["tool_name"] == "run"]
    assert checks == [False, False, False, True]
    assert events[-1].data["content"] == "ok"


async def test_an_edit_that_changes_nothing_does_not_excuse_the_same_error(project: Project) -> None:
    project.cfg.help_when_stuck = False  # how it goes on otherwise, see test_stuck.py
    nothing = _edit("text 0", "text 0")
    _, events = await _say(project, _read(0), CHECK, nothing, CHECK, nothing, CHECK, nothing, CHECK)
    assert (await _ended(project, events))[:2] == ("doom_loop_breaker", SAME_ERROR)


async def test_chat_mode_has_no_reminder_to_change_something(project: Project) -> None:
    async def web(tc: ToolCall) -> ToolExecutionResult:
        return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=True, output=f"About {tc.arguments['target']}")

    project.loop.register_tool("web", web)
    project.session = await project.store.update_session_settings(project.session.id, chat_only=True, web_enabled=True)
    engine, events = await _say(project, *[("web", {"target": f"topic {n}"}) for n in range(14)])
    assert events[-1].data["content"] == "ok"
    assert [m["content"] for m in engine.requests[-1].messages if m["role"] == "tool"] == [
        f"About topic {n}" for n in range(14)
    ]


async def test_the_most_steps_are_a_setting(tmp_path: Path) -> None:
    def load() -> HarnessConfig:
        return HarnessConfig.load_with_user_settings(workspace_root=tmp_path, global_config_dir=tmp_path / ".g")

    assert (load().max_steps_per_turn, load().online_max_steps) == (60, 60)
    app = create_app(load())
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get("/settings")).json()["max_steps_per_turn"] == 60
        for steps, status in ((9, 422), (-1, 422), (501, 422), (10, 200), (500, 200), (0, 200)):
            assert (await client.patch("/settings", json={"max_steps_per_turn": steps})).status_code == status
        for steps, status in ((0, 422), (501, 422), (150, 200)):  # with a service, there is always a limit
            assert (await client.patch("/settings", json={"online_max_steps": steps})).status_code == status
    cfg = load()
    assert (cfg.max_steps_per_turn, cfg.online_max_steps) == (0, 150)
    assert (cfg.most_steps(online=False), cfg.most_steps(online=True)) == (NO_LIMIT, 150)
    # Up to 0.9.0, one number was for all models. Who chose it keeps it for the ones at a service, too
    (tmp_path / ".g" / "settings.json").write_text('{"max_steps_per_turn": 200}', encoding="utf-8")
    assert (load().max_steps_per_turn, load().online_max_steps) == (200, 200)
    for_a_run = load().with_benchmark_overrides(max_steps=0)
    assert for_a_run.most_steps(online=True) == for_a_run.most_steps(online=False) == NO_LIMIT


async def test_without_a_limit_a_model_works_as_long_as_it_gets_somewhere(project: Project) -> None:
    project.cfg.max_steps_per_turn = 0
    for n in range(300):
        project.write(f"src/m{n}.txt", f"module {n}\n")
    engine, events = await _say(project, *[("read", {"path": f"src/m{n}.txt"}) for n in range(300)])
    assert events[-1].data["content"] == "ok" and len(engine.requests) == 301


async def test_a_model_at_a_service_has_its_own_limit(project: Project) -> None:
    project.cfg.max_steps_per_turn, project.cfg.online_max_steps = 0, 12
    project.session = await project.store.update_session_settings(project.session.id, active_model_id="cloud/deepseek/v4") or project.session
    _, events = await _say(project, *map(_read, range(30)))
    assert await _ended(project, events) == ("max_steps_per_turn", LIMIT.format(12), 12)


async def test_the_review_of_larger_edits_is_asked_for_once(project: Project) -> None:
    """With this setting on, every answer in Code mode ended with an error (0.6.0 to 0.8.8)."""
    project.loop.config.code_craft_review = True

    async def reviews(*steps: tuple) -> int:
        _, events = await _say(project, *steps)
        assert (events[-1].type, events[-1].data["content"]) == ("done", "ok"), events[-1]
        told = await project.store.get_active_messages(project.session.id)
        return sum(m.name == CRAFT_REVIEW for m in told)

    assert await reviews(_read(0)) == 0
    assert await reviews(_edit("text 0", "one"), _edit("one", "two")) == 0  # twice the same small file
    assert await reviews(_edit("two", "three"), ("edit", {"path": "f1.txt", "old": "text 1", "new": "four"})) == 1
