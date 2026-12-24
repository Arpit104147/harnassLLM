"""The checks of a long job: the note about a broken file, the clean start and the second look."""

import asyncio
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from harnass.engine import job_runner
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
