"""The app runs a project's tests itself and tells a model only what it needs to fix them."""

import asyncio
import shutil
import sys
import time
from pathlib import Path

import pytest

from harnass.config import TerminalMode
from harnass.engine import answer_tests
from harnass.engine.checks import CheckResult, Outcome, TestStatus, _test_runs, judge, patience, run_check
from tests.fakes.project import Project


PYTEST = f"{sys.executable} -m pytest -q"
UNITTEST = f"{sys.executable} -m unittest"
CALC = "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n"
BROKEN = CALC.replace("a + b", "a - b")
TESTS = """from calc import add, mul

def test_total():
    print("printed", 40 + 2)
    assert add(2, 3) == 5

def test_tax():
    assert mul(3, 4) == 12
"""
CASES = """import unittest
from calc import add

class CalcTest(unittest.TestCase):
    def test_total(self):
        self.assertEqual(add(2, 3), 5)
"""


@pytest.fixture
def calc(shop: Project) -> Project:
    shop.write("calc.py", CALC)
    shop.write("test_calc.py", TESTS)
    return shop


async def check(project: Project, command: str = PYTEST, **options: object) -> CheckResult:
    runner = project.bundle.for_workspace(project.root).pty_runner
    return await run_check(runner, project.session, command, **options)  # type: ignore[arg-type]


async def test_passing_tests(calc: Project) -> None:
    result = await check(calc)
    assert (result.ran, result.ok, result.failing, result.note) == (True, True, [], "")
    verdict = judge(None, result)
    assert (verdict.good, verdict.for_model, verdict.for_user) == (True, "", "All tests pass.")
    assert verdict.outcome is Outcome.PASSED
    assert not calc.asked  # the user confirmed the command before the job


async def test_a_failing_test_is_named_with_its_error(calc: Project) -> None:
    before = await check(calc)
    calc.write("calc.py", BROKEN)
    after = await check(calc)
    assert (after.ran, after.ok, after.failing) == (True, False, ["test_calc.py::test_total"])
    verdict = judge(before, after)
    assert not verdict.good and verdict.new_failures == after.failing
    assert verdict.outcome is Outcome.FAILED
    assert verdict.for_user == "1 test fails: test_total."
    text = verdict.for_model
    assert "test_calc.py::test_total" in text and "E       assert -1 == 5" in text
    assert "test_calc.py:5: AssertionError" in text
    for noise in ("printed 42", "Captured", "1 passed", "[100%]", "===", "\x1b", "test_tax"):
        assert noise not in text, noise


async def test_what_failed_before_the_job_is_not_blamed(calc: Project) -> None:
    calc.write("calc.py", BROKEN)
    before = await check(calc)
    verdict = judge(before, await check(calc))
    assert verdict.good and verdict.for_model == ""
    assert verdict.for_user == "1 test fails, the same as before."
    assert verdict.outcome is Outcome.FAILED_BEFORE
    # One more breaks: only that one is named, with its own error
    calc.write("calc.py", BROKEN.replace("a * b", "a ** b"))
    verdict = judge(before, await check(calc))
    assert verdict.new_failures == ["test_calc.py::test_tax"]
    assert verdict.already_failing == ["test_calc.py::test_total"]
    assert "81 == 12" in verdict.for_model and "-1 == 5" not in verdict.for_model
    calc.write("calc.py", CALC)
    assert judge(before, await check(calc)).for_user == "All tests pass."


async def test_an_error_while_collecting(calc: Project) -> None:
    calc.write("test_new.py", "from calc import sub\n\ndef test_sub():\n    assert sub(3, 1) == 2\n")
    before = await check(calc)
    assert before.failing == ["test_new.py"]
    verdict = judge(None, before)
    assert "cannot import name 'sub'" in verdict.for_model and "Hint:" not in verdict.for_model
    # The file could not be loaded before, so none of its tests can have passed
    calc.write("calc.py", CALC + "\ndef sub(a, b):\n    return 0\n")
    after = await check(calc)
    assert after.failing == ["test_new.py::test_sub"] and judge(before, after).good


