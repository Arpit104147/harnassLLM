"""Mutation testing: small mistakes in the changed code, tried in a copy, to see whether the tests notice them."""

import ast
import asyncio
import ctypes
import hashlib
import os
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harnass.config import HarnessConfig
from harnass.engine import mutation, mutation_runner, mutation_safety, verification
from harnass.engine.checks import CheckResult, TestStatus
from harnass.engine.finish_checks import FinishChecks
from harnass.engine.verification import Level, applied, mutation_wanted
from harnass.tools import walls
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
    chosen = mutation.choose({"f.js": text}, {"f.js": None}, 50).mutants
    assert chosen and not [m for m in chosen if m.kind == "call" and m.line == 2]


def test_a_tag_that_ends_on_its_own_line_is_no_comparison() -> None:
    text = (
        "export function App({ n }) {\n  if (n > 3) {\n    return null;\n  }\n  return (\n    <button\n      className=\"big\"\n    >\n"
        "      a < b and é > c\n    </button>\n  );\n}\nconst row = html`<ul>${n ? html`<li> a > b </li>` : ''}</ul>`;\n"
    )
    found = mutation.script_mutants("App.tsx", text)
    assert {(m.line, m.kind) for m in found} == {(2, "comparison"), (2, "boundary"), (2, "condition")}


def test_choose_keeps_to_the_limit_and_takes_each_kind_in_turn() -> None:
    chosen = mutation.choose({"grade.py": PY}, {"grade.py": None}, 6).mutants
    assert len(chosen) == 6
    assert len(_kinds(chosen)) == 6
    assert mutation.choose({"grade.py": PY}, {"grade.py": None}, 1).mutants[0].rank == 0


USER = "from people import LIMIT, is_adult\n\ndef may_enter(age):\n    return is_adult(age) or age > 90\n\ndef other(a):\n    return a + 1\n"


def test_only_what_was_changed_gets_mistakes() -> None:
    people = "LIMIT = 18\n\ndef is_adult(age):\n    return age >= LIMIT\n\ndef is_old(age):\n    return age > 70\n"
    texts = {"people.py": people, "door.py": USER}
    chosen = mutation.choose(texts, {"people.py": {4}}, 100).mutants
    assert {(m.file, m.line) for m in chosen} == {("people.py", 4)}
    # A function cannot be changed here, so those that use the changed value get the mistakes, and nothing else does
    chosen = mutation.choose(texts, {"people.py": {1}}, 100).mutants
    assert {(m.file, m.line) for m in chosen} == {("people.py", 4)}
    renamed = {"people.py": "class Limits:\n    adult = 18\n", "door.py": "def f(a, limits):\n    return a > limits.adult\n\ndef g(a):\n    return a + 1\n"}
    assert {m.line for m in mutation.choose(renamed, {"people.py": None}, 100).mutants} <= {2}
    assert mutation.choose({"people.py": people}, {"people.py": set()}, 100).mutants == []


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


# --------------------------------------------------------------------------- where a mistake could do real harm


STORE = '''import os
import shutil
from pathlib import Path


def is_old(file, days):
    return file.age > days


def pick(files):
    return [f for f in files if is_old(f, 3)]


def clean(files):
    for file in pick(files):
        file.path.unlink()


def on_click(sure, files):
    if sure:
        clean(files)


def save(path, text):
    if len(text) > 3:
        with open(path, "w") as file:
            file.write(text)


def read(path):
    with open(path) as file:
        return file.read() + "."


def tidy(name):
    return name.replace("a", "b") + "."


class Shop:
    def __init__(self, folder):
        self.ready = check(folder)

    def empty(self, folder):
        if self.ready:
            shutil.rmtree(folder)


def check(folder):
    return folder != "/"


def total(a, b):
    return a + b


def start(what):
    os.system(what + " &")
'''
STORE_JS = """import fs, { readFileSync, rmSync as gone } from "node:fs";
const Database = require("better-sqlite3");
const db = new Database("shop.db");
export const load = (path) => { return readFileSync(path) + "."; };
const isOld = (file, days) => { return file.age > days; };
export function clean(files) { for (const f of files) { if (isOld(f, 3)) gone(f.path); } }
export function onClick(sure, files) { if (sure) clean(files); }
export function find(id) { return db.prepare("select").get(id + 1); }
export async function send(order) { if (order.sum > 3) { await fetch("/pay"); } }
export function copy(a, b) { if (a > b) { fs.copyFileSync(a, b); } }
export function total(a, b) { return a + b; }
"""


