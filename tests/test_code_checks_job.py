"""The checks of a long job: the note about a broken file, the clean start and the second look."""

import asyncio
import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from harnass.engine import job_runner, second_look
from harnass.engine.task_changes import TaskChanges
from harnass.storage import WorkspaceLayout
from tests.fakes.jobs import PYTEST, QUICK, SILENT, JobServer, call, edit, events, only

CALC = "def add(a, b):\n    return a + b\n"
TESTS = "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"
MUL = CALC + "\ndef mul(a, b):\n    return a * b\n"
WRONG = CALC + "\ndef mul(a, b):\n    return a + b\n"
TEST_MUL = "from calc import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"
ONE = ("Add mul", "In calc.py, with a test in test_mul.py.")


@pytest.fixture
async def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[JobServer]:
    monkeypatch.setattr(job_runner, "_ERROR_WAITS_S", (0, 0))
    async with JobServer(tmp_path) as running:
        running.write("calc.py", CALC)
        running.write("test_calc.py", TESTS)
        running.write("notes.txt", "mine\n")
        yield running


def user_writes(server: JobServer, name: str, text: str, then: object):
    """The user types in a file while the model is busy."""

    def step(_request):
        server.write(name, text)
        return then

    return step


async def test_a_syntax_mistake_is_repaired_because_of_the_note(server: JobServer) -> None:
    await server.plan("Settings", ("Write a.toml", ""), check="")
    await server.run(edit("a.toml", "a = \n"), edit("a.toml", "a = 1\n", "a = \n"), "Wrote it.")
    told = server.model.read(-2)
    assert "The file is saved, but line 1 is not valid TOML" in told and "Repair it now." in told
    assert "saved, but" not in server.model.read(-1)


async def test_a_clean_start_takes_back_only_what_the_task_changed(server: JobServer) -> None:
    await server.plan("Add mul", ONE, check=PYTEST)
    stream = await server.run(
        edit("calc.py", WRONG), edit("test_mul.py", TEST_MUL), "Added mul.",
        user_writes(server, "notes.txt", "typed during the job\n", "Sure."),
        "What is left?",
    )  # fmt: skip
    # The third request of the model starts over: fresh, short, and without the files of the task
    third = server.model.requests[-1].messages
    assert len(third) == 2
    said = third[-1]["content"]
    assert "Two tries did not work" in said and "test_mul" in said
    assert only("job_check", stream)[-1]["attempt"] == 3
    # The third try did nothing, so the second one comes back, and the user's file is as typed
    files = server.files()
    assert files["notes.txt"] == "typed during the job\n"
    assert files["calc.py"] == WRONG and files["test_mul.py"] == TEST_MUL
    assert "as after try 2" in (await server.job())["tasks"][0]["check"]


async def test_a_file_the_user_changed_after_the_model_is_never_written(server: JobServer) -> None:
    await server.plan("Add mul", ONE, check=PYTEST)
    mine = WRONG + "\n# my own line\n"
    await server.run(
        edit("calc.py", WRONG), edit("test_mul.py", TEST_MUL), "Added mul.",
        user_writes(server, "calc.py", mine, "Sure."),
        "What is left?",
    )  # fmt: skip
    assert server.files()["calc.py"] == mine


async def test_what_a_command_made_is_taken_back_too(server: JobServer) -> None:
    await server.http.patch(f"/sessions/{server.id}", json={"terminal_mode": "bypass"})
    server.write("make.py", "open('made.txt', 'w').write('x')\nopen('notes.txt', 'a').write('more')\n")
    await server.plan("Add mul", ONE, check=PYTEST)
    seen = []

    def third(_request):
        seen.append(server.files())
        return "Nothing."

    await server.run(
        call("run", command=f"{sys.executable} make.py"), edit("calc.py", WRONG), edit("test_mul.py", TEST_MUL),
        "Added mul.", "Sure.", third,
    )  # fmt: skip
    assert "made.txt" not in seen[0] and "test_mul.py" not in seen[0]
    assert seen[0]["notes.txt"] == "mine\n" and seen[0]["calc.py"] == CALC


async def test_the_best_try_stays_when_the_third_is_worse(server: JobServer) -> None:
    await server.plan("Add mul", ONE, check=PYTEST)
    worse = "def add(a, b):\n    return 0\n\ndef mul(a, b):\n    return a + b\n"
    await server.run(
        edit("calc.py", WRONG), edit("test_mul.py", TEST_MUL), "Added mul.", "Sure.",
        call("read", path="calc.py"), edit("calc.py", worse), edit("test_mul.py", TEST_MUL), "Done.",
    )  # fmt: skip
    job = await server.job()
    assert job["status"] == "failed"
    assert server.files()["calc.py"] == WRONG
    assert job["tasks"][0]["check"].endswith("The files are as after try 2, which had fewer failing tests.")


