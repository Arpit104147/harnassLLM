"""A search without a match is an answer, and a file that a command wrote is looked at like any other."""

import shutil
import time

import pytest

from harnass.config import TerminalMode
from harnass.engine import code_craft
from harnass.tools.exit_codes import said_no
from harnass.tools.fs import check_syntax
from harnass.tools.written_files import MAX_FILES, FileWatch, note_for
from tests.fakes.project import Project

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
BROKEN_JS = "const eye,center,up;\nfunction draw() { return eye; }\n"


@pytest.mark.parametrize(
    ("command", "output"),
    [
        ("find . -type f | grep -v '.harness'", ""),
        ("cd src && grep -n '}export' renderer.js", ""),
        ("cat notes.txt; rg missing", "the notes\nare long"),
        ("ls | grep foo", "ls: cannot open directory 'x'"),  # the exit code is the one of grep
        ("LANG=C sudo git grep foo", ""),
        ("command -v cargo", ""),
        ("/usr/bin/which node", ""),
    ],
)
def test_a_search_that_finds_nothing_did_not_fail(command: str, output: str) -> None:
    assert said_no(command, 1, output) == "(nothing found)"


def test_a_question_that_is_answered_with_no() -> None:
    no = "(the answer is no: exit code 1, and nothing was printed)"
    assert said_no("test -f a.txt", 1, "") == said_no("[ -d src ] && ls src", 1, "") == no
    assert said_no("git diff --quiet", 1, "") == no
    assert said_no("grep -q main app.py && python app.py", 1, "") == "(nothing found, so the rest did not run)"
    assert said_no("find . -name '*.js' | xargs grep foo", 123, "") == "(nothing found)"


@pytest.mark.parametrize(
    ("command", "code", "output"),
    [
        ("grep foo missing.txt", 2, "grep: missing.txt: No such file or directory"),
        ("make && grep warning log.txt", 1, "make: *** [all] Error 1"),
        ("pytest", 1, ""),
        ("grep -c x a.txt && pytest", 1, "3\n1 failed"),
        ("node check.js", 1, ""),
        ("grep 'open quote", 1, ""),
        ("", 1, ""),
    ],
)
def test_what_failed_stays_a_failure(command: str, code: int, output: str) -> None:
    assert said_no(command, code, output) == ""


@pytest.fixture
async def shop(shop: Project) -> Project:
    """Here every command may run, also one that writes files."""
    shop.session = await shop.store.update_session_settings(shop.session.id, terminal_mode=TerminalMode.BYPASS)
    return shop


async def test_the_model_hears_that_nothing_was_found(shop: Project) -> None:
    shop.write("a.txt", "one\n")
    found = await shop.call("run", command="grep two a.txt")
    assert (found.ok, found.output, found.error, found.exit_code) == (True, "(nothing found)", None, 1)
    failed = await shop.call("run", command="ls missing")
    assert not failed.ok


@needs_node
async def test_wrong_code_in_a_command_is_named_at_once(shop: Project) -> None:
    written = await shop.call("run", command=f"cat > game.js << 'EOF'\n{BROKEN_JS}EOF")
    assert written.ok and written.files == ["game.js"]
    assert "`game.js` is saved, but it cannot run: JS syntax error at line 1: Missing initializer" in written.output
    assert "Write files with `edit`" in written.output
    assert "files" not in written.model_dump()  # only for the loop
    fine = await shop.call("run", command="printf 'export const a = 1;\\n' > good.js && mkdir -p node_modules && cp game.js node_modules/")
    assert fine.files == ["good.js"] and "cannot run" not in fine.output
    time.sleep(0.05)  # a file that is this new could also come from the next command
    assert (await shop.call("run", command="cat game.js")).files == []


async def test_python_and_data_files_are_looked_at_too(shop: Project) -> None:
    written = await shop.call("run", command="printf 'def f(:\\n' > a.py; printf '{\"a\": 1,}' > b.json; printf '{// hi\\n}' > tsconfig.json")
    assert set(written.files) == {"a.py", "b.json", "tsconfig.json"}
    assert "`a.py` is saved, but it cannot run: Python SyntaxError at line 1" in written.output
    assert "`b.json` is saved" in written.output and "tsconfig" not in written.output


def test_a_checkout_is_not_the_work_of_the_model(tmp_path) -> None:
    watch = FileWatch(tmp_path)
    for number in range(MAX_FILES):
        (tmp_path / f"f{number}.py").write_text("x = 1\n")
    assert len(watch.written()) == MAX_FILES
    (tmp_path / "one_more.py").write_text("x = 1\n")
    assert watch.written() == []
    time.sleep(0.05)
    later = FileWatch(tmp_path)
    (tmp_path / "f1.py").write_text("x = 2\n")
    (tmp_path / "lib.min.js").write_text("x")
    assert [path.name for path in later.written()] == ["f1.py"]


def test_squeezed_code_is_named(tmp_path) -> None:
    line = "".join(f"var a{n}=f({n});" for n in range(20)) + "\n"
    assert "Write one statement per line" in code_craft.long_lines(tmp_path / "a.js", None, line * 3)
    assert code_craft.long_lines(tmp_path / "a.js", line * 3, line * 3 + "x();\n") == ""  # it was like that before
    assert code_craft.long_lines(tmp_path / "a.js", None, f"const text = '{'word; ' * 90}';\n") == ""
    path = tmp_path / "a.js"
    path.write_text(line * 3)
    assert "`a.js`: 3 lines hold many statements each" in note_for([path], tmp_path)


@needs_node
def test_modules_are_checked_as_modules(tmp_path) -> None:
    assert check_syntax(tmp_path / "a.js", "import { b } from './b.js';\nexport const c = b;\n") is None
    assert check_syntax(tmp_path / "a.js", "import { b } from './b.js';\nconst c = ;\n") == (
        "JS syntax error at line 2: Unexpected token ';' (const c = ;)"
    )