async def test_unittest(shop: Project) -> None:
    shop.write("calc.py", CALC)
    shop.write("test_calc.py", CASES)
    before = await check(shop, UNITTEST)
    assert before.ok
    shop.write("calc.py", BROKEN)
    verdict = judge(before, await check(shop, UNITTEST))
    assert verdict.new_failures == ["test_calc.CalcTest.test_total"]
    assert verdict.for_user == "1 test fails: test_calc.CalcTest.test_total."
    assert "AssertionError: -1 != 5" in verdict.for_model
    assert "Ran 1 test" not in verdict.for_model and "====" not in verdict.for_model

    shop.write("calc.py", "")
    unloaded = await check(shop, UNITTEST)
    assert "cannot import name 'add'" in judge(before, unloaded).for_model
    shop.write("calc.py", BROKEN)
    assert judge(unloaded, await check(shop, UNITTEST)).good


@pytest.mark.parametrize("command", [PYTEST, UNITTEST])
async def test_no_tests_is_not_a_failure(shop: Project, command: str) -> None:
    shop.write("calc.py", CALC)
    result = await check(shop, command)
    assert (result.ran, result.ok, result.note) == (True, True, "No tests were found.")
    verdict = judge(None, result)
    assert (verdict.good, verdict.outcome) == (True, Outcome.NOT_CHECKED) and verdict.for_user == "No tests were found."
    # There were some, and now they are gone
    verdict = judge(CheckResult(command=command, ran=True, ok=True), result)
    assert not verdict.good and "Bring them back" in verdict.for_model
    assert judge(result, result).good


async def test_a_test_that_hangs_is_stopped(shop: Project) -> None:
    shop.write("test_wait.py", "import time\n\ndef test_wait():\n    time.sleep(60)\n")
    result = await check(shop, timeout_s=2)
    assert (result.ran, result.ok) == (False, False) and "within 2 seconds" in result.note
    verdict = judge(None, result)
    assert verdict.good and verdict.for_model == "" and verdict.for_user == result.note
    assert verdict.outcome is Outcome.NOT_CHECKED
    # They ran before the change, so the change is what makes them hang
    ran = CheckResult(command=PYTEST, ran=True, ok=True, seconds=0.4)
    verdict = judge(ran, result)
    assert (verdict.good, verdict.outcome) == (False, Outcome.NOT_CHECKED)
    assert verdict.for_user == result.note and "They ran before" in verdict.for_model
    # Unless they were close to the limit anyway, or did not end before either
    long = result.model_copy(update={"seconds": 180.0})
    assert not judge(ran.model_copy(update={"seconds": 80.0}), long).good
    assert judge(ran.model_copy(update={"seconds": 100.0}), long).good
    assert judge(result, result).good


def test_a_new_endless_loop_does_not_cost_ten_minutes() -> None:
    ran = CheckResult(command=PYTEST, ran=True, ok=True, seconds=2.0)
    assert patience(ran, 600) == 120 and patience(ran.model_copy(update={"seconds": 50.0}), 600) == 250
    assert patience(ran.model_copy(update={"seconds": 200.0}), 600) == 600 and patience(ran, 60) == 60
    assert patience(None, 600) == patience(ran.model_copy(update={"ran": False}), 600) == 600


