"""The switch "run the project's tests after an answer that changed files"."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.fakes.jobs import JobServer, call, edit, events, only
from tests.test_long_jobs import _own_python

CALC = "def add(a, b):\n    return a + b\n"
TESTS = "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"


@pytest.fixture
async def server(tmp_path: Path) -> AsyncIterator[JobServer]:
    async with JobServer(tmp_path, test_after_answer=True) as running:
        running.write("calc.py", CALC)
        running.write("test_calc.py", TESTS)
        _own_python(running)
        yield running


async def _say(server: JobServer, *script) -> list:
    server.model.script += script
    body = {"message": "Change add."}
    return events(await server.http.post(f"/sessions/{server.id}/chat", json=body))


async def test_what_broke_goes_back_to_the_model_once(server: JobServer) -> None:
    broken = "def add(a, b):\n    return a - b\n"
    stream = await _say(
        server, call("read", path="calc.py"), edit("calc.py", broken), "Done.",
        edit("calc.py", CALC), "Fixed.",
    )  # fmt: skip
    assert [c["good"] for c in only("test_check", stream)] == [False, True]
    told = server.model.read(-2)
    assert told.startswith("1 test fails") and "Do not weaken the tests" in told
    assert [m["name"] for m in await server.messages() if m["role"] == "user"][-1] == "test_check"


async def test_it_is_asked_only_once_and_tests_that_failed_before_do_not_count(server: JobServer) -> None:
    broken = "def add(a, b):\n    return a - b\n"
    worse = broken + "# still\n"
    stream = await _say(
        server, call("read", path="calc.py"), edit("calc.py", broken), "Done.", edit("calc.py", worse), "Still.",
    )  # fmt: skip
    assert [c["good"] for c in only("test_check", stream)] == [False, False]
    assert stream[-1][0] == "done"
    stream = await _say(server, edit("calc.py", broken), "Again.")
    assert [c["good"] for c in only("test_check", stream)] == [True]


async def test_nothing_runs_without_a_change_or_without_the_switch(server: JobServer) -> None:
    assert only("test_check", await _say(server, "Just words.")) == []
    server.config.test_after_answer = False
    stream = await _say(server, call("read", path="calc.py"), edit("calc.py", CALC + "#\n"), "Done.")
    assert only("test_check", stream) == []


async def test_tests_that_the_answer_wrote_itself_are_run(tmp_path: Path) -> None:
    """A project with no tests before the answer: the tests it wrote are run once it ends."""
    async with JobServer(tmp_path, test_after_answer=True) as fresh:
        fresh.write("calc.py", "def add(a, b):\n    return a - b\n")
        _own_python(fresh)
        stream = await _say(
            fresh, edit("test_calc.py", TESTS), "Wrote a test.", call("read", path="calc.py"), edit("calc.py", CALC), "Fixed.",
        )  # fmt: skip
        assert [c["good"] for c in only("test_check", stream)] == [False, True]
        assert fresh.model.read(-3).startswith("1 test fails")