async def test_pause_between_the_tries_keeps_what_the_user_does_meanwhile(server: JobServer) -> None:
    await server.plan("Add mul", ONE, check=PYTEST)
    running = await server.run_until_silent(edit("calc.py", WRONG), edit("test_mul.py", TEST_MUL), SILENT)
    await server.pause()
    await running
    server.write("test_mul.py", TEST_MUL + "\n# mine\n")
    server.write("new.txt", "also mine\n")
    await server.run(
        "Added mul.", "Sure.",
        call("read", path="calc.py"), edit("calc.py", MUL), "Done now.",
    )  # fmt: skip
    files = server.files()
    assert files["test_mul.py"] == TEST_MUL + "\n# mine\n" and files["new.txt"] == "also mine\n"
    assert files["calc.py"] == MUL
    assert (await server.job())["status"] == "done"


async def test_pause_in_the_clean_start(server: JobServer) -> None:
    await server.plan("Add mul", ONE, check=PYTEST)
    running = await server.run_until_silent(
        edit("calc.py", WRONG), edit("test_mul.py", TEST_MUL), "Added mul.", "Sure.", SILENT
    )
    assert server.files()["calc.py"] == CALC and server.files()["notes.txt"] == "mine\n"
    await server.pause()
    events(await running)
    assert (await server.job())["status"] == "paused"


# --------------------------------------------------------------------------- the second look

SUB_WRONG = MUL + "\ndef sub(a, b):\n    return b - a\n"
SUB = MUL + "\ndef sub(a, b):\n    return a - b\n"
INVENTED = {
    "file": "calc.py", "line": 5, "what": "mul is wrong", "asked": "mul gives a times b",
    "test": "from calc import mul\n\ndef test_x():\n    assert mul(2, 3) == 6\n",
}  # fmt: skip
REAL = {
    "file": "calc.py", "line": 8, "what": "sub subtracts the wrong way round", "asked": "sub gives a minus b",
    "test": "from calc import sub\n\ndef test_y():\n    assert sub(3, 1) == 2\n",
}  # fmt: skip
# Its test fails as well, but nobody asked for what it expects
NOT_ASKED = {**REAL, "asked": "sub never goes below zero"}
CANNOT_LOAD = {**REAL, "test": "from calc import nothing\n\ndef test_z():\n    assert False\n"}


def said(*mistakes: dict) -> str:
    return json.dumps({"mistakes": list(mistakes)})


def _leftovers(server: JobServer) -> list[str]:
    return [str(p) for p in server.root.rglob("*harness_second_look*")]


@pytest.fixture
async def looking(tmp_path: Path) -> AsyncIterator[JobServer]:
    async with JobServer(tmp_path, second_look=True) as running:
        running.write("calc.py", CALC)
        running.write("test_calc.py", TESTS)
        details = "In calc.py. mul gives a times b, sub gives a minus b."
        await running.plan("Add mul and sub", ("Add mul and sub", details), check=PYTEST)
        yield running


WORK = (edit("calc.py", SUB_WRONG), edit("test_mul.py", TEST_MUL), "Added both.")


async def test_only_a_proven_mistake_is_repaired(looking: JobServer) -> None:
    stream = await looking.run(*WORK, said(INVENTED, REAL), edit("calc.py", SUB), "Turned it round.")
    job = await looking.job()
    assert job["status"] == "done"
    assert looking.files()["calc.py"] == SUB
    assert job["tasks"][0]["check"].endswith("calc.py, line 8: sub subtracts the wrong way round, and it is repaired.")
    asked = looking.model.requests[-3].messages
    assert len(asked) == 1 and "return b - a" in asked[0]["content"] and "def test_add" in asked[0]["content"]
    told = looking.model.requests[-2].messages[-1]["content"]
    assert "sub(3, 1) == 2" in told and "mul(2, 3)" not in told
    assert only("job_check", stream)[-1]["for_user"].startswith("A second look found a mistake")
    assert _leftovers(looking) == []


async def test_nothing_is_said_when_nothing_is_proven(looking: JobServer) -> None:
    stream = await looking.run(*WORK, said(NOT_ASKED, CANNOT_LOAD))
    job = await looking.job()
    assert (job["status"], job["tasks"][0]["check"]) == ("done", "All tests pass.")
    assert [c["good"] for c in only("job_check", stream)] == [True]
    assert looking.files()["calc.py"] == SUB_WRONG and _leftovers(looking) == []


async def test_a_repair_that_breaks_something_is_taken_back(looking: JobServer) -> None:
    await looking.run(*WORK, said(REAL), edit("calc.py", "def sub(a, b):\n    return a - b\n"), "Done.")
    job = await looking.job()
    assert job["status"] == "done" and job["tasks"][0]["check"].endswith("which is not repaired.")
    assert looking.files()["calc.py"] == SUB_WRONG


async def test_pause_while_it_looks_and_while_it_repairs(looking: JobServer) -> None:
    running = await looking.run_until_silent(*WORK, SILENT)
    await looking.pause()
    await running
    assert (await looking.job())["status"] == "done" and _leftovers(looking) == []