async def test_an_answer_that_makes_the_tests_hang_has_to_be_repaired(calc: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(answer_tests, "find_test_command", lambda *_, **__: PYTEST)
    calc.session = calc.session.model_copy(update={"terminal_mode": TerminalMode.BYPASS})
    runner = calc.bundle.for_workspace(calc.root).pty_runner
    tests = answer_tests.AnswerTests(runner, calc.session, asyncio.Event(), timeout_s=60)
    await tests.before()
    assert tests.ready
    tests.timeout_s = 3
    calc.write("calc.py", "while True:\n    pass\n")
    verdict = await tests.after()
    assert (verdict.good, verdict.outcome) == (False, Outcome.NOT_CHECKED)
    assert verdict.for_user == "The tests did not end within 3 seconds and were stopped."
    assert "They ran before" in verdict.for_model and "Do not weaken the tests." in verdict.for_model


async def test_the_user_stops_the_tests(shop: Project) -> None:
    shop.write("test_wait.py", "import time\n\ndef test_wait():\n    time.sleep(60)\n")
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(1, stop.set)
    start = time.monotonic()
    both = f"{PYTEST} && {PYTEST}"
    result = await check(shop, both, cancel_event=stop)
    assert not result.ran and result.note == "You stopped the tests." and result.command == both
    assert time.monotonic() - start < 20


@pytest.mark.parametrize(
    ("command", "note"),
    [
        ("no-such-program-here test", "a program is missing"),
        (f"{sys.executable} -S -m pytest -q", "pytest is not installed"),
        ("", "No test command"),
        ("sudo pytest", "were not started"),
    ],
)
async def test_what_cannot_run_is_not_blamed_on_the_model(calc: Project, command: str, note: str) -> None:
    result = await check(calc, command)
    assert not result.ran and note in result.note, result.note
    assert judge(None, result).good and judge(None, result).outcome is Outcome.NOT_CHECKED
    # A program that was there before is missing because of the change
    assert not judge(CheckResult(command=command, ran=True, ok=True), result).good


async def test_very_long_output(shop: Project) -> None:
    names = "".join(
        f"def test_number_{i:03d}():\n    assert list(range(300)) == [{i}], 'x' * 3000\n\n" for i in range(60)
    )
    shop.write("test_many.py", names)
    seen: list[str] = []

    async def show(text: str) -> None:
        seen.append(text)

    result = await check(shop, f"{PYTEST} -vv", on_output=show)
    assert len(result.failing) == 60 and seen  # read from the file with all of it
    verdict = judge(None, result)
    assert len(verdict.for_model) <= 1_600
    assert verdict.for_model.count("\n- test_many") == 8 and "and 52 more" in verdict.for_model
    assert "def test_number_000" not in verdict.for_model or "E " in verdict.for_model
    assert "test_many.py:2: AssertionError" in verdict.for_model
    assert verdict.for_user == "60 tests fail: test_number_000, test_number_001, test_number_002 and 57 more."


async def test_every_part_of_a_joined_command_runs(calc: Project) -> None:
    calc.write("calc.py", BROKEN)
    calc.write("web/test_web.py", "def test_page():\n    assert 1 == 2\n")
    calc.write("test_calc.py", TESTS)
    command = f"{PYTEST} --ignore=web && (cd web && {PYTEST})"
    result = await check(calc, command)
    assert result.command == command
    assert result.failing == ["test_calc.py::test_total", "test_web.py::test_page"]
    # In brackets or not, a part that fails without a name of a test is remembered as such
    mixed = await check(calc, f"(cd web && {PYTEST}) && make test")
    assert mixed.failing == ["test_web.py::test_page"] and mixed.unnamed == ["make test"]


async def test_an_output_the_app_does_not_know(shop: Project) -> None:
    shop.write("Makefile", "test:\n\t@echo checking; echo 'the sum is wrong'; exit 1\n")
    if not shutil.which("make"):
        pytest.skip("no make here")
    before = CheckResult(command="make test", ran=True, ok=True)
    after = await check(shop, "make test")
    assert after.unnamed == ["make test"]
    verdict = judge(before, after)
    assert not verdict.good and "the sum is wrong" in verdict.for_model
    assert verdict.for_user == "The tests fail."
    # It failed before too, and nothing tells the two runs apart
    unknown = judge(after, after)
    assert unknown.good and "could not be checked" in unknown.for_user


async def test_basic_mode_runs_tests(calc: Project) -> None:
    calc.session = calc.session.model_copy(update={"terminal_mode": TerminalMode.BASIC})
    result = await check(calc, "python3 -m unittest")
    assert result.ran, result.note


VITEST = """ ❯ src/sum.test.ts (2 tests | 1 failed) 4ms
   × adds 3ms

⎯⎯⎯⎯⎯⎯⎯ Failed Tests 1 ⎯⎯⎯⎯⎯⎯⎯

 FAIL  src/sum.test.ts > sum > adds
AssertionError: expected -1 to be 5 // Object.is equality

- Expected
+ Received

- 5
+ -1

 ❯ src/sum.test.ts:5:23

⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯[1/1]⎯

 Test Files  1 failed (1)
      Tests  1 failed | 1 passed (2)
   Duration  215ms
"""
JEST = """FAIL src/sum.test.js
  ● Console

    console.log
      hello

  ● sum › adds

    expect(received).toBe(expected) // Object.is equality

    Expected: 5
    Received: -1

      at Object.toBe (src/sum.test.js:4:19)

Test Suites: 1 failed, 1 total
Tests:       1 failed, 1 passed, 2 total
"""
CARGO = """running 2 tests
F.
failures:

---- tests::adds stdout ----

thread 'tests::adds' panicked at src/lib.rs:9:9:
assertion `left == right` failed
  left: -1
 right: 5
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace


failures:
    tests::adds

test result: FAILED. 1 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out
"""
CARGO_BUILD = """   Compiling calc v0.1.0 (/tmp/calc)
error[E0425]: cannot find value `c` in this scope
 --> src/lib.rs:2:9
  |
2 |     a + c
  |         ^ help: a local variable with a similar name exists: `a`

error: could not compile `calc` (lib test) due to 1 previous error
"""
GO = """--- FAIL: TestAdd (0.00s)
    calc_test.go:8: Add(2, 3) = -1, want 5
FAIL
FAIL\texample.com/calc\t0.002s
FAIL
"""


@pytest.mark.parametrize(
    ("output", "names", "error"),
    [
        (VITEST, ["src/sum.test.ts > sum > adds"], "expected -1 to be 5"),
        (JEST, ["src/sum.test.js > sum › adds"], "Received: -1"),
        (CARGO, ["tests::adds"], "right: 5"),
        (CARGO_BUILD, [], "cannot find value `c`"),
        (GO, ["TestAdd"], "want 5"),
    ],
    ids=["vitest", "jest", "cargo", "cargo build", "go"],
)
async def test_outputs_of_other_tools(shop: Project, output: str, names: list[str], error: str) -> None:
    shop.write("output.txt", output)
    result = await check(shop, "cat output.txt; false")
    assert result.ran and not result.ok and result.failing == names
    text = judge(None, result).for_model
    assert error in text and len(text) <= 1_600
    for noise in ("Test Files", "Tests:", "test result", "⎯", "hello", "exit status"):
        assert noise not in text, noise


@pytest.mark.parametrize(
    "output", ["No test files found, exiting with code 1", "No tests found, exiting with code 1"]
)
async def test_vitest_and_jest_without_tests(shop: Project, output: str) -> None:
    shop.write("output.txt", output + "\n")
    result = await check(shop, "cat output.txt; false")
    assert result.ok and result.note == "No tests were found."


NODE = Path(__file__).parent / "node_projects"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="no node here")
PASSED = CheckResult(command="node --test", ran=True, ok=True, passed=2)