def _may_change(name: str, text: str) -> set[str]:
    code = mutation_safety.CodeMap(mutation_safety.units_of(name, text))
    return {unit.name for unit in code.units if unit.code and unit.name and code.may_change(unit)}


def test_code_that_could_do_harm_never_gets_a_mistake() -> None:
    # Not what deletes, writes or starts something, not who calls that, and not what these decide by
    assert _may_change("store.py", STORE) == {"read", "tidy", "total"}
    assert _may_change("store.ts", STORE_JS) == {"load", "total"}
    code = "def clear(folder, remove):\n    if folder.old:\n        remove(folder)\n\ndef pure(a):\n    return a + 1\n"
    other = "import shutil\nfrom a import clear\n\ndef go(folder):\n    clear(folder, shutil.rmtree)\n"
    assert _may_change("a.py", code) == {"clear", "pure"}
    both = mutation_safety.CodeMap([*mutation_safety.units_of("a.py", code), *mutation_safety.units_of("b.py", other)])
    assert {u.name for u in both.units if u.name and both.may_change(u)} == {"pure"}  # over two files, too


def _may_change_in(**files: str) -> set[str]:
    code = mutation_safety.CodeMap(
        [unit for name, text in files.items() for unit in mutation_safety.units_of(name.replace("__", "/").replace("_js", ".js").replace("_py", ".py"), text)]
    )
    return {unit.name for unit in code.units if unit.code and unit.name and code.may_change(unit)}


def test_harm_is_found_under_another_name() -> None:
    wipe = "import os\n\ndef clear(f):\n    os.remove(f)\n"
    assert _may_change_in(store_py=wipe, app_py="from store import clear as wipe\n\ndef go(a):\n    if a:\n        wipe(a)\n") == set()
    assert _may_change_in(app_py="import os\n\ndef go(a):\n    if a:\n        getattr(os, 'remove')(a)\n") == set()
    each = "def each(rows, do):\n    for row in rows:\n        if row.new:\n            do(row)\n\ndef plus(a):\n    return a + 1\n"
    save = "def save(row):\n    open('x', 'w')\n\ndef go(rows):\n    each(rows, save)\n"
    assert _may_change_in(a_py=each, b_py=save) == {"plus"}
    gone = 'import { rmSync } from "fs";\n'
    go = "export function go(a) { if (a) { wipe(a); } }\nexport const plus = (a) => { return a + 1; };\n"
    assert _may_change_in(store_js=gone + "export function clear(f) { rmSync(f); }", app_js='import { clear as wipe } from "./store.js";\n' + go) == {"plus"}
    assert _may_change_in(lib__store_js=gone + "export default (f) => { rmSync(f); };", app_js='import wipe from "./lib/store";\n' + go) == {"plus"}
    old = 'const fs = require("fs");\nfunction clear(f) { fs.rmSync(f); }\nmodule.exports = clear;\n'
    assert _may_change_in(store__index_js=old, app_js='const wipe = require("./store");\n' + go) == {"plus"}


def test_code_that_nobody_can_read_counts_as_harmful() -> None:
    broken = mutation_safety.units_of("old.py", "def wipe():\n    print 'x'\n")
    user = mutation_safety.units_of("a.py", "from old import wipe\n\ndef go(a):\n    if a:\n        wipe()\n")
    code = mutation_safety.CodeMap([*broken, *user])
    assert not any(code.may_change(unit) for unit in user if unit.name == "go")
    assert _may_change("a.py", "def go(a, name):\n    return getattr(a, name)() + 1\n") == set()


def test_what_only_changed_functions_that_could_do_harm_is_said() -> None:
    choice = mutation.choose({"store.py": STORE}, {"store.py": {15}}, 100)
    assert choice.mutants == [] and choice.left_out == 1


# --------------------------------------------------------------------------- runs in a copy


