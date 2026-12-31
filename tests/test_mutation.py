"""Mutation testing: small mistakes in the changed code, tried in a copy, to see whether the tests notice them."""

import ast
import asyncio
import hashlib
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harnass.config import HarnessConfig
from harnass.engine import mutation, verification
from harnass.engine.checks import CheckResult, TestStatus
from harnass.engine.finish_checks import FinishChecks
from harnass.engine.verification import Level, applied, mutation_wanted
from tests.fakes.project import Project

PYTEST = f"{sys.executable} -m pytest -q -p no:cacheprovider"
ADULT = "def is_adult(age):\n    return age >= 18\n"
WEAK = "from people import is_adult\n\ndef test_adult():\n    assert is_adult(30)\n"
STRONG = (
    "from people import is_adult\n\ndef test_adult():\n    assert is_adult(30) is True\n    assert is_adult(18) is True\n"
    "    assert is_adult(17) is False\n"
)


def _kinds(found: list[mutation.Mutant]) -> set[str]:
    return {m.kind for m in found}


def _hashes(root: Path) -> dict[str, str]:
    """Every file of the project but the app's own folder, by its content."""
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".harness" not in path.relative_to(root).parts
    }


# --------------------------------------------------------------------------- Python


PY = '''"""A module < with a docstring."""

LIMIT = 1 < 2


def grade(score, items):
    """Doc with a < b and a + b."""
    if score >= 90:  # a comment with < and +
        return "A"
    total = 0
    for item in items:
        total += item * 2
    log("done")
    while total > 100:
        total = total - 1
    return total < 10 and score is not None


def ready():
    return True
'''


def test_each_python_mutator_changes_one_place_and_keeps_the_file_valid() -> None:
    found = mutation.python_mutants("grade.py", PY)
    assert _kinds(found) == {"condition", "comparison", "boundary", "return", "call", "arithmetic"}
    for mutant in found:
        changed = mutant.applied(PY)
        ast.parse(changed)  # still Python
        assert changed != PY and changed[: mutant.start] == PY[: mutant.start]
        assert mutant.line >= 6  # only inside functions, never the module's own code
    shown = {str(m).split(": ", 1)[1] for m in found}
    assert {
        "score >= 90 became not (score >= 90) (condition)",
        ">= became < (comparison)",
        ">= became > (boundary)",
        "90 became 91 (boundary)",
        '"A" became None (return)',
        "+= became -= (arithmetic)",
        "* became / (arithmetic)",
        'log("done") became pass (call)',
        "- became + (arithmetic)",
        "is not became is (comparison)",
        "True became False (return)",
    } <= shown
    # Docstrings and comments are text, not code
    assert not any("Doc" in m.old or "comment" in m.old for m in found)


def test_python_with_a_mistake_or_odd_operators_gives_nothing_unclear() -> None:
    assert mutation.python_mutants("bad.py", "def f(:\n    pass\n") == []
    text = "def f(a, b):\n    return (a  # why\n        < b)\n"
    assert not [m for m in mutation.python_mutants("f.py", text) if m.kind in ("comparison", "boundary")]
    text = "def f(a, b):\n    return a ** b // 2\n"
    news = {(m.old, m.new) for m in mutation.python_mutants("f.py", text) if m.kind == "arithmetic"}
    assert news == {("**", "*"), ("//", "/")}


def test_changed_functions_come_first() -> None:
    lines = mutation.changed_lines(PY.replace("return True", "return False"), PY)
    assert lines == {20}
    found = mutation.python_mutants("grade.py", PY, lines)
    assert found[0].kind == "return" and found[0].line == 20 and found[0].rank == 0
    assert {m.rank for m in found if m.line < 19} == {1}
    assert mutation.changed_lines(None, PY) is None  # a new file: all of it


# --------------------------------------------------------------------------- JavaScript and TypeScript


JS = """// if (a < b) foo();
/* while (x > 1) bar(); */
const pattern = /a < b + c/g;
function check(a, b, items) {
  const said = "x < y" + `t ${a} < u`;
  if (a < b) {
    console.log('hi');
    return a * b;
  }
  while (a >= 10) a = a - 1;
  items.forEach((i) => i + 1);
  let n = 0;
  n += 1;
  n++;
  return true;
}
const zero = () => 0;
const list: Array<string> = [];
"""