@pytest.mark.parametrize("reporter", ["tap", "spec"])
async def test_outputs_of_node_test(shop: Project, reporter: str) -> None:
    """TAP is what Node writes into a file, spec what it shows in a terminal."""
    for name in ("passing", "failing", "skipped", "not_started"):
        shop.write(f"{name}.txt", (NODE / "outputs" / f"{name}.{reporter}.txt").read_text("utf-8"))

    passing = await check(shop, "cat passing.txt")
    assert (passing.status, passing.passed, judge(None, passing).for_user) == (TestStatus.PASSED, 2, "All tests pass.")

    failing = await check(shop, "cat failing.txt; false")
    assert failing.status is TestStatus.FAILED and (failing.passed, failing.skipped) == (2, 2)
    assert failing.failing == ["test/broken.test.js", "subs", "group > inner fails"]  # not the group itself
    assert "SyntaxError: Unexpected token ';'" in failing.errors["test/broken.test.js"]
    assert "1 !== 3" in failing.errors["subs"] and "math.test.js:4:29" in failing.errors["subs"]
    verdict = judge(passing, failing)
    assert verdict.outcome is Outcome.FAILED and verdict.for_user == "3 tests fail: test/broken.test.js, subs, inner fails."
    for noise in ("node:internal", "Node.js v", "duration_ms", "ℹ", "# Subtest"):
        assert noise not in verdict.for_model, noise

    skipped = await check(shop, "cat skipped.txt")
    assert (skipped.status, skipped.passed, skipped.skipped) == (TestStatus.SKIPPED, 0, 2)
    verdict = judge(None, skipped)
    assert (verdict.good, verdict.outcome) == (True, Outcome.NOT_CHECKED) and "skipped" in verdict.for_user
    assert not judge(passing, skipped).good  # they ran before the change

    unloaded = await check(shop, "cat not_started.txt; false")
    assert (unloaded.ran, unloaded.status) == (False, TestStatus.COULD_NOT_START)
    assert unloaded.note == "The tests could not start (test/broken.test.js): SyntaxError: Unexpected token ';'."
    assert judge(None, unloaded).outcome is Outcome.NOT_CHECKED
    verdict = judge(passing, unloaded)
    assert not verdict.good and "They ran before" in verdict.for_model and "const x = ;" in verdict.for_model


