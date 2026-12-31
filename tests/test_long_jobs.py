"""A long job: the app keeps the list, gives the model one task at a time, and tests the result."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import pytest

from harnass.engine import job_runner
from harnass.engine.prompt import estimate_tokens
from harnass.providers.base import ProviderError
from tests.fakes.jobs import PYTEST, QUICK, SILENT, JobServer, call, edit, events, only, task_list

CALC = "def add(a, b):\n    return a + b\n"
TESTS = "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"
MUL = CALC + "\ndef mul(a, b):\n    return a * b\n"
MUL_WRONG = CALC + "\ndef mul(a, b):\n    return a + b\n"
TEST_MUL = "from calc import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"
ONE = ("Add mul", "In calc.py, with a test in test_mul.py.")


@pytest.fixture
async def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[JobServer]:
    monkeypatch.setattr(job_runner, "_ERROR_WAITS_S", (0, 0))
    async with JobServer(tmp_path) as running:
        yield running


@pytest.fixture
def calc(server: JobServer) -> JobServer:
    """A small project with a test that passes."""
    server.write("calc.py", CALC)
    server.write("test_calc.py", TESTS)
    return server


def _states(job: dict) -> list[str]:
    return [task["status"] for task in job["tasks"]]


async def _until(met: Callable[[], Awaitable[object]]) -> None:
    async with asyncio.timeout(20):
        while not await met():
            await asyncio.sleep(0.02)


async def _questions(server: JobServer) -> list[dict]:
    return (await server.http.get(f"/sessions/{server.id}/permissions")).json()


# --------------------------------------------------------------------------- from start to end


async def test_a_job_from_the_goal_to_the_end(calc: JobServer) -> None:
    model = calc.model
    goal = "A calculator with mul and sub. Every function has a docstring in English."
    model.script = [
        call("read", path="calc.py"),
        "1. Add mul\n2. Add sub\n3. Write a README",
        task_list(ONE, ("Add sub", "In calc.py, with a test."), ("Write a README", "Name all functions.")),
    ]
    stream = events(await calc.post(goal=goal))
    assert [k for k, _ in stream if k in ("job", "done", "error")] == ["job", "job", "done"]
    assert only("skill_routed", stream)[0]["name"] == "plan-task"
    job = await calc.job()
    assert (job["status"], job["goal"], job["note"]) == ("ready", goal, "")
    assert [t["title"] for t in job["tasks"]] == ["Add mul", "Add sub", "Write a README"]

    job = (await calc.put(job["tasks"], PYTEST)).json()
    sub = MUL + "\ndef sub(a, b):\n    return a - b\n"
    before = len(model.requests)
    stream = await calc.run(
        edit("calc.py", MUL),
        edit("test_mul.py", TEST_MUL),
        "I added `mul` to `calc.py` and a test. It works.",
        edit("calc.py", sub),
        "Added sub.",
        edit("README.md", "add, mul, sub\n"),
        "**Done.** The README names all three functions.",
    )

    job = await calc.job()
    assert job["status"] == "done"
    assert job["note"] == "All tasks are done."
    assert _states(job) == ["done"] * 3
    assert [t["result"] for t in job["tasks"]] == [
        "I added mul to calc.py and a test.", "Added sub.", "The README names all three functions.",
    ]  # fmt: skip
    assert {t["check"] for t in job["tasks"]} == {"All tests pass."}
    assert all(t["save_point"]["kind"] == "git" and t["tries"] == 1 for t in job["tasks"])
    assert set(calc.files()) == {"calc.py", "test_calc.py", "test_mul.py", "README.md"}

    kinds = [kind for kind, _ in stream]
    assert kinds.count("done") == 1 and kinds[-1] == "done"
    assert stream[-1][1]["message"] == "All tasks are done."
    assert only("job_task", stream) == [
        {"index": n, "count": 3, "title": title, "attempt": 1}
        for n, title in enumerate(["Add mul", "Add sub", "Write a README"], start=1)
    ]
    assert only("job_check", stream) == [{"good": True, "for_user": "All tests pass.", "attempt": 1}] * 3
    assert only("job", stream)[-1] == job

    # Every task starts light: only the app's rules and this one message
    first_of_each = [r for r in model.requests[before:] if len(r.messages) == 2]
    assert len(first_of_each) == 3
    system, message = (m["content"] for m in first_of_each[1].messages)
    assert "Add mul" not in system
    assert message.startswith("Task 2 of 3: Add sub\nIn calc.py, with a test.\n")
    assert goal in message
    assert "- Add mul: I added mul to calc.py and a test." in message
    assert message.endswith("Do only task 2 now, the others come later. When it is done, say in one sentence what you did.")
    names = [m["name"] for m in await calc.messages() if m["role"] == "user"]
    assert names == ["job_goal", "job_task", "job_task", "job_task"]


async def test_the_size_of_what_a_model_reads_for_a_task(calc: JobServer) -> None:
    await calc.plan("A calculator that can also multiply. No classes.", ONE, ONE, check="")
    await calc.run(edit("a.txt", "1"), "Added mul with a test.", edit("b.txt", "1"), "Again.")
    message = calc.model.read(-2)
    assert "Task 2 of 2" in message and "Done before:" in message
    assert estimate_tokens(message) < 200  # with the skill


async def test_a_goal_is_only_shortened_if_it_is_very_long(calc: JobServer) -> None:
    rules = "\n".join(f"- Rule {n}: a file is never longer than {n} lines." for n in range(1, 31))
    assert 1_300 < len(rules) < 1_600
    await calc.plan(rules, ONE)
    await calc.run(edit("a.txt", "1"), "Added it.")
    assert rules in calc.model.read(-2)

    await calc.plan(rules + "\n" + "word " * 200, ONE)
    await calc.run(edit("b.txt", "1"), "Added it.")
    message = calc.model.read(-2)
    assert rules in message
    assert "word ..." in message and len(message) < 2_400


async def test_the_planning_asks_to_keep_the_users_rules(calc: JobServer) -> None:
    goal = "Save as todo.json, at most 100 entries."
    await calc.plan(goal, ONE)
    *_, looks, writes = calc.model.requests
    assert goal in looks.messages[1]["content"]
    assert "every rule given above (names, formats, limits)" in looks.messages[1]["content"]
    asked = writes.messages[-1]["content"]
    assert goal in asked and "Every rule of the job (names, formats, limits)" in asked
    assert writes.extra_body["response_format"]["type"] == "json_schema"
    assert not writes.tools


async def test_the_skill_fits_the_task_and_not_the_goal(calc: JobServer) -> None:
    fix = ("Fix the crash in calc.py", "add(1) ends with a traceback.")
    await calc.plan("Fix the crash with this traceback, find the bug", ("Write a README", ""), fix)
    await calc.run(edit("README.md", "add"), "Wrote it down.", edit("calc.py", MUL), "Fixed the crash.")
    first, second = (calc.model.read(n) for n in (-4, -2))
    assert "Task 1 of 2" in first and "[SKILL: debug-verify]" not in first
    assert "Task 2 of 2" in second and "[SKILL: debug-verify]" in second
    assert second.index("[SKILL") < second.index("Do only task 2 now")


async def test_a_bigger_model_made_the_plan(calc: JobServer) -> None:
    await calc.plan("Work", ("Write a.txt", ""))
    await calc.http.patch(f"/sessions/{calc.id}", json={"active_model_id": "a-small-one"})
    await calc.run(edit("a.txt", "a"), "Wrote it down.")
    first = calc.model.requests[-2]
    assert first.model_id == "a-small-one"
    assert "HANDOFF" not in str(first.messages) and "model-handoff" not in str(first.messages)


# --------------------------------------------------------------------------- planning


@pytest.mark.parametrize(
    ("answer", "titles"),
    [
        (task_list(("One", "a"), ("Two", "b")), ["One", "Two"]),
        ("1. **One**: a\n2. **Two**: b\n\nRisks:\n1. none", ["One", "Two"]),
        ("I am not sure what you want.", []),
    ],
    ids=["json", "numbers", "nonsense"],
)
async def test_the_list_comes_from_json_or_a_numbered_text(
    server: JobServer, answer: str, titles: list[str]
) -> None:
    server.model.script = ["I would start with the basics.", answer]
    stream = events(await server.post(goal="Something"))
    job = await server.job()
    assert [t["title"] for t in job["tasks"]] == titles
    assert job["status"] == "ready"
    assert ("add the tasks yourself" in job["note"]) == (not titles)
    assert stream[-1] == ("done", {"content": "", "message": job["note"]})


async def test_a_server_that_does_not_know_the_shape(server: JobServer) -> None:
    server.model.script = ["A plan.", ProviderError("400: response_format"), "1. One\n2. Two"]
    await server.post(goal="Something")
    assert len((await server.job())["tasks"]) == 2
    assert "response_format" not in server.model.requests[-1].extra_body


async def test_the_plan_itself_has_the_list_if_the_second_answer_fails(server: JobServer) -> None:
    server.model.script = ["1. One\n2. Two\n3. Three", ProviderError("gone"), ProviderError("gone")]
    await server.post(goal="Something")
    assert len((await server.job())["tasks"]) == 3


async def test_planning_cannot_change_anything(server: JobServer) -> None:
    server.id = await server.new_session(terminal_mode="bypass")
    server.write("old.txt", "old")
    server.model.script = [
        edit("new.txt", "new"), call("run", command="touch made.txt"), "1. One", task_list(ONE),
    ]  # fmt: skip
    stream = events(await server.post(goal="Something"))
    assert [r["ok"] for r in only("tool_result", stream)] == [False, False]
    assert server.files() == {"old.txt": "old"}
    session = (await server.http.get(f"/sessions/{server.id}")).json()
    assert session["terminal_mode"] == "bypass"


async def test_an_error_while_planning(server: JobServer) -> None:
    server.model.script = [ProviderError("LM Studio does not answer.")]
    stream = events(await server.post(goal="Something"))
    assert stream[-1] == ("error", {"message": "LM Studio does not answer."})
    assert "done" not in dict(stream)
    job = await server.job()
    assert (job["status"], job["tasks"]) == ("ready", [])
    assert "could not make a plan" in job["note"]


async def test_stop_while_planning(server: JobServer) -> None:
    server.model.script = [SILENT]
    planning = asyncio.create_task(server.post(goal="Something"))
    await server.model.waiting.wait()
    await server.pause()
    stream = events(await planning)
    assert [k for k, _ in stream][-2:] == ["job", "done"]
    job = await server.job()
    assert (job["status"], job["goal"]) == ("paused", "Something")
    assert "cut short" in job["note"]


async def test_a_new_job_replaces_one_that_is_done_or_not_begun(server: JobServer) -> None:
    first = await server.plan("One", ONE)
    second = await server.plan("Two", ONE)
    assert second["goal"] == "Two" and second["id"] != first["id"]
    await server.run(edit("a.txt", "1"), "Added it.")
    assert (server.root / ".harness/save-points.git").is_dir()
    await server.plan("Three", ONE, ONE)
    assert not (server.root / ".harness/save-points.git").exists()

    running = await server.run_until_silent(SILENT)
    await server.pause()
    await running
    refused = await server.post(goal="Four")
    assert refused.status_code == 409 and "not done" in refused.json()["detail"]
    assert (await server.http.delete(f"/sessions/{server.id}/job")).status_code == 204
    assert await server.job() is None
    await server.plan("Four", ONE)


# --------------------------------------------------------------------------- tests


async def test_a_task_that_fails_twice_and_then_works(calc: JobServer) -> None:
    await calc.plan("Add mul", ONE, check=PYTEST)
    stream = await calc.run(
        edit("calc.py", MUL_WRONG), edit("test_mul.py", TEST_MUL), "Added mul.",
        edit("calc.py", MUL_WRONG + "\n# better?\n"), "Fixed it.",
        call("read", path="calc.py"), edit("calc.py", MUL), edit("test_mul.py", TEST_MUL), "Now mul multiplies.",
    )  # fmt: skip
    assert [c["good"] for c in only("job_check", stream)] == [False, False, True]
    assert [t["attempt"] for t in only("job_task", stream)] == [1, 2, 3]
    task = (await calc.job())["tasks"][0]
    assert (task["status"], task["tries"], task["result"]) == ("done", 3, "Now mul multiplies.")

    # The second try sees only the error, behind what was done in the first
    request = next(r for r in calc.model.requests if "1 test fails" in str(r.messages[-1]["content"]))
    message = request.messages[-1]["content"]
    assert message.startswith("1 test fails: test_mul.\n")
    assert "test_mul.py::test_mul" in message and "assert 5 == 6" in message
    assert "test_calc" not in message
    assert "It belongs to task 1 of 1: Add mul." in message
    assert message.endswith("Then say in one sentence what you did.")
    assert estimate_tokens(message) < 500
    assert any("Task 1 of 1" in str(m["content"]) for m in request.messages[:-1])
    named = [m["content"] for m in await calc.messages() if m["name"] == "job_check"]
    assert named[0].splitlines()[0] == "1 test fails: test_mul."
    third = calc.model.requests[-4].messages
    assert len(third) == 2 and "Two tries did not work" in third[-1]["content"] and "Added mul" not in third[-1]["content"]


async def test_a_long_first_try_does_not_push_the_task_out_of_sight(tmp_path: Path) -> None:
    async with JobServer(tmp_path, soft_token_cap=2_000) as server:
        for name in "abcd":
            server.write(f"{name}.txt", f"{name} is a line of text\n" * 150)
        server.write("done.txt", "yes")
        await server.plan("The file is called done.txt", ("Write it", "With the word yes."), check="grep yes done.txt")
        looks = [call("read", path=f"{name}.txt") for name in "abcd"]
        stream = await server.run(
            *looks, edit("done.txt", "no"), "Wrote it.", *looks, edit("done.txt", "oh yes"), "Now it says yes.",
        )  # fmt: skip
        assert [c["good"] for c in only("job_check", stream)] == [False, True]
        second = [str(r.messages) for r in server.model.requests[-6:]]
        assert all("Task 1 of 1: Write it" in read and "With the word yes." in read for read in second)


async def test_a_task_that_fails_three_times_and_is_tried_again(calc: JobServer) -> None:
    await calc.plan("Add mul", ONE, ("Next", ""), check=QUICK)
    stream = await calc.run(
        edit("calc.py", MUL_WRONG), edit("test_mul.py", TEST_MUL), "Added mul.", "It is right.", "I am sure.",
    )  # fmt: skip
    job = await calc.job()
    assert (job["status"], _states(job), job["tasks"][0]["tries"]) == ("failed", ["failed", "open"], 3)
    left = "1 test fails: test_mul. The files are as after try 2, which had fewer failing tests."
    assert job["note"] == f"Task 1 did not work out after 3 tries. {left}"
    assert calc.files()["calc.py"] == MUL_WRONG
    assert stream[-1] == ("done", {"content": "", "message": job["note"]})
    point = job["tasks"][0]["save_point"]

    stream = await calc.run(edit("calc.py", MUL), "Now it multiplies.", edit("next.txt", "1"), "Did the next.")
    message = next(r for r in calc.model.requests[-4:] if len(r.messages) == 2).messages[-1]["content"]
    assert f"may be done already, so look first. The last check said: {left}" in message
    job = await calc.job()
    assert (job["status"], job["tasks"][0]["tries"]) == ("done", 1)
    assert job["tasks"][0]["save_point"] == point


async def test_a_failed_task_is_skipped(calc: JobServer) -> None:
    job = await calc.plan("Add mul", ONE, ("Write a README", ""), check=QUICK)
    await calc.run(edit("calc.py", MUL_WRONG), edit("test_mul.py", TEST_MUL), "a b c.", "a b c.", "a b c.")
    skipped = await calc.post(f"/tasks/{job['tasks'][0]['id']}/skip")
    assert (skipped.json()["status"], _states(skipped.json())) == ("paused", ["skipped", "open"])
    assert skipped.json()["note"] == ""

    # What the skipped task broke is not blamed on the next one
    await calc.run(edit("README.md", "add, mul"), "Wrote the README.")
    job = await calc.job()
    assert (job["status"], _states(job)) == ("done", ["skipped", "done"])
    assert job["tasks"][1]["check"] == "1 test fails, the same as before."
    assert job["note"] == "1 of 2 tasks are done, 1 skipped."
    again = await calc.post(f"/tasks/{job['tasks'][1]['id']}/skip")
    assert again.status_code == 409


async def test_what_failed_before_the_job_is_not_blamed_but_stays_fixed(calc: JobServer) -> None:
    calc.write("test_old.py", "def test_old():\n    from calc import old\n")
    await calc.plan("Work", ("Write a README", ""), ("Fix old", ""), ("More", ""), check=QUICK)
    old = CALC + "\ndef old():\n    pass\n"
    stream = await calc.run(
        edit("README.md", "add"), "Wrote it down.",
        edit("calc.py", old), "Added old.",
        edit("calc.py", "", old="def old():\n    pass\n"), "Tidied it up.",  # breaks what the second task fixed
        edit("calc.py", old + "\n# more\n"), "Brought it back.",
    )  # fmt: skip
    assert [(c["good"], c["for_user"]) for c in only("job_check", stream)] == [
        (True, "1 test fails, the same as before."),
        (True, "All tests pass."),
        (False, "1 test fails: test_old."),
        (True, "All tests pass."),
    ]


async def test_what_broke_since_the_last_run_is_not_blamed(calc: JobServer) -> None:
    job = await calc.plan("Work", ("Write a.txt", ""), check=QUICK)
    await calc.run(edit("a.txt", "a"), "Wrote it down.")
    calc.write("test_mine.py", "def test_mine():\n    assert False\n")  # by the user, some days later
    await calc.put([*job["tasks"], {"title": "Write b.txt"}], QUICK)
    await calc.run(edit("b.txt", "b"), "Wrote it down.")
    job = await calc.job()
    assert (job["status"], job["tasks"][1]["check"]) == ("done", "1 test fails, the same as before.")


async def test_a_task_that_makes_the_tests_hang(calc: JobServer, monkeypatch: pytest.MonkeyPatch) -> None:
    await calc.plan("Add mul", ONE, check=QUICK)
    asked_for: list[int] = []
    real = job_runner.run_check

    async def quick(*args, timeout_s: int, **options):
        asked_for.append(timeout_s)
        return await real(*args, timeout_s=min(timeout_s, 2), **options)

    monkeypatch.setattr(job_runner, "run_check", quick)
    waits = "import time\n\ndef test_wait():\n    time.sleep(60)\n"
    stream = await calc.run(
        edit("test_mul.py", waits), "Added a test.", edit("test_mul.py", TESTS), "It no longer waits.",
    )  # fmt: skip
    checks = only("job_check", stream)
    assert [c["good"] for c in checks] == [False, True]
    assert "did not end within" in checks[0]["for_user"]
    assert "They ran before, so something in your changes stops them now." in calc.model.read(-2)
    assert asked_for == [600, 120, 120]


async def test_a_task_that_removes_the_tests(calc: JobServer) -> None:
    await calc.plan("Add mul", ONE, check=PYTEST)
    stream = await calc.run(
        edit("test_calc.py", "# nothing\n", old=TESTS), "Cleaned up.",
        edit("test_calc.py", TESTS), edit("calc.py", MUL), "The test is back.",
    )  # fmt: skip
    assert [(c["good"], c["for_user"]) for c in only("job_check", stream)] == [
        (False, "No tests were found."), (True, "All tests pass."),
    ]  # fmt: skip
    assert "There were tests before. Bring them back" in calc.model.read(-3)


async def test_tests_that_never_ran_are_not_blamed_but_named(server: JobServer) -> None:
    await server.plan("Write", ("Write a.txt", ""), check="no-such-program-here")
    stream = await server.run(edit("a.txt", "a"), "Wrote it down.")
    job = await server.job()
    why = "The tests could not run: a program is missing or cannot be started (no-such-program-here)."
    assert (job["status"], job["tasks"][0]["check"]) == ("done", why)
    assert job["note"] == f"All tasks are done. The tasks are not checked. {why}"
    assert f"The tasks are not checked. {why}" in [j["note"] for j in only("job", stream)]


async def test_without_tests_a_task_counts_as_done_and_says_so(server: JobServer) -> None:
    await server.plan("Write", ("Write a.txt", ""))
    stream = await server.run(edit("a.txt", "a"), "Wrote it down.")
    task = (await server.job())["tasks"][0]
    assert (task["status"], task["check"]) == ("done", "Not checked, because there is no test command.")
    assert only("job_check", stream) == []


async def test_the_first_tests_of_a_new_project_are_found(server: JobServer) -> None:
    _own_python(server)
    job = await server.plan("A calculator", ("Write a.txt", ""), ONE, ("More", ""))
    assert job["check_command"] == ""
    stream = await server.run(
        edit("a.txt", "a"), "Wrote it down.",
        edit("calc.py", MUL_WRONG), edit("test_mul.py", TEST_MUL), "Added mul.", edit("calc.py", MUL), "Fixed mul.",
        edit("b.txt", "b"), "Wrote more down.",
    )  # fmt: skip
    job = await server.job()
    assert job["check_command"] == "python -m pytest -q"
    assert [t["check"] for t in job["tasks"]] == [
        "Not checked, because there is no test command.", "All tests pass.", "All tests pass.",
    ]  # fmt: skip
    assert [c["good"] for c in only("job_check", stream)] == [False, True, True]
    notes = {j["note"] for j in only("job", stream)}
    assert "Found tests: python -m pytest -q runs after each task now." in notes


async def test_a_found_command_that_needs_a_yes_is_only_named(
    server: JobServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_runner, "find_test_command", lambda root: "npm test" if (root / "a.txt").exists() else "")
    await server.plan("Write", ("Write a.txt", ""), ("Write b.txt", ""))
    await server.run(edit("a.txt", "a"), "Wrote it down.", edit("b.txt", "b"), "Wrote it down.")
    job = await server.job()
    assert (job["status"], job["check_command"]) == ("done", "")
    assert job["note"] == (
        "All tasks are done. Found tests: npm test. Enter this command in the list, and it runs after each task."
    )


async def test_a_command_that_the_user_took_away_is_not_looked_for_again(calc: JobServer) -> None:
    _own_python(calc)
    calc.model.script = [call("read", path="calc.py"), "1. Do it.", task_list(ONE)]
    await calc.post(goal="Add mul")
    job = await calc.job()
    assert job["check_command"] == "python -m pytest -q"
    await calc.put(job["tasks"], "")
    await calc.run(edit("calc.py", MUL_WRONG), "Added mul.")
    job = await calc.job()
    assert (job["status"], job["check_command"]) == ("done", "")


def _own_python(server: JobServer) -> None:
    """Give the project a Python of its own that has pytest."""
    program = server.root / ".venv/bin/python"
    program.parent.mkdir(parents=True)
    program.write_text(f'#!/bin/sh\nexec {PYTEST.split()[0]} "$@"\n')
    program.chmod(0o755)
    (server.root / ".venv/lib/python3.13/site-packages/pytest").mkdir(parents=True)


# --------------------------------------------------------------------------- tries that end early


async def test_an_error_of_the_model_server_is_a_failed_try(calc: JobServer) -> None:
    await calc.plan("Add mul", ONE, check=QUICK)
    stream = await calc.run(ProviderError("The engine crashed."), edit("calc.py", MUL), "Added mul.")
    assert "error" not in dict(stream)
    assert [c["good"] for c in only("job_check", stream)] == [False, True]
    assert only("job_check", stream)[0]["for_user"] == "The answer broke off with an error: The engine crashed."
    assert "Go on where you stopped." in calc.model.read(-2)
    assert (await calc.job())["status"] == "done"

    calc.write("calc.py", CALC)
    await calc.plan("Add mul", ONE, check=QUICK)
    stream = await calc.run(*[ProviderError("The engine crashed.")] * 3)
    job = await calc.job()
    assert job["status"] == "failed" and "The engine crashed." in job["note"]
    assert stream[-1][0] == "done"


async def test_pause_while_it_waits_after_an_error(server: JobServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(job_runner, "_ERROR_WAITS_S", (60, 60))
    await server.plan("Write", ("Write a.txt", ""))
    server.model.script = [ProviderError("The engine crashed.")]
    running = asyncio.create_task(server.post("/run"))

    async def failed_once() -> bool:
        return bool((await server.job())["tasks"][0]["check"])

    await _until(failed_once)
    await server.pause()
    async with asyncio.timeout(5):
        await running
    assert (await server.job())["status"] == "paused"


async def test_a_try_that_the_app_ended_is_not_good(tmp_path: Path) -> None:
    async with JobServer(tmp_path, max_steps_per_turn=2) as server:
        await server.plan("Write", ("Write a.txt", ""))
        stream = await server.run(
            edit("a.txt", "a"), call("read", path="a.txt"), edit("a.txt", "b"), "Wrote it down.",
        )  # fmt: skip
        assert only("job_check", stream) == [{"good": False, "for_user": "Stopped after 2 steps.", "attempt": 1}]
        assert "Do it in a different, simpler way." in server.model.read(-2)
        assert (await server.job())["tasks"][0]["tries"] == 2


async def test_a_model_that_only_talks_is_asked_once_more(server: JobServer) -> None:
    await server.plan("Write", ("Write a.txt", ""), ("Look at it", ""))
    stream = await server.run(
        "You could write a.txt.", edit("a.txt", "a"), "Wrote it down.",
        "It looks good.", "It looks good, so nothing has to change.",
    )  # fmt: skip
    assert [c["for_user"] for c in only("job_check", stream)] == ["Nothing was changed."] * 2
    job = await server.job()
    assert _states(job) == ["done", "done"]
    assert job["tasks"][1]["check"].startswith("Nothing was changed. Not checked")

    await server.plan("Write", ("Write a.txt", ""))
    crash = ProviderError("The engine crashed.")
    await server.run(crash, crash, "You could write a.txt.")
    assert (await server.job())["note"] == "Task 1 did not work out after 3 tries. Nothing was changed."


# --------------------------------------------------------------------------- pause and go on


async def test_pause_in_the_middle_and_go_on(calc: JobServer) -> None:
    await calc.plan("Add mul", ("Write a.txt", ""), ONE, check=QUICK)
    running = await calc.run_until_silent(
        edit("a.txt", "a"), "Wrote it down.", edit("calc.py", MUL_WRONG), SILENT
    )
    live = await calc.job()
    assert (live["status"], _states(live)) == ("running", ["done", "running"])
    await calc.pause()
    stream = events(await running)
    assert [k for k, _ in stream][-2:] == ["job", "done"] and "aborted" not in dict(stream)
    paused = await calc.job()
    assert (paused["status"], _states(paused), paused["note"]) == ("paused", ["done", "open"], "")
    point = paused["tasks"][1]["save_point"]
    assert point is not None

    stream = await calc.run(edit("test_mul.py", TEST_MUL), "Added a test.", edit("calc.py", MUL), "Fixed mul.")
    job = await calc.job()
    assert job["status"] == "done"
    assert job["tasks"][1]["save_point"] == point
    # What the half done task broke is still its own fault, and nothing of it is in the context
    assert [c["good"] for c in only("job_check", stream)] == [False, True]
    first = calc.model.requests[-4]
    assert len(first.messages) == 2
    assert "A part of this task may be done already" in first.messages[1]["content"]


async def test_pause_while_the_tests_run_and_while_a_question_is_open(calc: JobServer) -> None:
    started = calc.root.parent / "started"
    waits = f"import pathlib, time\n\ndef test_wait():\n    pathlib.Path('{started}').touch()\n    time.sleep(30)\n"
    calc.write("test_wait.py", waits)
    await calc.plan("Add mul", ONE, check=QUICK)
    running = asyncio.create_task(calc.post("/run"))

    async def tests_run() -> bool:
        return started.exists()

    await _until(tests_run)
    await calc.pause()
    await asyncio.wait_for(running, timeout=10)
    assert (await calc.job())["status"] == "ready"  # no task had begun

    (calc.root / "test_wait.py").unlink()
    await calc.http.patch(f"/sessions/{calc.id}", json={"terminal_mode": "advanced"})
    calc.model.script = [edit("calc.py", MUL)]
    running = asyncio.create_task(calc.post("/run"))
    await _until(lambda: _questions(calc))
    await calc.pause()
    await asyncio.wait_for(running, timeout=10)
    job = await calc.job()
    assert (job["status"], _states(job)) == ("paused", ["open"])
    assert calc.files()["calc.py"] == CALC


async def test_a_question_in_a_job_waits_until_the_user_is_back(
    server: JobServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("harnass.server.live_turns._ANSWER_TIMEOUT_S", 0.1)
    await server.http.patch(f"/sessions/{server.id}", json={"terminal_mode": "advanced"})
    server.model.script = [edit("a.txt", "a"), "The user did not answer."]
    await server.http.post(f"/sessions/{server.id}/chat", json={"message": "Write a.txt"})
    assert server.files() == {}

    await server.plan("Write", ("Write a.txt", ""))
    server.model.script = [edit("a.txt", "a"), "Wrote it down."]
    running = asyncio.create_task(server.post("/run"))
    await _until(lambda: _questions(server))
    await asyncio.sleep(0.4)
    question = (await _questions(server))[0]["request_id"]
    await server.http.post(f"/sessions/{server.id}/permissions/{question}", json={"scope": "once"})
    await running
    assert (await server.job())["status"] == "done" and server.files() == {"a.txt": "a"}


async def test_closing_the_stream_pauses_the_job(calc: JobServer) -> None:
    await calc.plan("Write", ("Write a.txt", ""))
    running = await calc.run_until_silent(SILENT)
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)


    async def paused() -> bool:
        return (await calc.job())["status"] == "paused"

    await _until(paused)


async def test_the_app_is_closed_in_the_middle(tmp_path: Path) -> None:
    async with JobServer(tmp_path) as server:
        await server.plan("Write", ("Write a.txt", ""), ("Write b.txt", ""))
        running = await server.run_until_silent(edit("a.txt", "a"), "Wrote it down.", edit("b.txt", "?"), SILENT)
        crashed = server.job_file.read_text()  # what is on disk if the power fails now
        assert json.loads(crashed)["job"]["status"] == "running"
        await server.pause()
        await running
        server.job_file.write_text(crashed)

    async with JobServer(tmp_path) as server:
        job = await server.job()
        assert (job["status"], _states(job)) == ("paused", ["done", "open"])
        await server.run(call("read", path="b.txt"), edit("b.txt", "b"), "Wrote it down.")
        assert (await server.job())["status"] == "done"
        assert server.files() == {"a.txt": "a", "b.txt": "b"}


async def test_a_broken_file_does_not_break_the_session(server: JobServer) -> None:
    await server.plan("Write", ("Write a.txt", ""))
    server.job_file.write_text('{"job": {"id": "x", "ses')
    assert await server.job() is None
    assert (await server.post("/run")).status_code == 404
    server.model.script = ["Hello."]
    answer = await server.http.post(f"/sessions/{server.id}/chat", json={"message": "Hi"})
    assert "event: done" in answer.text
    await server.plan("Write", ("Write a.txt", ""))
    assert len((await server.job())["tasks"]) == 1


async def test_two_starts_at_the_same_time(server: JobServer) -> None:
    await server.plan("Write", ("Write a.txt", ""))
    server.model.script = [edit("a.txt", "a"), "Wrote it down."]
    answers = await asyncio.gather(server.post("/run"), server.post("/run"))
    assert sorted(a.status_code for a in answers) == [200, 409]
    assert (await server.job())["status"] == "done"


async def test_pause_and_go_on_at_once(server: JobServer) -> None:
    await server.plan("Write", ("Write a.txt", ""))
    running = await server.run_until_silent(SILENT)
    await server.pause()
    refused = await server.put([])  # it would be lost, because the job still saves how far it came
    assert refused.status_code == 409 and "stopping" in refused.json()["detail"]
    stream = await server.run(edit("a.txt", "a"), "Wrote it down.")
    assert stream[-1][1]["message"] == "All tasks are done."
    assert events(await running)[-1][0] == "done"
    assert (await server.job())["status"] == "done"


async def test_what_is_refused_while_a_job_runs_and_a_message_when_it_does_not(server: JobServer) -> None:
    job = await server.plan("Write", ("Write a.txt", ""), ("Write b.txt", ""))
    base, task = f"/sessions/{server.id}/job", job["tasks"][1]["id"]
    running = await server.run_until_silent(SILENT)
    refused = [
        await server.put([], ""), await server.http.delete(base), await server.post(goal="New"),
        await server.post(f"/tasks/{task}/skip"), await server.http.get(f"{base}/tasks/{task}/back"),
        await server.post(f"/tasks/{task}/back"), await server.post("/undo"), await server.post("/run"),
        await server.http.post(f"/sessions/{server.id}/chat", json={"message": "Hi"}),
    ]  # fmt: skip
    assert {(r.status_code, r.json()["detail"]) for r in refused} == {(409, "The job is running. Pause it first.")}
    await server.pause()
    await running

    server.model.script = ["Hello."]
    answer = await server.http.post(f"/sessions/{server.id}/chat", json={"message": "Hi"})
    assert "event: done" in answer.text and (await server.job())["status"] == "paused"


async def test_a_job_needs_a_code_session_that_may_edit(server: JobServer) -> None:
    await server.plan("Write", ("Write a.txt", ""))
    await server.http.patch(f"/sessions/{server.id}", json={"terminal_mode": "basic"})
    refused = await server.post("/run")
    assert refused.status_code == 409 and "Allow edits" in refused.json()["detail"]

    server.id = (await server.http.post("/sessions", json={"chat_only": True, "active_model_id": "m"})).json()["id"]
    assert await server.job() is None
    assert (await server.post(goal="Write")).status_code == 409
    server.id = "unknown"
    assert (await server.http.get("/sessions/unknown/job")).status_code == 404


# --------------------------------------------------------------------------- going back


async def test_go_back_with_a_preview_and_undo(calc: JobServer) -> None:
    await calc.plan("Work", ("Write a.txt", ""), ONE, ("Write b.txt", ""), check=QUICK)
    await calc.run(
        edit("a.txt", "a"), "Wrote a.txt.", edit("calc.py", MUL), edit("test_mul.py", TEST_MUL), "Added mul.",
        edit("b.txt", "b"), "Wrote b.txt.",
    )  # fmt: skip
    done, files = await calc.job(), calc.files()
    second = f"/tasks/{done['tasks'][1]['id']}/back"

    preview = (await calc.http.get(f"/sessions/{calc.id}/job{second}")).json()
    assert sorted(preview["deletes"]) == ["b.txt", "test_mul.py"] and preview["restores"] == ["calc.py"]
    assert calc.files() == files

    went = (await calc.post(second)).json()
    assert (went["restored"], sorted(went["deleted"])) == (["calc.py"], ["b.txt", "test_mul.py"])
    assert (went["job"]["status"], _states(went["job"])) == ("paused", ["done", "open", "open"])
    assert went["job"]["can_undo"] and went["job"] == await calc.job()
    assert not went["job"]["tasks"][1]["save_point"] and not went["job"]["tasks"][2]["result"]
    assert calc.files() == {"calc.py": CALC, "test_calc.py": TESTS, "a.txt": "a"}
    assert (await calc.http.get(f"/sessions/{calc.id}/job{second}")).status_code == 409

    undone = (await calc.post("/undo")).json()
    assert calc.files() == files
    assert undone["job"] | {"updated_at": ""} == done | {"updated_at": ""}
    assert (await calc.post("/undo")).status_code == 409


async def test_after_going_back_the_model_does_not_read_that_it_was_done(calc: JobServer) -> None:
    await calc.plan("Work", ("Write a.txt", ""), ONE, check=QUICK)
    await calc.run(edit("a.txt", "a"), "Wrote a.txt.", edit("calc.py", MUL), "Added the function mul to calc.py.")
    task = (await calc.job())["tasks"][1]["id"]
    await calc.post(f"/tasks/{task}/back")
    await calc.run(call("read", path="calc.py"), edit("calc.py", MUL), "Added it.")
    message = calc.model.read(-3)
    assert message.startswith("Task 2 of 2: Add mul") and "Added the function mul" not in message
    assert "may be done already" not in message
    assert not (await calc.job())["can_undo"]


async def test_going_back_also_clears_what_was_said_in_failed_tries(calc: JobServer) -> None:
    await calc.plan("Work", ONE, check=QUICK)
    said = "Added the function mul to calc.py."
    await calc.run(edit("calc.py", MUL_WRONG), edit("test_mul.py", TEST_MUL), said, said, said)
    job = await calc.job()
    assert job["status"] == "failed"
    went = (await calc.post(f"/tasks/{job['tasks'][0]['id']}/back")).json()
    assert (went["job"]["status"], went["job"]["note"]) == ("ready", "")
    calc.model.script = ["Hello."]
    await calc.http.post(f"/sessions/{calc.id}/chat", json={"message": "What about the function mul?"})
    assert said not in str(calc.model.requests[-1].messages)
    await calc.run(call("read", path="calc.py"), edit("calc.py", MUL), "Added it.")
    assert said not in str(calc.model.requests[-1].messages)
    assert (await calc.job())["status"] == "done"


async def test_what_the_user_said_between_two_tasks_comes_back(calc: JobServer) -> None:
    await calc.plan("Work", ("Write a.txt", ""), ("Add a power function", "In calc.py."))
    running = await calc.run_until_silent(edit("a.txt", "a"), "Wrote a.txt.", SILENT)
    await calc.pause()
    await running
    calc.model.script = ["Understood."]
    wish = "The power function must be called pow2."
    await calc.http.post(f"/sessions/{calc.id}/chat", json={"message": wish})
    await calc.run(edit("calc.py", CALC + "\n"), "Added it.")
    message = calc.model.read(-2)
    assert f'The user said: "{wish}"' in message
    assert message.count("Add a power function") == 1  # not the earlier message of the app
    assert message.index(wish) < message.index("Task 2 of 2")


# --------------------------------------------------------------------------- the list and the session


async def test_change_the_list(server: JobServer) -> None:
    job = await server.plan("Write", ("Write a.txt", ""), ("Write b.txt", ""), ("Write c.txt", ""))
    a, b, c = job["tasks"]
    running = await server.run_until_silent(edit("a.txt", "a"), "Wrote it down.", SILENT)
    await server.pause()
    await running

    changed = (await server.put([c, {"title": " New ", "details": "x"}, b | {"title": "Later"}, a | {"title": "?"}])).json()
    assert [t["title"] for t in changed["tasks"]] == ["Write a.txt", "Write c.txt", "New", "Later"]
    assert [t["id"] for t in changed["tasks"][:2]] == [a["id"], c["id"]]
    assert changed["tasks"][3]["id"] == b["id"] and changed["status"] == "paused"
    assert changed["tasks"][3]["save_point"] is None  # what comes before it now would be lost too

    emptied = (await server.put([])).json()
    assert (emptied["status"], _states(emptied)) == ("done", ["done"])
    refused = await server.post("/run")
    assert refused.status_code == 409 and refused.json()["detail"] == "All tasks are done. Add a task first."
    many = [{"title": str(n)} for n in range(20)]
    assert (await server.put(many)).json()["detail"] == "A job has at most 20 tasks."
    assert (await server.put([{"title": "  "}])).json()["detail"] == "Every task needs a title."
    assert (await server.put(many[:19])).json()["status"] == "paused"


async def test_deleting_the_session_drops_its_save_points(server: JobServer) -> None:
    await server.plan("Write", ("Write a.txt", ""))
    running = await server.run_until_silent(edit("a.txt", "a"), SILENT)
    assert (server.root / ".harness/save-points.git").is_dir()
    await server.http.delete(f"/sessions/{server.id}")
    await running
    assert not (server.root / ".harness/save-points.git").exists()
    assert not server.job_file.exists()
    assert server.files() == {"a.txt": "a"}


async def test_an_error_in_the_app_leaves_a_job_that_can_go_on(
    server: JobServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    await server.plan("Write", ("Write a.txt", ""))

    async def broken(*_: object, **__: object) -> None:
        raise RuntimeError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(job_runner.ChunkArchiver, "checkpoint", broken)
        stream = events(await server.post("/run"))
    assert stream[-1] == ("error", {"message": "RuntimeError: disk full"})
    job = await server.job()
    assert (job["status"], stream[-2]) == ("ready", ("job", job))
    assert "disk full" in job["note"]
    await server.run(edit("a.txt", "a"), "Wrote it down.")
    assert (await server.job())["status"] == "done"




async def test_long_job_checkpoints_without_confirmation(server: JobServer) -> None:
    await server.plan("Write two notes.", ("First", "Write a.txt."), ("Second", "Write b.txt."))
    server.model.script += [edit("a.txt", "one"), "Wrote a.", edit("b.txt", "two"), "Wrote b."]
    stream = events(await server.post("/run", engine_context_length=16_384))
    assert (await server.job())["status"] == "done"
    assert not only("permission_request", stream) and not await _questions(server)
    archived = (await server.http.get(f"/sessions/{server.id}/archives")).json()
    tasks = [chunk for chunk in archived["chunks"] if chunk["kind"] == "checkpoint"]
    assert len(tasks) == 3  # the plan, then each of the two tasks
    assert not archived["compressed_summary"]


# --------------------------------------------------------------------------- a second look at a Node project

NODE_CALC = "export const add = (a, b) => a + b;\n"
NODE_SUB_WRONG = NODE_CALC + "export const sub = (a, b) => b - a;\n"
NODE_SUB = NODE_CALC + "export const sub = (a, b) => a - b;\n"
NODE_TESTS = (
    "import test from 'node:test';\nimport assert from 'node:assert/strict';\nimport { add } from '../calc.mjs';\n\n"
    "test('add', () => { assert.equal(add(1, 2), 3); });\n"
)
NODE_FOUND = {
    "file": "calc.mjs", "line": 2, "what": "sub subtracts the wrong way round", "severity": "high",
    "confidence": "high", "evidence": "b - a", "asked": "sub gives a minus b",
    "test": NODE_TESTS.replace("{ add }", "{ sub }").split("\n\n")[0] + "\n\ntest('sub', () => { assert.equal(sub(3, 1), 2); });\n",
}  # fmt: skip
needs_node = pytest.mark.skipif(not __import__("shutil").which("node"), reason="Node.js is not installed")


@pytest.fixture
async def node_job(tmp_path: Path) -> AsyncIterator[JobServer]:
    async with JobServer(tmp_path, second_look=True) as running:
        running.write("calc.mjs", NODE_CALC)
        running.write("test/calc.test.mjs", NODE_TESTS)
        await running.plan("Add sub", ("Add sub", "In calc.mjs. sub gives a minus b."), check="node --test")
        yield running


def _own_tests(server: JobServer) -> list[Path]:
    return list(server.root.rglob("harness-second-look-*"))


@needs_node
async def test_a_failing_node_test_proves_a_mistake_of_a_job(node_job: JobServer) -> None:
    stream = await node_job.run(edit("calc.mjs", NODE_SUB_WRONG), "Added sub.", json.dumps({"mistakes": [NODE_FOUND]}),
                                edit("calc.mjs", NODE_SUB), "Turned it round.")  # fmt: skip
    job = await node_job.job()
    assert job["status"] == "done" and node_job.files()["calc.mjs"] == NODE_SUB
    assert job["tasks"][0]["check"].endswith("sub subtracts the wrong way round, and it is repaired.")
    assert "assert.equal(sub(3, 1), 2)" in node_job.model.read(-2)
    assert only("job_check", stream)[-1]["for_user"].startswith("A second look found a mistake")
    assert _own_tests(node_job) == [] and node_job.files()["test/calc.test.mjs"] == NODE_TESTS


@needs_node
async def test_a_node_test_that_does_not_load_or_checks_nothing_proves_nothing(node_job: JobServer) -> None:
    no_export = {**NODE_FOUND, "test": NODE_FOUND["test"].replace("{ sub }", "{ nothing as sub }")}
    always = {**NODE_FOUND, "test": NODE_FOUND["test"].replace("assert.equal(sub(3, 1), 2)", "assert.ok(true)")}
    stream = await node_job.run(edit("calc.mjs", NODE_SUB_WRONG), "Added sub.", json.dumps({"mistakes": [no_export, always]}))
    job = await node_job.job()
    assert (job["status"], job["tasks"][0]["check"]) == ("done", "All tests pass.")
    assert node_job.files()["calc.mjs"] == NODE_SUB_WRONG and _own_tests(node_job) == []
    doubts = only("test_check", stream)[-1]
    assert doubts["for_user"] == "A second look has 2 doubts that no test proves"
    assert "its test did not load" in doubts["detail"] and "its test checks nothing" in doubts["detail"]


@needs_node
async def test_a_repair_that_takes_out_a_test_does_not_count(node_job: JobServer) -> None:
    """Tests that pass because a repair took one out prove no repair, so the work from before comes back."""
    stream = await node_job.run(edit("calc.mjs", NODE_SUB_WRONG), "Added sub.", json.dumps({"mistakes": [NODE_FOUND]}),
                                edit("calc.mjs", NODE_SUB), call("read", path="test/calc.test.mjs"),
                                edit("test/calc.test.mjs", "", old="test('add', () => { assert.equal(add(1, 2), 3); });\n"),
                                "Turned it round.")  # fmt: skip
    job = await node_job.job()
    assert job["tasks"][0]["check"].endswith("which is not repaired.")
    assert node_job.files()["test/calc.test.mjs"] == NODE_TESTS and node_job.files()["calc.mjs"] == NODE_SUB_WRONG
    assert only("job_check", stream)