def test_each_script_mutator_works_on_code_only() -> None:
    found = mutation.script_mutants("check.ts", JS)
    assert _kinds(found) == {"condition", "comparison", "boundary", "return", "call", "arithmetic"}
    shown = {str(m).split(": ", 1)[1] for m in found}
    assert {
        "a < b became !(a < b) (condition)",
        "< became >= (comparison)",
        "< became <= (boundary)",
        "console.log('hi'); became ; (call)",
        "a * b became null (return)",
        "* became / (arithmetic)",
        "10 became 11 (boundary)",
        "- became + (arithmetic)",
        "true became false (return)",
    } <= shown
    lines = {m.line for m in found}
    assert not lines & {1, 2, 3, 17, 18}  # comments, a regular expression, `=>` and a generic type
    assert not [m for m in found if m.line == 5 and m.kind != "arithmetic"]  # strings and template strings
    assert not [m for m in found if m.line in (13, 14)]  # `+=` and `++`
    for mutant in found:
        assert mutation.code_only(mutant.applied(JS)) != mutation.code_only(JS)


def test_code_only_keeps_places_and_lines() -> None:
    code = mutation.code_only(JS)
    assert len(code) == len(JS) and code.count("\n") == JS.count("\n")
    assert "x < y" not in code and "a < b + c" not in code and "if (a < b) foo" not in code
    assert "if (a < b) {" in code


def test_a_script_mutant_that_breaks_the_syntax_is_left_out() -> None:
    text = "function f(a) {\n  start()\n  .then(a);\n  return a;\n}\n"
    calls = [m for m in mutation.script_mutants("f.js", text) if m.kind == "call"]
    assert calls  # `start()` looks like a statement of its own
    chosen = mutation.choose({"f.js": text}, {"f.js": None}, 50)
    assert not [m for m in chosen if m.kind == "call" and m.line == 2]


def test_choose_keeps_to_the_limit_and_takes_each_kind_in_turn() -> None:
    chosen = mutation.choose({"grade.py": PY}, {"grade.py": None}, 6)
    assert len(chosen) == 6
    assert len(_kinds(chosen)) == 6
    assert mutation.choose({"grade.py": PY}, {"grade.py": None}, 1)[0].rank == 0
    linked = mutation.choose({"a.py": ADULT, "grade.py": PY}, {"a.py": None}, 100, linked=["grade.py"])
    assert {m.rank for m in linked if m.file == "grade.py"} == {2}
    assert linked[0].file == "a.py"


def test_only_plain_pytest_is_narrowed_to_the_related_tests(tmp_path: Path) -> None:
    (tmp_path / "test_people.py").write_text(WEAK, "utf-8")
    (tmp_path / "test_other.py").write_text("def test_x():\n    assert 1\n", "utf-8")
    (tmp_path / "people.test.js").write_text("const { isAdult } = require('./people');\n", "utf-8")
    tests = ["test_people.py", "test_other.py", "people.test.js"]
    assert mutation.related_tests(tmp_path, ["people.py"], tests) == ["test_people.py", "people.test.js"]
    assert mutation.narrowed("python -m pytest -q", ["test_people.py"]) == "python -m pytest -q test_people.py"
    assert mutation.narrowed("cd api && python -m pytest -q", ["api/tests/test_a.py"]) == (
        "cd api && python -m pytest -q tests/test_a.py"
    )
    assert mutation.narrowed("cd api && python -m pytest -q", ["web/test_a.py"]) == "cd api && python -m pytest -q"
    assert mutation.narrowed("npm test", ["a.test.js"]) == "npm test"
    assert mutation.narrowed("python -m pytest -q", []) == "python -m pytest -q"


# --------------------------------------------------------------------------- runs in a copy


def _people(project: Project, test: str) -> None:
    project.write("people.py", ADULT)
    project.write("test_people.py", test)


async def _run(project: Project, **options: object) -> mutation.Report:
    runner = project.bundle.for_workspace(project.root).pty_runner
    steps = mutation.run(
        project.root, {"people.py": None}, PYTEST, mutation.terminal_tests(runner, project.session),
        max_mutants=options.pop("max_mutants", 10), max_seconds=options.pop("max_seconds", 120), **options,  # type: ignore[arg-type]
    )  # fmt: skip
    found = [step async for step in steps]
    assert isinstance(found[-1], mutation.Report)
    return found[-1]