@needs_node
async def test_node_test_in_the_terminal(shop: Project) -> None:
    shutil.copytree(NODE / "commonjs", shop.root, dirs_exist_ok=True)
    before = await check(shop, "node --test")
    assert (before.ran, before.ok, before.status, before.passed) == (True, True, TestStatus.PASSED, 2)
    shop.write("calc.js", "module.exports = { add: (a, b) => Math.abs(a + b) };\n")
    after = await check(shop, "node --test")
    assert after.status is TestStatus.FAILED and after.failing == ["adds a negative number"]
    verdict = judge(before, after)
    assert verdict.new_failures == ["adds a negative number"] and "-1" in verdict.for_model
    shop.write("calc.js", "module.exports = { add: (a, b) => a + };\n")
    broken = await check(shop, "node --test")
    assert broken.status is TestStatus.COULD_NOT_START and "SyntaxError" in broken.note
    assert not judge(before, broken).good

    assert (await check(shop, "node --test nothing.test.js")).status is TestStatus.COULD_NOT_START
    shutil.rmtree(shop.root / "test")
    none = await check(shop, "node --test")
    assert (none.status, none.note) == (TestStatus.NO_TESTS, "No tests were found.")


@needs_node
@pytest.mark.parametrize(("name", "status"), [("esm", TestStatus.PASSED), ("skipped", TestStatus.SKIPPED)])
async def test_more_node_projects_in_the_terminal(shop: Project, name: str, status: TestStatus) -> None:
    shutil.copytree(NODE / name, shop.root, dirs_exist_ok=True)
    result = await check(shop, "node --test")
    assert result.status is status
    assert (judge(None, result).outcome is Outcome.PASSED) == (status is TestStatus.PASSED)


async def test_a_status_for_every_run(shop: Project) -> None:
    assert CheckResult(command="", ran=False, ok=False).status is TestStatus.NOT_SET
    assert judge(None, CheckResult(command="", ran=True, ok=True)).outcome is Outcome.NOT_CHECKED
    # Runs that were saved before there was a status get one
    old = CheckResult.model_validate_json('{"command": "pytest", "ran": true, "ok": false, "failing": ["a"]}')
    assert old.status is TestStatus.FAILED
    assert CheckResult.model_validate_json(old.model_dump_json()) == old
    assert CheckResult(command="pytest", ran=False, ok=False, too_slow=True).status is TestStatus.TIMED_OUT
    shop.write("test_a.py", "def test_a():\n    pass\n")
    assert (await check(shop)).status is TestStatus.PASSED
    stop = asyncio.Event()
    stop.set()
    assert (await check(shop, cancel_event=stop)).status is TestStatus.STOPPED
    # One part that did not run is no pass of the whole command
    # Written with / as Windows also takes it: a \\ in a command keeps it from being split
    posix = f"{Path(sys.executable).as_posix()} -m pytest -q"
    both = await check(shop, f"{posix} && gradlew test")
    assert both.ran and both.status is TestStatus.COULD_NOT_START
    assert judge(None, both).outcome is not Outcome.PASSED
    assert _test_runs(f"{posix} && node --test") == [posix, "node --test"]
