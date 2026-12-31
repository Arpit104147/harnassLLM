"""The second look: a fresh review of finished work, whose complaints count only when their own test fails."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from harnass.engine import second_look
from harnass.engine.checks import CheckResult
from harnass.engine.second_look import Mistake, Runner
from tests.fakes.jobs import SILENT, JobServer, call, edit, events, only
from tests.test_long_jobs import _own_python

CALC = "def add(a, b):\n    return a + b\n"
TESTS = "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"
SUB_WRONG = CALC + "\ndef sub(a, b):\n    return b - a\n"
SUB = CALC + "\ndef sub(a, b):\n    return a - b\n"
ASK = "Add sub to calc.py. sub gives a minus b."
REAL = {
    "file": "calc.py", "line": 5, "what": "sub subtracts the wrong way round", "severity": "high",
    "confidence": "high", "evidence": "return b - a", "asked": "sub gives a minus b",
    "test": "from calc import sub\n\ndef test_y():\n    assert sub(3, 1) == 2\n",
}  # fmt: skip
NODE = Runner("node", "", "node --test")


def said(*mistakes: dict) -> str:
    return json.dumps({"mistakes": list(mistakes)})


def mistake(test: str, asked: str = "sub gives a minus b") -> Mistake:
    return Mistake("calc.js", 2, "wrong", test, asked)


# --------------------------------------------------------------------------- node


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("node --test", ("node", "", "node --test")),
        ("node --test test/", ("node", "", "node --test")),
        ("cd web && node --test --test-reporter=spec src/a.test.js", ("node", "web", "node --test --test-reporter=spec")),
        ("node --test --test-name-pattern=add", ("node", "", "node --test")),
        ("node --test-only a.js", None),
    ],
)
def test_node_runs_one_test_file(tmp_path: Path, command: str, expected: tuple | None) -> None:
    found = second_look.find_runner(command, tmp_path)
    assert (tuple(found) if found else None) == expected


def test_npm_test_that_runs_node_test(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": "node --test"}}))
    assert second_look.find_runner("npm test", tmp_path) == NODE


def test_node_tests_are_found_by_name_and_by_folder(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src/calc.js").write_text("")
    (tmp_path / "test").mkdir()
    (tmp_path / "test/calc.js").write_text("")
    assert second_look.find_sample(tmp_path, NODE) == tmp_path / "test/calc.js"
    (tmp_path / "src/calc.test.mjs").write_text("")
    (tmp_path / "harness-second-look-1.test.mjs").write_text("")  # one of its own is never a sample
    assert second_look.find_sample(tmp_path, NODE) == tmp_path / "src/calc.test.mjs"


def test_the_test_of_a_node_project_gets_its_module_style(tmp_path: Path) -> None:
    (tmp_path / "test").mkdir()
    sample = tmp_path / "test/calc.test.js"
    sample.write_text("const test = require('node:test');\n")
    imports = "import test from 'node:test';\n"
    name, command = second_look.place(tmp_path, NODE, sample, mistake(imports))
    assert name.startswith("test/harness-second-look-") and name.endswith(".test.mjs")
    assert command == f"node --test {name}"
    assert second_look.place(tmp_path, NODE, sample, mistake("test('x', () => {});"))[0].endswith(".test.cjs")


def _node_run(output: str) -> CheckResult:
    return CheckResult(command="node --test a.test.mjs", ran=True, ok=False, unnamed=["x"], first_error=output)


def test_only_a_node_test_that_ran_and_failed_proves_something() -> None:
    failed = "not ok 1 - sub gives a minus b\n  ---\n  failureType: 'testCodeFailure'\n  code: 'ERR_ASSERTION'\n# fail 1"
    spec = "✖ sub gives a minus b (1.2ms)\n  AssertionError [ERR_ASSERTION]: Expected values to be strictly equal"
    not_found = "# Error [ERR_MODULE_NOT_FOUND]: Cannot find module '/p/nope.js'\nnot ok 1 - a.test.mjs"
    whole_file = "not ok 1 - harness-second-look-1.test.mjs\n  error: 'test failed'\n  code: 'ERR_TEST_FAILURE'"
    no_export = "SyntaxError: The requested module './calc.mjs' does not provide an export named 'nothing'"
    assert second_look.proves(_node_run(failed), NODE)
    assert second_look.proves(_node_run(spec), NODE)
    for output in (not_found, whole_file, no_export, "ReferenceError: sub is not defined\nnot ok 1 - x"):
        assert not second_look.proves(_node_run(output), NODE), output
    assert not second_look.proves(CheckResult(command="node --test", ran=True, ok=True), NODE)


def test_a_node_test_must_import_what_exists(tmp_path: Path) -> None:
    (tmp_path / "calc.mjs").write_text("export const sub = (a, b) => a - b;\n")
    good = "import test from 'node:test';\nimport assert from 'assert/strict';\nimport { sub } from './calc.mjs';\n"
    assert second_look.missing_import(tmp_path, "t.test.mjs", good) == ""
    assert second_look.missing_import(tmp_path, "t.test.mjs", "import { sub } from './nothing.mjs';") == "./nothing.mjs"
    assert second_look.missing_import(tmp_path, "t.test.cjs", "const _ = require('lodash');") == "lodash"


# --------------------------------------------------------------------------- what counts


@pytest.mark.parametrize(
    ("test", "kind"),
    [
        ("def test_x():\n    assert True\n", "pytest"),
        ("from calc import sub\n\ndef test_x():\n    assert sub(1, 2) == sub(1, 2)\n", "pytest"),
        ("import unittest\n\nclass T(unittest.TestCase):\n    def test(self):\n        self.assertEqual(1, 1)\n", "unittest"),
        ("test('x', () => { expect(sub(3, 1)).toBe(sub(3, 1)); });", "vitest"),
        ("test('x', () => { assert.ok(true); });", "node"),
        ("test('x', () => { expect(true).toBe(false); });", "jest"),
    ],
)
def test_a_test_that_checks_nothing_proves_nothing(test: str, kind: str) -> None:
    review = second_look.read_review(said({**REAL, "test": test}), ASK, kind)
    assert review.to_test == [] and [d.why_not for d in review.doubts] == ["its test checks nothing"]


@pytest.mark.parametrize(
    ("test", "kind"),
    [
        (REAL["test"], "pytest"),
        ("test('x', () => { assert.equal(sub(3, 1), 2); });", "node"),
        ("test('x', () => { expect(sub(3, 1)).toBe(2); });", "vitest"),
    ],
)
def test_a_fair_test_may_prove_it(test: str, kind: str) -> None:
    review = second_look.read_review(said({**REAL, "test": test}), ASK, kind)
    assert len(review.to_test) == 1 and review.doubts == []
    found = review.to_test[0]
    assert (found.severity, found.confidence, found.evidence) == ("high", "high", "return b - a")


def test_what_no_test_proves_is_a_doubt_on_its_own() -> None:
    untested = {**REAL, "test": "", "what": "sub may overflow"}
    invented = {**REAL, "asked": "sub never goes below zero", "severity": "low", "confidence": 0.2}
    review = second_look.read_review(said(untested, invented), ASK)
    assert review.to_test == []
    assert [d.why_not for d in review.doubts] == ["it came without a test", "the task does not ask for it"]
    shown = second_look.doubts_event(review.doubts)
    assert shown is not None and shown.type == "test_check"
    assert (shown.data["good"], shown.data["outcome"]) == (True, "not_checked")
    assert shown.data["for_user"] == "A second look has 2 doubts that no test proves"
    assert "sub may overflow (high, high confidence)" in shown.data["detail"]
    assert "(low, low confidence)" in shown.data["detail"]
    assert second_look.doubts_event([]) is None


def test_the_question_names_what_to_look_for_and_stays_short(tmp_path: Path) -> None:
    sample = tmp_path / "test_calc.py"
    sample.write_text(TESTS)
    asked = second_look.prompt_for(ASK, "+    return b - a", tmp_path, sample, "all pass.")
    assert ASK in asked and "Test results: all pass." in asked and "severity" in asked and "fixed seed" in asked
    assert len(second_look.PROMPT) < 1_300  # small models read it after every task


# --------------------------------------------------------------------------- a Code answer


@pytest.fixture
async def code(tmp_path: Path) -> AsyncIterator[JobServer]:
    async with JobServer(tmp_path, second_look=True, test_after_answer=True, rule_check=False) as running:
        running.write("calc.py", CALC)
        running.write("test_calc.py", TESTS)
        _own_python(running)
        yield running


async def _say(server: JobServer, *script, message: str = ASK) -> list:
    server.model.script += script
    return events(await server.http.post(f"/sessions/{server.id}/chat", json={"message": message}))


def _leftovers(server: JobServer) -> list[Path]:
    return list(server.root.rglob("*harness_second_look*"))


WORK = (call("read", path="calc.py"), edit("calc.py", SUB_WRONG), "Added sub.")


async def test_a_proven_mistake_goes_back_once_and_its_test_runs_again(code: JobServer) -> None:
    stream = await _say(code, *WORK, said(REAL), edit("calc.py", SUB), "Turned it round.")
    assert code.model.script == [] and (code.root / "calc.py").read_text() == SUB
    review = code.model.requests[3].messages
    assert len(review) == 1 and "return b - a" in review[0]["content"] and ASK in review[0]["content"]
    told = code.model.read(4)
    assert told.startswith("A second look found a mistake in calc.py, line 5") and "sub(3, 1) == 2" in told
    assert "Do not change the task or the project's tests." in told
    checks = only("test_check", stream)
    assert checks[-1] == {"good": True, "for_user": checks[-1]["for_user"]}
    assert checks[-1]["for_user"].endswith("sub subtracts the wrong way round, and it is repaired.")
    assert stream[-1][0] == "done" and _leftovers(code) == []
    assert (code.root / "test_calc.py").read_text() == TESTS
    # The proven and repaired mistake is kept for the project, linked to its file (0.9.4)
    fixes = (await code.http.get("/memories")).json()
    assert [(m["category"], m["files"], m["stale"]) for m in fixes] == [("bug", ["calc.py"], False)]


async def test_a_repair_that_does_not_work_is_said_and_not_asked_for_again(code: JobServer) -> None:
    stream = await _say(code, *WORK, said(REAL), "I think it is right.")
    assert code.model.script == [] and len(code.model.requests) == 5
    assert only("test_check", stream)[-1]["for_user"].endswith("which is not repaired.")
    assert not only("test_check", stream)[-1]["good"] and _leftovers(code) == []


async def test_doubts_reach_the_user_and_not_the_model(code: JobServer) -> None:
    doubt = {**REAL, "asked": "sub never goes below zero"}
    stream = await _say(code, *WORK, said(doubt, {**REAL, "test": "def test_x():\n    assert True\n"}))
    assert len(code.model.requests) == 4 and stream[-1][0] == "done"
    shown = only("test_check", stream)[-1]
    assert shown["for_user"] == "A second look has 2 doubts that no test proves" and shown["good"]
    assert [m["name"] for m in await code.messages() if m["role"] == "user"] == [None]


async def test_a_test_that_does_not_load_proves_nothing(code: JobServer) -> None:
    broken = {**REAL, "test": "from calc import nothing\n\ndef test_z():\n    assert nothing(1) == 2\n"}
    stream = await _say(code, *WORK, said(broken))
    assert len(code.model.requests) == 4 and (code.root / "calc.py").read_text() == SUB_WRONG
    assert "its test did not load" in only("test_check", stream)[-1]["detail"]


async def test_no_second_look_without_a_code_change_or_without_the_switch(code: JobServer) -> None:
    await _say(code, "Just words.", message="What does add do?")
    assert len(code.model.requests) == 1
    await _say(code, call("read", path="calc.py"), edit("notes.md", "sub"), "Wrote it down.")
    assert len(code.model.requests) == 4
    code.config.second_look = False
    await _say(code, *WORK)
    assert len(code.model.requests) == 7 and code.model.script == []


async def test_it_finds_the_test_command_also_without_tests_after_each_answer(tmp_path: Path) -> None:
    async with JobServer(tmp_path, second_look=True, verify_after_edit=False, rule_check=False) as server:
        server.write("calc.py", CALC)
        server.write("test_calc.py", TESTS)
        _own_python(server)
        stream = await _say(server, *WORK, said(REAL), edit("calc.py", SUB), "Turned it round.")
        assert server.model.script == [] and only("test_check", stream)[-1]["good"]
        assert "Test results" not in server.model.read(3)  # the tests did not run, so nothing is said of them


async def test_stop_while_the_proving_test_runs_removes_it(code: JobServer) -> None:
    started = code.root.parent / "started"
    slow = f"import pathlib, time\n\ndef test_slow():\n    pathlib.Path({str(started)!r}).touch()\n    time.sleep(30)\n"
    code.model.script += [*WORK, said({**REAL, "test": slow})]
    running = asyncio.create_task(code.http.post(f"/sessions/{code.id}/chat", json={"message": ASK}))
    async with asyncio.timeout(30):
        while not started.exists():
            await asyncio.sleep(0.02)
    await code.pause()
    stream = events(await asyncio.wait_for(running, timeout=15))
    assert stream[-1][0] == "aborted" and _leftovers(code) == []
    assert (code.root / "calc.py").read_text() == SUB_WRONG


async def test_stop_while_the_model_looks_again(code: JobServer) -> None:
    code.model.script += [*WORK, SILENT]
    running = asyncio.create_task(code.http.post(f"/sessions/{code.id}/chat", json={"message": ASK}))
    await asyncio.wait_for(code.model.waiting.wait(), timeout=20)
    await code.pause()
    stream = events(await asyncio.wait_for(running, timeout=15))
    assert stream[-1][0] == "aborted" and _leftovers(code) == []