async def test_a_weak_test_lets_a_mutant_survive_and_a_strong_one_kills_it(shop: Project) -> None:
    _people(shop, WEAK)
    before = _hashes(shop.root)
    weak = await _run(shop)
    assert weak.ran and weak.killed >= 1
    assert {(m.old, m.new) for m in weak.survived} >= {(">=", ">"), ("18", "19")}
    assert "went unnoticed" in weak.for_user and weak.evidence[0].startswith("Not caught: people.py line 2")
    assert _hashes(shop.root) == before

    shop.write("test_people.py", STRONG)
    before = _hashes(shop.root)
    strong = await _run(shop)
    assert strong.ran and strong.good and strong.survived == [] and strong.killed == strong.tried >= 4
    assert _hashes(shop.root) == before
    assert not shop.asked


async def test_tests_that_fail_without_a_mutant_mean_not_run(shop: Project) -> None:
    _people(shop, WEAK.replace("is_adult(30)", "is_adult(3)"))
    report = await _run(shop)
    assert not report.ran and report.tried == 0
    assert report.for_user == "Mutation testing did not run: the tests do not all pass without a mistake in the code."


async def test_no_command_or_nothing_to_change_means_not_run(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("X = 1\n", "utf-8")

    async def never(*_: object) -> CheckResult:
        raise AssertionError("no test may run")

    async def report(changed: dict[str, set[int] | None], command: str) -> mutation.Report:
        steps = [s async for s in mutation.run(tmp_path, changed, command, never, max_mutants=5, max_seconds=60)]
        return steps[-1]  # type: ignore[return-value]

    assert (await report({"a.py": None}, "pytest")).reason.startswith("the changed code has nothing")
    (tmp_path / "b.py").write_text(ADULT, "utf-8")
    assert (await report({"b.py": None}, "")).for_user == "Mutation testing did not run: no test command was found."
    assert not (await report({"b.py": None}, "")).ran


class _Fake:
    """Stands in for the test runs: says what a mutant does, and can stop the run after some of them."""

    def __init__(self, root: Path, *, stop_after: int = 0, cancel: asyncio.Event | None = None) -> None:
        self.root = root
        self.copies: set[Path] = set()
        self.commands: list[str] = []
        self.stop_after = stop_after
        self.cancel = cancel

    async def __call__(self, folder: Path, command: str, timeout_s: int, cancel: asyncio.Event) -> CheckResult:
        assert folder != self.root and not folder.is_relative_to(self.root)
        self.copies.add(folder)
        self.commands.append(command)
        if self.stop_after and len(self.commands) > self.stop_after and self.cancel is not None:
            self.cancel.set()
        await asyncio.sleep(0)
        text = (folder / "people.py").read_text("utf-8")
        status = TestStatus.PASSED if text == ADULT or ">" in text and ">=" not in text else TestStatus.FAILED
        return CheckResult(command=command, ran=True, ok=status is TestStatus.PASSED, status=status, seconds=0.1)


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "node_modules" / "lib").mkdir(parents=True)
    (root / "node_modules" / "lib" / "index.js").write_text("module.exports = 1;\n", "utf-8")
    (root / "people.py").write_text(ADULT, "utf-8")
    (root / "test_people.py").write_text(WEAK, "utf-8")
    return root


async def test_the_limit_of_mutants_is_kept_and_the_copy_is_removed(tmp_path: Path) -> None:
    root = _project(tmp_path)
    before = _hashes(root)
    fake = _Fake(root)
    steps = [s async for s in mutation.run(root, {"people.py": None}, "python -m pytest -q", fake, max_mutants=2, max_seconds=60)]
    report = steps[-1]
    assert isinstance(report, mutation.Report)
    assert len(fake.commands) == 3  # the first run without a mistake, then one for each mutant
    assert report.tried == 2 and report.not_reached == 0
    assert [s for s in steps if isinstance(s, mutation.Progress)][-1] == mutation.Progress(2, 2)
    assert fake.commands[1] == "python -m pytest -q test_people.py"  # only the tests of that file
    assert all(not copy.exists() for copy in fake.copies)
    assert _hashes(root) == before