def _people(project: Project, test: str) -> None:
    project.write("people.py", ADULT)
    project.write("test_people.py", test)


async def _run(project: Project, **options: object) -> mutation.Report:
    runner = project.bundle.for_workspace(project.root).pty_runner
    steps = mutation.run(
        project.root, {"people.py": None}, options.pop("command", PYTEST), mutation.terminal_tests(runner, project.session),  # type: ignore[arg-type]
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
    assert report.for_user.startswith("Mutation testing did not run: the tests do not all pass in a copy")


async def test_a_mistake_never_deletes_the_users_files(shop: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform != "linux":  # there, a name in the home folder would be reason enough, and this is about the code
        monkeypatch.setattr(walls, "available", lambda: True)
    kept = shop.write("data/photos.txt", "the user's real file\n")
    away = shop.root.parent / "photos"  # outside of the project, so that its name alone is no reason to stop
    away.mkdir()
    (away / "holiday.txt").write_text("the user's real file too\n", "utf-8")
    shop.write(
        "store.py",
        f"import shutil\nDATA = {str(away)!r}\n\ndef clear(sure=False):\n    if sure:\n        shutil.rmtree(DATA)\n"
        "        return 'gone'\n    return 'kept'\n\ndef total(a):\n    return a + 1\n",
    )
    shop.write("test_store.py", "from store import clear, total\n\ndef test_a():\n    assert clear() == 'kept' and total(1) == 2\n")
    runner = shop.bundle.for_workspace(shop.root).pty_runner
    runs = mutation.terminal_tests(runner, shop.session)
    report = [s async for s in mutation.run(shop.root, {"store.py": None}, PYTEST, runs, max_mutants=20, max_seconds=120)][-1]
    assert isinstance(report, mutation.Report) and report.killed == report.tried == 2
    assert report.left_out == 1 and "1 function left alone" in report.for_user
    assert (away / "holiday.txt").is_file() and kept.is_file()


SHOW = (
    "import json, os, pathlib, tempfile\nprint(json.dumps({'env': dict(os.environ), 'home': str(pathlib.Path.home()),"
    " 'tmp': tempfile.gettempdir()}))\n"
)


async def test_the_tests_get_empty_folders_and_no_keys(shop: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    for name in ("OPENAI_API_KEY", "DATABASE_URL", "SHOP_DATA", "SSH_AUTH_SOCK"):
        monkeypatch.setenv(name, "real-value")
    copy = tmp_path / "beside" / "shop"
    copy.mkdir(parents=True)
    (copy / "show.py").write_text(SHOW, "utf-8")
    runner = mutation_runner.CopyRunner(shop.bundle.for_workspace(shop.root).pty_runner, copy.parent, mutation_runner.GB)
    seen: list[str] = []
    real = runner.exec_cmd

    async def listen(*given: object, **options: object):  # type: ignore[no-untyped-def]
        done = await real(*given, **options)  # type: ignore[arg-type]
        seen.append(done.output if done.scratch_path is None else Path(done.scratch_path).read_text("utf-8"))
        return done

    monkeypatch.setattr(runner, "exec_cmd", listen)
    await runner.check(shop.session, copy, f"{sys.executable} show.py", 60, asyncio.Event())
    said = json.loads("".join(seen[0].split("\n")))
    assert "real-value" not in said["env"].values()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "TMPDIR", "TEMP"):
        assert Path(said["env"][name]).is_relative_to(copy.parent), name
    assert Path(said["home"]).is_relative_to(copy.parent) and Path(said["tmp"]).is_relative_to(copy.parent)


@pytest.mark.skipif(not walls.available(), reason="this system has no walls")
async def test_the_system_lets_the_tests_write_only_beside_the_copy(shop: Project, tmp_path: Path) -> None:
    copy = tmp_path / "beside" / "shop"
    copy.mkdir(parents=True)
    kept = shop.write("kept.txt", "real\n")
    runner = mutation_runner.CopyRunner(shop.bundle.for_workspace(shop.root).pty_runner, copy.parent, mutation_runner.GB)
    (copy / "harm.py").write_text(
        f"import os, pathlib, shutil\nkept, root = pathlib.Path({str(kept)!r}), pathlib.Path({str(shop.root)!r})\n"
        "pathlib.Path('new.txt').write_text(kept.read_text())\n"
        "for harm in (kept.unlink, lambda: kept.write_text('x'), lambda: os.truncate(kept, 0), lambda: shutil.rmtree(root),\n"
        "             lambda: kept.rename('here'), lambda: (root / 'more').write_text('x'), lambda: (root / 'folder').mkdir()):\n"
        "    try:\n        harm()\n    except OSError:\n        continue\n    raise SystemExit('it could do harm')\n",
        "utf-8",
    )
    result = await runner.check(shop.session, copy, f"{sys.executable} harm.py", 60, asyncio.Event())
    assert result.ran and result.ok, result
    assert kept.read_text("utf-8") == "real\n" and {path.name for path in shop.root.iterdir()} <= {"kept.txt", ".harness"}
    assert (copy / "new.txt").read_text("utf-8") == "real\n"


async def test_a_project_that_names_its_real_folder_is_not_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def never(*_: object) -> CheckResult:
        raise AssertionError("no test may run")

    async def said(command: str = "pytest") -> str:
        steps = [s async for s in mutation.run(root, {"people.py": None}, command, never, max_mutants=5, max_seconds=60)]
        assert isinstance(steps[-1], mutation.Report) and not steps[-1].ran
        assert not list(Path(mutation.tempfile.gettempdir()).glob("harnass-mutation-*"))
        return steps[-1].reason

    monkeypatch.setattr(mutation.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    monkeypatch.setattr(mutation.tempfile, "tempdir", str(tmp_path / "temp"))
    (tmp_path / "temp").mkdir()
    root = _project(tmp_path)
    assert (await said(f"cd {root} && pytest")).startswith("the test command names")
    monkeypatch.setenv("PYTHONPATH", str(root / "src"))
    assert (await said()).startswith("PYTHONPATH leads to")
    monkeypatch.delenv("PYTHONPATH")
    site = root / ".venv" / "Lib" / "site-packages"
    site.mkdir(parents=True)
    (root / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", "utf-8")
    (site / "_shop.pth").write_text(f"{root / 'src'}\n", "utf-8")  # what `pip install -e .` and `uv sync` write
    assert (await said()).startswith("the project is installed in .venv by its full path")
    (site / "_shop.pth").unlink()
    (root / "conf").mkdir()
    (root / "conf" / "data.toml").write_text(f"folder = {str(root)!r}\n", "utf-8")
    assert (await said()).startswith("conf/data.toml names a real folder")


def test_a_folder_beside_it_and_what_is_no_text_do_not_name_the_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(walls, "available", lambda: True)
    root = _project(tmp_path)
    (root / "a.txt").write_text(f"{root}-old and {root}2\n", "utf-8")
    (root / ".coverage").write_bytes(b"SQLite\0" + str(root).encode())
    for name in (".env", ".env.local", "server.pem"):
        (root / name).write_text("KEY=1\n", "utf-8")
    mutation.copy_project(root, tmp_path / "beside" / "project")
    copied = {path.name for path in (tmp_path / "beside" / "project").iterdir()}
    assert {"a.txt", ".coverage", "people.py"} <= copied and not copied & {".env", ".env.local", "server.pem"}


def test_without_walls_the_home_folder_counts_as_a_real_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path)
    (root / "conf.py").write_text(f"PHOTOS = {str(tmp_path / 'me' / 'photos')!r}\n", "utf-8")
    monkeypatch.setattr(mutation.Path, "home", lambda: tmp_path / "me")
    monkeypatch.setattr(walls, "available", lambda: True)
    mutation.copy_project(root, tmp_path / "one" / "project")
    monkeypatch.setattr(walls, "available", lambda: False)
    with pytest.raises(mutation.CannotRun, match="conf.py names a real folder"):
        mutation.copy_project(root, tmp_path / "two" / "project")


async def test_tests_that_never_load_the_copy_say_nothing_about_it(tmp_path: Path) -> None:
    root = _project(tmp_path)

    async def original(folder: Path, command: str, timeout_s: int, cancel: asyncio.Event) -> CheckResult:
        return CheckResult(command=command, ran=True, ok=True, seconds=0.1)

    report = [s async for s in mutation.run(root, {"people.py": None}, "pytest", original, max_mutants=5, max_seconds=60)][-1]
    assert isinstance(report, mutation.Report) and not report.ran and report.survived == []
    assert "the tests do not load the copy" in report.for_user and "unnoticed" not in report.for_user


async def test_a_file_that_no_test_loads_is_named_and_not_tried(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "alone.py").write_text("def f(a):\n    return a + 1\n", "utf-8")
    fake = _Fake(root)
    changed: dict[str, set[int] | None] = {"people.py": None, "alone.py": None}
    report = [s async for s in mutation.run(root, changed, "pytest", fake, max_mutants=20, max_seconds=60)][-1]
    assert isinstance(report, mutation.Report) and report.ran
    assert report.not_loaded == ["alone.py"] and "no test loads alone.py" in report.for_user
    assert {m.file for m in report.survived} == {"people.py"}


async def test_a_mistake_that_only_other_tests_notice_is_noticed(shop: Project) -> None:
    shop.write("people.py", ADULT)
    shop.write("door.py", "import people\n\ndef may_enter(age):\n    return people.is_adult(age)\n")
    shop.write("test_people.py", "import people\n\ndef test_there():\n    assert people.is_adult\n")
    shop.write("test_door.py", "from door import may_enter\n\ndef test_a():\n    assert [may_enter(n) for n in (17, 18, 19)] == [False, True, True]\n")
    report = await _run(shop, command=f"{sys.executable} -m pytest -q")  # which the app narrows to test_people.py
    assert report.good and report.killed == report.tried == 4


async def test_a_workspace_package_comes_from_the_copy(tmp_path: Path) -> None:
    root = tmp_path / "project"
    (root / "packages" / "core").mkdir(parents=True)
    (root / "packages" / "core" / "age.js").write_text("module.exports = 1;\n", "utf-8")
    (root / "node_modules" / "@app").mkdir(parents=True)
    (root / "node_modules" / "lib").mkdir()
    (root / "node_modules" / ".vite").mkdir()
    mutation._link(root / "packages" / "core", root / "node_modules" / "@app" / "core")
    copy = tmp_path / "beside" / "project"
    mutation.copy_project(root, copy)
    assert (copy / "node_modules" / "@app" / "core").resolve() == (copy / "packages" / "core").resolve()
    assert (copy / "node_modules" / "lib").resolve() == (root / "node_modules" / "lib").resolve()
    (copy / "node_modules" / ".vite").mkdir()  # what a test tool writes there stays in the copy
    (copy / "node_modules" / ".vite" / "results.json").write_text("{}", "utf-8")
    assert not list((root / "node_modules" / ".vite").iterdir())
    mutation.remove(copy.parent)
    assert (root / "packages" / "core" / "age.js").is_file() and not copy.parent.exists()


def test_without_the_right_to_make_links_there_is_another_way_or_the_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path)
    real = os.symlink

    def refused(*_: object, **__: object) -> None:
        raise OSError(1314, "A required privilege is not held by the client")

    monkeypatch.setattr(mutation.os, "symlink", refused)
    monkeypatch.setattr(mutation, "_junction", lambda source, target: real(source, target, target_is_directory=True))
    if sys.platform != "win32":
        mutation.copy_project(root, tmp_path / "one" / "project")
        assert (tmp_path / "one" / "project" / "node_modules" / "lib" / "index.js").is_file()
    monkeypatch.setattr(mutation, "_junction", refused)
    with pytest.raises(mutation.CannotRun, match="could not be linked into the copy .*privilege"):
        mutation.copy_project(root, tmp_path / "two" / "project")


# --------------------------------------------------------------------------- memory


@pytest.mark.skipif(sys.platform == "win32", reason="Windows limits the memory itself, with a job")
async def test_a_mistake_that_fills_the_memory_is_stopped(shop: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mutation_runner, "memory_limit", lambda: 250 * 1024**2)
    shop.write(
        "rows.py",
        "import time\n\ndef fill(n):\n    rows = []\n    while n > 0:\n        rows.append(b'x' * 10_000_000)\n"
        "        time.sleep(0.01)\n        n -= 1\n    return rows\n",
    )
    shop.write("test_rows.py", "from rows import fill\n\ndef test_fill():\n    assert len(fill(2)) == 2\n")
    runner = shop.bundle.for_workspace(shop.root).pty_runner
    runs = mutation.terminal_tests(runner, shop.session)
    began = time.monotonic()
    report = [s async for s in mutation.run(shop.root, {"rows.py": None}, PYTEST, runs, max_mutants=20, max_seconds=120)][-1]
    assert isinstance(report, mutation.Report) and report.too_big == 1, report
    assert "1 made them use too much memory" in report.for_user and time.monotonic() - began < 60


def test_the_memory_of_a_program_and_all_it_started_counts() -> None:
    import subprocess

    code = "import subprocess, sys; subprocess.run([sys.executable, '-c', \"x = b'x' * 60_000_000; print('ready', flush=True); input()\"])"
    with subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as program:
        assert program.stdout is not None and program.stdout.readline().strip() == b"ready"
        used = mutation_runner.tree_memory(program.pid)
        program.communicate(b"\n")
    assert 60_000_000 < used < 600_000_000


def test_what_windows_is_asked_with_has_the_right_size() -> None:
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(mutation_runner._JobLimits) == 144
        assert ctypes.sizeof(mutation_runner._WindowsProcess) == 568


def test_too_little_free_memory_means_not_run(monkeypatch: pytest.MonkeyPatch) -> None:
    from harnass.runtime.system import Memory

    gb = mutation_runner.GB
    for free, limit in ((16 * gb, 2 * gb), (6 * gb, 6 * gb // 4), (gb + 1, gb // 2), (0, gb)):
        monkeypatch.setattr(mutation_runner, "read_memory", lambda free=free: Memory(16 * gb, free))
        assert mutation_runner.memory_limit() == limit
    monkeypatch.setattr(mutation_runner, "read_memory", lambda: Memory(16 * gb, gb // 2))
    with pytest.raises(mutation.CannotRun, match="too little memory"):
        mutation_runner.memory_limit()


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
    # Without a mistake, with one that cannot pass, and one for each mutant. What passes with some tests runs with all
    assert len(fake.commands) == 4
    assert report.tried == 2 and report.not_reached == 0
    assert [s for s in steps if isinstance(s, mutation.Progress)][-1] == mutation.Progress(2, 2)
    assert all(not copy.parent.exists() for copy in fake.copies)
    assert _hashes(root) == before


async def test_the_time_limit_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path)
    clock = [1_000.0]
    monkeypatch.setattr(mutation.time, "monotonic", lambda: clock[0])
    fake = _Fake(root)

    async def slow(folder: Path, command: str, timeout_s: int, cancel: asyncio.Event) -> CheckResult:
        clock[0] += 5
        assert timeout_s <= 25
        return await fake(folder, command, timeout_s, cancel)

    steps = [s async for s in mutation.run(root, {"people.py": None}, "pytest", slow, max_mutants=10, max_seconds=25)]
    report = steps[-1]
    assert isinstance(report, mutation.Report) and report.ran
    assert steps[0] == mutation.Progress(0, 4)
    assert (report.tried, report.not_reached) == (2, 2)
    assert "the time limit was reached" in report.for_user


async def test_a_run_cut_off_by_the_limit_is_not_called_a_hang(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _project(tmp_path)
    clock = [1_000.0]
    monkeypatch.setattr(mutation.time, "monotonic", lambda: clock[0])
    fake = _Fake(root)

    async def slow(folder: Path, command: str, timeout_s: int, cancel: asyncio.Event) -> CheckResult:
        clock[0] += min(12, timeout_s)
        if timeout_s < 12:
            return CheckResult(command=command, ran=False, ok=False, too_slow=True)
        return (await fake(folder, command, timeout_s, cancel)).model_copy(update={"seconds": 12.0})

    report = [s async for s in mutation.run(root, {"people.py": None}, "pytest", slow, max_mutants=10, max_seconds=46)][-1]
    assert isinstance(report, mutation.Report)
    assert (report.tried, report.timed_out, report.not_reached) == (1, 0, 3)


async def test_a_stop_in_the_middle_leaves_the_files_as_they_were(tmp_path: Path) -> None:
    root = _project(tmp_path)
    before = _hashes(root)
    cancel = asyncio.Event()
    fake = _Fake(root, stop_after=3, cancel=cancel)
    steps = [
        s async for s in mutation.run(root, {"people.py": None}, "pytest", fake, max_mutants=10, max_seconds=60, cancel=cancel)
    ]
    report = steps[-1]
    assert isinstance(report, mutation.Report)
    assert report.stopped and report.not_reached > 0 and report.tried == 2
    assert all(not copy.parent.exists() for copy in fake.copies)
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
    assert not copy.parent.exists()
    assert _hashes(root) == before


async def test_a_cancel_while_it_copies_leaves_nothing_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    root, temp = _project(tmp_path), tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(mutation.tempfile, "tempdir", str(temp))
    copying, go_on, real = threading.Event(), threading.Event(), shutil.copyfile

    def slow(source: Path, target: Path) -> object:
        copying.set()
        go_on.wait(10)
        return real(source, target)

    monkeypatch.setattr(mutation.shutil, "copyfile", slow)
    task = asyncio.create_task(anext(mutation.run(root, {"people.py": None}, "pytest", _Fake(root), max_mutants=1, max_seconds=60)))
    assert await asyncio.to_thread(copying.wait, 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    go_on.set()
    for _ in range(100):
        if not list(temp.iterdir()):
            break
        await asyncio.sleep(0.05)
    assert list(temp.iterdir()) == []


def test_what_a_crash_has_left_is_removed_after_a_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mutation.tempfile, "tempdir", str(tmp_path))
    old, new, other = (tmp_path / name for name in ("harnass-mutation-a", "harnass-mutation-b", "something"))
    for folder in (old, new, other):
        (folder / "in").mkdir(parents=True)
    for folder in (old, other):
        os.utime(folder, (time.time() - 90_000,) * 2)
    mutation.clear_old()
    assert not old.exists() and new.is_dir() and other.is_dir()


def test_the_copy_links_what_is_installed_and_never_follows_links_out(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / ".git").mkdir()
    (root / ".git" / "HEAD").write_text("ref\n", "utf-8")
    (root / "part").mkdir()
    (root / "part" / ".git").write_text("gitdir: ../.git/worktrees/part\n", "utf-8")
    copy = tmp_path / "beside" / "project"
    mutation.copy_project(root, copy)
    assert (copy / "people.py").read_text("utf-8") == ADULT
    assert not (copy / ".git").exists() and not (copy / "part" / ".git").exists()
    assert (copy / "node_modules" / "lib").resolve() == (root / "node_modules" / "lib").resolve()
    with pytest.raises(PermissionError):
        mutation._write(copy, "node_modules/lib/index.js", "changed")
    mutation.remove(copy.parent)
    assert not copy.parent.exists()
    assert (root / "node_modules" / "lib" / "index.js").read_text("utf-8") == "module.exports = 1;\n"


def test_code_in_a_folder_called_env_or_target_is_copied(tmp_path: Path) -> None:
    root = _project(tmp_path)
    for name in ("env/world.py", "target/world.py", "coverage/index.html", ".venv/pyvenv.cfg"):
        (root / name).parent.mkdir()
        (root / name).write_text("X = 1\n", "utf-8")
    copy = tmp_path / "beside" / "project"
    mutation.copy_project(root, copy, mutation._folders_of(["target/world.py"]))
    mutation._write(copy, "env/world.py", "X = 2\n")
    mutation._write(copy, "target/world.py", "X = 2\n")
    assert (root / "env" / "world.py").read_text("utf-8") == "X = 1\n"
    assert not (copy / "coverage").exists() and (copy / ".venv").resolve() == (root / ".venv").resolve()
    mutation.remove(copy.parent)
    assert (root / ".venv" / "pyvenv.cfg").is_file()


async def test_a_file_with_the_mark_of_notepad_gets_mistakes_and_keeps_the_mark(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "people.py").write_bytes(b"\xef\xbb\xbf" + ADULT.encode())
    seen: list[bytes] = []

    async def look(folder: Path, command: str, timeout_s: int, cancel: asyncio.Event) -> CheckResult:
        seen.append((folder / "people.py").read_bytes())
        return CheckResult(command=command, ran=True, ok=seen[-1] == seen[0], seconds=0.1)

    report = [s async for s in mutation.run(root, {"people.py": None}, "pytest", look, max_mutants=3, max_seconds=60)][-1]
    assert isinstance(report, mutation.Report) and report.killed == 3
    assert all(data.startswith(b"\xef\xbb\xbf") and data.count(b"\xef\xbb\xbf") == 1 for data in seen)


async def test_long_output_leaves_no_logs_in_the_project(shop: Project) -> None:
    _people(shop, STRONG + "\ndef test_talks():\n    print('line\\n' * 900)\n    assert is_adult(18)\n")
    report = await _run(shop, max_mutants=2)
    assert report.killed == 2
    assert not list(shop.root.rglob("cmd_*.log"))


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
    deep = _config(tmp_path, mutation_testing="deep", verification_level="deep")  # and Balanced picked for one message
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
    turn = SimpleNamespace(
        finishing=Finishing(), checking=checking, config=_config(tmp_path, verification_level="extreme"),
        progress=SimpleNamespace(changed_files=1), tests_good=True, tests_passed=True, stop_wanted=False,
    )  # fmt: skip
    assert [e async for e in ending.try_small_mistakes(turn)] == []  # type: ignore[arg-type]
    assert called == []
    turn.config = _config(tmp_path, verification_level="deep", mutation_testing="deep")
    assert len([e async for e in ending.try_small_mistakes(turn)]) == 1  # type: ignore[arg-type]
    assert called == ["pytest"]
    turn.tests_passed = False  # such as when all were skipped
    assert len([e async for e in ending.try_small_mistakes(turn)]) == 1  # type: ignore[arg-type]
    turn.checking.ready = False
    assert len([e async for e in ending.try_small_mistakes(turn)]) == 1  # type: ignore[arg-type]
    assert called[1:] == ["pytestthe project's tests did not all run and pass.", "pytestthe project has no tests that the app can run."]
    for changes in ({"tests_good": False}, {"progress": SimpleNamespace(changed_files=0), "tests_good": True}):
        vars(turn).update(changes)
        assert [e async for e in ending.try_small_mistakes(turn)] == []  # type: ignore[arg-type]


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


async def test_a_mistake_in_the_check_itself_never_ends_the_answer(shop: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HARNASS_NO_FINISH_CHECKS", raising=False)
    checks = FinishChecks(_config(shop.root, mutation_testing="deep"), shop.layout, shop.session)
    checks.begin("Write is_adult")
    _people(shop, WEAK)
    checks.after_change(["people.py"])

    async def broken(*_: object) -> CheckResult:
        raise RuntimeError("no more disk")

    end = [e async for e in checks.mutate("pytest", broken)][-1]
    assert end.data["for_user"] == "Mutation testing did not run: something went wrong in it (RuntimeError)."
    assert end.data["good"] and end.data["outcome"] == "not_checked"


async def test_a_note_on_a_requirement_goes_when_the_tests_are_new(shop: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HARNASS_NO_FINISH_CHECKS", raising=False)
    checks = FinishChecks(_config(shop.root, mutation_testing="deep"), shop.layout, shop.session)
    checks.begin("Build a people module.\n\n- is_adult must be true from 18 years on\n- every function must have a clear name\n- there must be tests\n")
    _people(shop, WEAK)
    checks.after_change(["people.py"])
    rule = checks.book.rules[0]
    rule.files, rule.concerns = ["people.py"], ["too short"]
    assert [e async for e in checks.mutate("pytest", _Fake(shop.root))]
    assert len(rule.concerns) > 1 and rule.concerns[1].startswith("Not caught by a test: people.py line 2")
    checks.begin("Add the missing tests, please go on")
    checks.changed = set()
    checks.after_change(["test_people.py"])
    assert [e async for e in checks.mutate("pytest", _Fake(shop.root))] == []
    assert checks.book.rules[0].concerns == ["too short"]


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