async def test_pause_in_the_middle_of_the_repair_keeps_the_finished_work(looking: JobServer) -> None:
    running = await looking.run_until_silent(*WORK, said(REAL), edit("calc.py", "return 9", "return b - a"), SILENT)
    assert "return 9" in looking.files()["calc.py"]
    await looking.pause()
    await running
    assert looking.files()["calc.py"] == SUB_WRONG and _leftovers(looking) == []
    assert (await looking.job())["status"] == "done"


async def test_a_test_left_by_a_crash_is_removed_and_a_half_repair_undone(looking: JobServer) -> None:
    await looking.run(*WORK, said())
    layout = WorkspaceLayout(looking.root, looking.config.global_config_dir)
    changes = TaskChanges(layout, looking.id)
    changes.data["look"] = changes.state()
    changes.save()
    looking.write("calc.py", CALC)
    changes.after("calc.py")
    second_look.write_test(layout, looking.id, "test_harness_second_look_1.py", "def test(): pass\n")
    await looking.job()
    assert _leftovers(looking) == [] and looking.files()["calc.py"] == SUB_WRONG


async def test_in_a_session_that_asks_the_test_runs_only_after_a_yes(looking: JobServer) -> None:
    await looking.http.patch(f"/sessions/{looking.id}", json={"terminal_mode": "advanced"})
    looking.model.script = [edit("calc.py", SUB_WRONG), "Added both.", said(REAL)]
    running = asyncio.create_task(looking.post("/run"))
    answered = []
    async with asyncio.timeout(30):
        while len(answered) < 2:
            for question in (await looking.http.get(f"/sessions/{looking.id}/permissions")).json():
                answered.append(question)
                body = {"scope": "once" if len(answered) == 1 else "deny"}
                reply = await looking.http.post(f"/sessions/{looking.id}/permissions/{question['request_id']}", json=body)
                assert reply.status_code == 200, reply.text
            await asyncio.sleep(0.05)
    await running
    assert "harness_second_look" in answered[1]["diff_preview"]
    assert _leftovers(looking) == [] and (await looking.job())["status"] == "done"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("python -m pytest -q -p no:asyncio tests -k add", ("pytest", "", "python -m pytest -q -p no:asyncio")),
        ("cd api && uv run pytest tests/unit", ("pytest", "api", "uv run pytest")),
        ("python3 -m unittest discover -s tests", ("unittest", "", "python3 -m unittest")),
        ("go test ./...", ("go", "", "go test")),
        ("cargo test", None),
        ("make check", None),
    ],
)
def test_which_tools_can_run_one_test(tmp_path: Path, command: str, expected: tuple | None) -> None:
    found = second_look.find_runner(command, tmp_path)
    assert (tuple(found) if found else None) == expected


def test_a_long_diff_is_cut_to_the_largest_parts() -> None:
    before = "".join(f"a{i} = {i}\n" for i in range(2_000)).encode()
    lines = before.decode().splitlines(keepends=True)
    lines[10] = "small = 1\n"
    lines[500:700] = [f"big{i} = 1\n" for i in range(200)]
    lines[900:1000] = [f"mid{i} = 1\n" for i in range(100)]
    diff = second_look.diff_of([("a.py", before, "".join(lines).encode())])
    assert len(diff.splitlines()) <= 301 and "-a500 = 500" in diff and "small = 1" not in diff


async def test_pause_while_the_proving_test_runs(looking: JobServer) -> None:
    started = looking.root.parent / "started"
    slow = f"import pathlib, time\n\ndef test_slow():\n    pathlib.Path('{started}').touch()\n    time.sleep(30)\n"
    looking.model.script = [*WORK, said({**REAL, "test": slow})]
    running = asyncio.create_task(looking.post("/run"))
    async with asyncio.timeout(20):
        while not started.exists():
            await asyncio.sleep(0.02)
    await looking.pause()
    await asyncio.wait_for(running, timeout=10)
    assert _leftovers(looking) == [] and looking.files()["calc.py"] == SUB_WRONG
    assert (await looking.job())["status"] == "done"


async def test_pause_while_the_question_about_the_test_is_open(looking: JobServer) -> None:
    await looking.http.patch(f"/sessions/{looking.id}", json={"terminal_mode": "advanced"})
    looking.model.script = [edit("calc.py", SUB_WRONG), "Added both.", said(REAL)]
    running = asyncio.create_task(looking.post("/run"))
    seen = 0
    async with asyncio.timeout(30):
        while seen < 2:
            for question in (await looking.http.get(f"/sessions/{looking.id}/permissions")).json():
                seen += 1
                if seen == 1:
                    url = f"/sessions/{looking.id}/permissions/{question['request_id']}"
                    await looking.http.post(url, json={"scope": "once"})
            await asyncio.sleep(0.05)
    await looking.pause()
    await asyncio.wait_for(running, timeout=10)
    assert _leftovers(looking) == [] and (await looking.job())["status"] == "done"