async def test_the_time_limit_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path)
    clock = [1_000.0]
    monkeypatch.setattr(mutation.time, "monotonic", lambda: clock[0])
    fake = _Fake(root)

    async def slow(folder: Path, command: str, timeout_s: int, cancel: asyncio.Event) -> CheckResult:
        clock[0] += 5
        assert timeout_s <= 20
        return await fake(folder, command, timeout_s, cancel)

    steps = [s async for s in mutation.run(root, {"people.py": None}, "pytest", slow, max_mutants=10, max_seconds=20)]
    report = steps[-1]
    assert isinstance(report, mutation.Report) and report.ran
    assert steps[0] == mutation.Progress(0, 4)
    assert (report.tried, report.not_reached) == (2, 2)
    assert "the time limit was reached" in report.for_user


async def test_a_stop_in_the_middle_leaves_the_files_as_they_were(tmp_path: Path) -> None:
    root = _project(tmp_path)
    before = _hashes(root)
    cancel = asyncio.Event()
    fake = _Fake(root, stop_after=2, cancel=cancel)
    steps = [
        s async for s in mutation.run(root, {"people.py": None}, "pytest", fake, max_mutants=10, max_seconds=60, cancel=cancel)
    ]
    report = steps[-1]
    assert isinstance(report, mutation.Report)
    assert report.stopped and report.not_reached > 0 and report.tried == 2
    assert all(not copy.exists() for copy in fake.copies)
    assert _hashes(root) == before
    assert (root / "node_modules" / "lib" / "index.js").read_text("utf-8") == "module.exports = 1;\n"


async def test_a_cancelled_task_in_the_middle_leaves_the_files_as_they_were(tmp_path: Path) -> None:
    root = _project(tmp_path)
    before = _hashes(root)
    fake = _Fake(root)
    started = asyncio.Event()

    async def hangs(folder: Path, command: str, timeout_s: int, cancel: asyncio.Event) -> CheckResult:
        if len(fake.commands) >= 2:
            started.set()
            await asyncio.sleep(60)  # the task is cancelled here, with a mutant in the copy
        return await fake(folder, command, timeout_s, cancel)

    async def consume() -> None:
        async for _ in mutation.run(root, {"people.py": None}, "pytest", hangs, max_mutants=10, max_seconds=60):
            pass

    task = asyncio.create_task(consume())
    await asyncio.wait_for(started.wait(), 10)
    copy = next(iter(fake.copies))
    assert (copy / "people.py").read_text("utf-8") != ADULT  # a mutant is in the copy right now
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not copy.exists()
    assert _hashes(root) == before


def test_the_copy_links_what_is_installed_and_never_follows_links_out(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / ".git").mkdir()
    (root / ".git" / "HEAD").write_text("ref\n", "utf-8")
    copy = mutation.copy_project(root)
    try:
        assert (copy / "people.py").read_text("utf-8") == ADULT
        assert not (copy / ".git").exists()
        linked = copy / "node_modules"
        assert linked.is_symlink() or not linked.exists()
        with pytest.raises(PermissionError):
            mutation._write(copy, "node_modules/lib/index.js", "changed")
    finally:
        mutation.remove(copy)
    assert not copy.exists()
    assert (root / "node_modules" / "lib" / "index.js").read_text("utf-8") == "module.exports = 1;\n"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
async def test_a_script_mutant_is_tried_with_node(shop: Project) -> None:
    shop.write("age.js", "function isAdult(age) {\n  return age >= 18;\n}\nmodule.exports = { isAdult };\n")
    shop.write(
        "age.test.js",
        "const test = require('node:test');\nconst assert = require('node:assert');\nconst { isAdult } = require('./age');\n"
        "test('adult', () => { assert.ok(isAdult(30)); });\n",
    )
    before = _hashes(shop.root)
    runner = shop.bundle.for_workspace(shop.root).pty_runner
    steps = mutation.run(
        shop.root, {"age.js": None}, "node --test", mutation.terminal_tests(runner, shop.session), max_mutants=4, max_seconds=120
    )
    report = [s async for s in steps][-1]
    assert isinstance(report, mutation.Report) and report.ran
    assert report.killed >= 1 and (">=", ">") in {(m.old, m.new) for m in report.survived}
    assert _hashes(shop.root) == before


# --------------------------------------------------------------------------- settings and the hooks


def _config(tmp_path: Path, **settings: object) -> HarnessConfig:
    return HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global", **settings)


def test_off_by_default_and_never_below_its_level(tmp_path: Path) -> None:
    config = _config(tmp_path)
    assert config.mutation_testing == "off"
    assert not any(mutation_wanted(applied(config, level)) for level in Level)
    assert applied(config, Level.BALANCED) is config
    assert applied(config, Level.DEEP).verification_level == "balanced"  # nothing new without mutation testing
    deep = _config(tmp_path, mutation_testing="deep", verification_level="auto")
    assert [mutation_wanted(applied(deep, level)) for level in Level] == [False, False, True, True]
    extreme = _config(tmp_path, mutation_testing="extreme")
    assert [mutation_wanted(applied(extreme, level)) for level in Level] == [False, False, False, True]
    assert "mutation_testing" in HarnessConfig.model_fields


async def test_the_turn_asks_for_nothing_when_it_is_off(tmp_path: Path) -> None:
    from harnass.engine.turn import ending

    called: list[str] = []

    class Finishing:
        async def mutate(self, command: str, runs: object, why_not: str = ""):  # type: ignore[no-untyped-def]
            called.append(command + why_not)
            yield SimpleNamespace(type="status")

    checking = SimpleNamespace(command="pytest", ready=True, terminal=None, session=None)
    turn = SimpleNamespace(finishing=Finishing(), checking=checking, config=_config(tmp_path, verification_level="extreme"))
    assert [e async for e in ending._mutation(turn)] == []  # type: ignore[arg-type]
    assert called == []
    turn.config = _config(tmp_path, verification_level="deep", mutation_testing="deep")
    assert len([e async for e in ending._mutation(turn)]) == 1  # type: ignore[arg-type]
    assert called == ["pytest"]


async def test_finish_checks_report_survivors_once_per_message(shop: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HARNASS_NO_FINISH_CHECKS", raising=False)
    config = _config(shop.root, mutation_testing="deep", mutation_max_mutants=3)
    checks = FinishChecks(config, shop.layout, shop.session)
    checks.begin("Write is_adult")
    checks.before_edit("people.py")  # a new file
    _people(shop, WEAK)
    checks.after_change(["people.py", "test_people.py"])
    assert checks.mutation_targets() == {"people.py": None}
    fake = _Fake(shop.root)
    events = [e async for e in checks.mutate("pytest", fake)]
    end = events[-1]
    assert end.type == "test_check" and end.data["good"] and end.data["outcome"] == "not_checked"
    assert end.data["mutation"]["ran"] and end.data["mutation"]["survived"] >= 1
    assert "Not caught: people.py line 2" in end.data["detail"]
    assert [e async for e in checks.mutate("pytest", fake)] == []  # once per message
    assert [e async for e in checks.mutate("", fake, "no tests.")] == []

    checks.begin("Go on")
    checks.after_change(["people.py"])
    said = [e async for e in checks.mutate("pytest", fake, "the tests did not pass.")]
    assert [e.data for e in said] == [
        {"good": True, "outcome": "not_checked", "for_user": "Mutation testing did not run: the tests did not pass.", "mutation": {"ran": False}}
    ]
    assert [e async for e in checks.mutate("pytest", fake, "the tests did not pass.")] == []  # said once
    assert len([e async for e in checks.mutate("pytest", fake)]) > 1  # but it still runs once they pass


async def test_after_tests_that_pass_the_turn_reports_what_no_test_caught(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.fakes.jobs import JobServer, call, edit, events, only
    from tests.test_long_jobs import _own_python

    monkeypatch.delenv("HARNASS_NO_FINISH_CHECKS", raising=False)
    # Deep would also ask the model for reviews, which would need a longer script
    monkeypatch.setattr(verification, "mutation_wanted", lambda config: config.mutation_testing != "off")
    async with JobServer(tmp_path, test_after_answer=True, mutation_testing="deep", mutation_max_mutants=4) as server:
        server.write("people.py", "def is_adult(age):\n    return age > 0\n")
        server.write("test_people.py", WEAK)
        _own_python(server)
        server.model.script += (call("read", path="people.py"), edit("people.py", ADULT), "Done.")
        stream = events(await server.http.post(f"/sessions/{server.id}/chat", json={"message": "Adults are 18 or older."}))
        checks = only("test_check", stream)
        assert checks[0]["outcome"] == "passed"
        found = [c for c in checks if "mutation" in c]
        assert len(found) == 1 and found[0]["mutation"]["ran"], checks
        assert found[0]["for_user"].startswith("Mutation testing: the tests caught")
        assert "Not caught: people.py line 2" in found[0]["detail"]
        assert (server.root / "people.py").read_text("utf-8") == ADULT
        assert (server.root / "test_people.py").read_text("utf-8") == WEAK
