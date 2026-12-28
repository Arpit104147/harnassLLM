"""The tools read, edit and search as a model uses them today, and the earlier names it may still use."""

import json

import pytest

from harnass.config import TerminalMode
from harnass.permissions.broker import PermissionDecision, PermissionPromptRequest
from tests.fakes.project import Project


# ------------------------------------------------------------------------------------ read


async def test_reading_gives_the_plain_text(shop: Project) -> None:
    shop.write("cart.py", "def total(cart):\n    return sum(cart)\n")
    res = await shop.call("read", path="cart.py")
    assert res.output == "[cart.py, 2 lines]\ndef total(cart):\n    return sum(cart)"
    part = await shop.call("read", path="cart.py", start=2, end=2)
    assert part.output == "[cart.py, lines 2-2 of 2]\n    return sum(cart)"
    wrong = await shop.call("read", path="cart.py", start="the top")
    assert not wrong.ok and "line numbers" in (wrong.error or "")


async def test_a_long_file_shows_an_outline_first(shop: Project) -> None:
    body = "".join(f"    def step_{n}(self):\n        return {n}\n\n" for n in range(80))
    shop.write("flow.py", f"import os\n\n\nclass Flow:\n{body}\n@cache\ndef start():\n    return Flow()\n")
    res = await shop.call("read", path="flow.py")
    rows = res.output.splitlines()
    assert rows[0] == "[flow.py has 248 lines. Read the part you need with start and end:]"
    assert rows[1:] == ["4-243 class Flow", "246-248 def start"]  # too many methods to list them all
    asked = await shop.call("read", path="flow.py", start=246, end=248)
    assert asked.output.endswith("@cache\ndef start():\n    return Flow()")

    # Without clear parts there is nothing to list, so the beginning is shown
    shop.write("server.log", "".join(f"line {n}\n" for n in range(1, 501)))
    log = await shop.call("read", path="server.log")
    assert log.output.startswith("[server.log, lines 1-110 of 500]\nline 1\n")
    assert log.output.endswith("line 110\n[More: start=111]")
    # A little over the limit is cheaper to show than to ask for again
    shop.write("short.log", "".join(f"line {n}\n" for n in range(1, 161)))
    assert "[More" not in (await shop.call("read", path="short.log")).output


@pytest.mark.parametrize(
    ("name", "text", "rows"),
    [
        (
            "a.ts",
            "export interface Item {\n}\nexport const add = (a: number) => a;\nconst limit = 5;\n"
            "export default async function load() {\n}\nexport const App = memo(function App() {\n});\n",
            ["1 interface Item", "3 const add", "5 function load", "7 const App"],
        ),
        (
            "a.go",
            "package a\ntype Cart struct {\n}\nfunc (c *Cart) Total() int {\n}\nfunc main() {\n}\n",
            ["2 type Cart", "4 func Total", "6 func main"],
        ),
        (
            "a.rs",
            "pub struct Cart {\n}\nimpl Cart {\n    pub fn total(&self) -> u32 {\n    }\n}\npub(crate) fn run() {}\n",
            ["1 struct Cart", "3 impl Cart", "  4 fn total", "7 fn run"],
        ),
        (
            "a.md",
            "# Shop\ntext\n```bash\n# not a heading\n```\n## Install\n### On Linux\n",
            ["1 Shop", "  6 Install", "    7 On Linux"],
        ),
        (
            "a.py",
            "def outer():\n" + "    x = 1\n" * 101 + "    def inner():\n        pass\n\nclass A:\n    pass\n",
            ["1-104 def outer", "  103-104 def inner", "106-107 class A"],
        ),
    ],
)
async def test_the_outline_knows_many_languages(shop: Project, name: str, text: str, rows: list[str]) -> None:
    ending = "" if name.endswith((".md", ".py")) else "// end\n"
    shop.write(name, text + (ending or "\n") * 200)
    res = await shop.call("read", path=name)
    assert res.output.splitlines()[1:] == rows


async def test_reading_never_floods_the_context(shop: Project) -> None:
    shop.write("app.min.js", "x" * 300_000 + "\nlast\n")
    res = await shop.call("read", path="app.min.js")
    assert len(res.output) < 15_000 and "300,000 characters" in res.output
    assert res.output.endswith("[More: start=2]")
    listing = await shop.call("read", path=".")
    assert listing.ok and "app.min.js" in listing.output


async def test_the_only_file_with_this_name_is_read_when_the_folder_is_wrong(shop: Project) -> None:
    """Sarvam 105B asked three times for report.py instead of shop/report.py, and that was the end of its work."""
    shop.write("shop/report.py", "def revenue():\n    return 0\n")
    shop.write("shop/cart.py", "A = 1\n")
    shop.write("old/cart.py", "A = 0\n")
    shop.write("keys/.env", "TOKEN=1\n")
    found = await shop.call("read", path="report.py", start=1, end=1)
    assert found.ok
    assert found.output == "[There is no `report.py`. This is `shop/report.py`.]\n[shop/report.py, lines 1-1 of 2]\ndef revenue():"
    assert (await shop.call("read", path=str(shop.root / "src/Report.py"))).ok
    # Whoever wants to change it afterwards has read it, and is told where it is
    wrong = await shop.call("edit", path="report.py", old="return 0", new="return 1")
    assert not wrong.ok and "Do you mean `shop/report.py`?" in (wrong.error or "")
    assert (await shop.call("edit", path="shop/report.py", old="return 0", new="return 1")).ok
    # Two files have this name, or it may hold a secret: then the model has to say which one it means
    twice = await shop.call("read", path="cart.py")
    assert not twice.ok and "Closest matches: old/cart.py, shop/cart.py" in (twice.error or "")
    secret = await shop.call("read", path=".env")
    assert not secret.ok and "keys/.env" not in (secret.error or "")


async def test_a_made_up_folder_still_leads_to_the_file(shop: Project) -> None:
    """Small models often write paths as if every project was in /workspace."""
    shop.write("src/cart.py", "x = 1\n")
    for path in ("/workspace/src/cart.py", "/app/src/cart.py", "/home/user/shop/src/cart.py"):
        assert (await shop.call("read", path=path)).output == "[src/cart.py, 1 line]\nx = 1", path
    assert "src/" in (await shop.call("read", path="/workspace")).output
    assert (await shop.call("search", pattern="x", path="/workspace/src")).output == "cart.py\n1: x = 1"
    assert (await shop.call("edit", path="/workspace/docs/new.md", new="hi\n")).ok
    assert (shop.root / "docs/new.md").read_text() == "hi\n"
    assert not shop.asked
    # A real place outside the project stays what it is, and needs a question
    (shop.root.parent / "diary.txt").write_text("private")
    assert not (await shop.call("read", path=str(shop.root.parent / "diary.txt"))).ok
    assert not (await shop.call("read", path="/workspace/../../../../../../../../etc/hostname")).ok
    assert len(shop.asked) == 2


# ------------------------------------------------------------------------------------ edit

_CODE = "def total(cart):\n    amount = sum(cart)\n    return amount\n"


@pytest.mark.parametrize(
    ("before", "old", "new", "after"),
    [
        (_CODE, "sum(cart)", "sum(cart) * 2", _CODE.replace("sum(cart)", "sum(cart) * 2")),
        (_CODE, "    amount = sum(cart)\n    return amount\n", "    return sum(cart)\n", "def total(cart):\n    return sum(cart)\n"),
        # The model left out the indentation, or got it wrong
        (_CODE, "amount = sum(cart)\nreturn amount", "return sum(cart)", "def total(cart):\n    return sum(cart)\n"),
        (_CODE, "        amount = sum(cart)\n        return amount", "        a = 1\n        return a", "def total(cart):\n    a = 1\n    return a\n"),
        # Spaces at the end of a line that nobody sees
        ("a = 1   \nb = 2\n", "a = 1\nb = 2", "a = 3", "a = 3\n"),
        # Line numbers copied from an earlier listing
        (_CODE, "2:a3|     amount = sum(cart)", "2:a3|     amount = 0", _CODE.replace("sum(cart)", "0")),
        (_CODE, "2: amount = sum(cart)", "2: amount = 0", _CODE.replace("sum(cart)", "0")),
        (_CODE, "    amount = sum(cart)\n", "", "def total(cart):\n    return amount\n"),
        ("a\r\nb\r\n", "a\nb", "c\nd", "c\r\nd\r\n"),
    ],
)  # fmt: skip
async def test_text_can_be_replaced(shop: Project, before: str, old: str, new: str, after: str) -> None:
    path = shop.write("cart.txt", before)
    res = await shop.call("edit", path="cart.txt", old=old, new=new)
    assert res.ok, res.error
    assert path.read_bytes().decode() == after


async def test_an_edit_answers_briefly_and_keeps_the_change_for_the_user(shop: Project) -> None:
    shop.write("cart.py", _CODE)
    res = await shop.call("edit", path="cart.py", old="sum(cart)", new="0")
    assert res.output == "Edited `cart.py` (+1 -1, snapshot=step_1)."
    assert "-    amount = sum(cart)\n+    amount = 0" in res.diff


async def test_unclear_edits_change_nothing_and_say_what_to_do(shop: Project) -> None:
    path = shop.write("cart.py", "a = 1\nb = 2\na = 1\n")
    twice = await shop.call("edit", path="cart.py", old="a = 1", new="a = 5")
    assert not twice.ok and "2 times (lines 1, 3)" in (twice.error or "")
    missing = await shop.call("edit", path="cart.py", old="b = 3", new="b = 4")
    assert "The closest part is this" in (missing.error or "") and "b = 2" in (missing.error or "")
    no_new = await shop.call("edit", path="cart.py", old="b = 2")
    assert not no_new.ok and "Give new" in (no_new.error or "")
    broken = await shop.call("edit", path="cart.py", old="b = 2", new="b = (2")
    assert "SyntaxError" in (broken.error or "")
    assert path.read_text() == "a = 1\nb = 2\na = 1\n"
    every = await shop.call("edit", path="cart.py", old="a = 1", new="a = 5", all=True)
    assert every.ok and path.read_text() == "a = 5\nb = 2\na = 5\n"


async def test_a_whole_file_is_only_replaced_after_reading_all_of_it(shop: Project) -> None:
    created = await shop.call("edit", path="data/new.json", new={"a": [1]})
    assert created.ok and json.loads((shop.root / "data/new.json").read_text()) == {"a": [1]}

    shop.write("empty.py", "")
    assert (await shop.call("edit", path="empty.py", new="x = 1\n")).ok  # nothing to lose there

    path = shop.write("cart.py", _CODE)
    blind = await shop.call("edit", path="cart.py", new="x = 1\n")
    assert not blind.ok and "3 lines" in (blind.error or "")
    await shop.call("read", path="cart.py", start=1, end=2)
    assert not (await shop.call("edit", path="cart.py", new="x = 1\n")).ok
    await shop.call("read", path="cart.py")
    longer = f'"""Prices."""\n\n\n{_CODE}'
    assert (await shop.call("edit", path="cart.py", new=longer)).ok
    assert path.read_text() == longer


_SETTINGS = "".join(f"OPTION_{n} = {n}\n" for n in range(9)) + "TIMEOUT = 30\n"
_SHOP = "import json\n\n\ndef load():\n    return json.loads('[]')\n\n\ndef total(cart):\n    return len(cart)\n"


@pytest.mark.parametrize(
    ("name", "before", "new", "lost"),
    [
        ("config.py", _SETTINGS, "TIMEOUT = 45\n", "9 of its 10 lines"),
        ("settings.json", '{\n  "a": 1,\n  "b": 2,\n  "c": 3,\n  "d": 4\n}\n', '{"d": 5}', "5 of its 6 lines"),
        ("config.py", "A = 1\n", "", "everything in it"),
        ("shop.py", _SHOP, "def total(cart):\n    # the price\n    return sum(cart)\n", "`load`"),
        ("shop.py", _SHOP, "import json\n\n\ndef count(cart):\n    return len(cart)\n", "`load`, `total`"),
        ("a.js", "function a() {\n}\nconst b = () => {\n}\n", "function a() {\n  return 1\n}\n", "`b`"),
    ],
)
async def test_a_part_never_replaces_the_whole_file(
    shop: Project, name: str, before: str, new: str, lost: str
) -> None:
    """Small models read a file and then send only the line they want to change."""
    path = shop.write(name, before)
    await shop.call("read", path=name)
    for old in ({}, {"old": ""}):
        res = await shop.call("edit", path=name, new=new, **old)
        assert not res.ok and f"and {lost} would be gone" in (res.error or "")
        assert path.read_text() == before


async def test_a_refused_part_shows_the_place_it_was_meant_for(shop: Project) -> None:
    path = shop.write("config.py", _SETTINGS)
    await shop.call("read", path="config.py")
    res = await shop.call("edit", path="config.py", new="TIMEOUT = 45")
    assert (res.error or "").endswith("The closest part is this:\nOPTION_8 = 8\nTIMEOUT = 30")
    assert (await shop.call("edit", path="config.py", old="TIMEOUT = 30", new="TIMEOUT = 45")).ok
    assert path.read_text() == _SETTINGS.replace("30", "45")


@pytest.mark.parametrize(
    ("name", "before", "new"),
    [
        ("shop.py", _SHOP, _SHOP.replace("len(cart)", "sum(cart)")),
        ("shop.py", _SHOP, _SHOP.replace("def total", "def price")),
        ("shop.py", _SHOP, "from store import load\n\n\ndef total(cart):\n    return len(cart)\n"),
        ("shop.py", _SHOP, "from store import (\n    load,\n)\n\n\ndef total(cart):\n    return len(cart)\n"),
        ("shop.js", "function load() {\n}\nfunction b() {\n}\n", "import { load } from './store.js'\nfunction b() {\n}\n"),
        ("notes.md", "# Shop\n## Use\nRun it.\n## Test\nRun the tests.\n", "# Shop\n## Use\nRun it, then the tests.\n"),
        ("stub.py", "print('hello')\nprint('you')\n", "print('hello, you')\n"),
    ],
)
async def test_a_whole_new_version_is_still_possible(shop: Project, name: str, before: str, new: str) -> None:
    path = shop.write(name, before)
    await shop.call("read", path=name)
    res = await shop.call("edit", path=name, new=new)
    assert res.ok, res.error
    assert path.read_text() == new


@pytest.mark.parametrize(
    ("before", "old", "new", "after"),
    [
        ("def f(a):\n    return a\n", "def f(a):\\n    return a", "def f(b):\\n    return b", "def f(b):\n    return b\n"),
        ("x = 1\n", "x = 1", "x = 1\\ny = 2", "x = 1\ny = 2\n"),
        ("", "", 'import os\\nprint(\\"a\\")\\n', 'import os\nprint("a")\n'),
        # These belong to the code
        ("print('a')\n", "print('a')", "print('a\\nb')", "print('a\\nb')\n"),
        ("a = '\\n'\n", "'\\n'", "'\\n\\n'", "a = '\\n\\n'\n"),
    ],
)
async def test_line_breaks_that_were_escaped_twice_are_repaired(
    shop: Project, before: str, old: str, new: str, after: str
) -> None:
    path = shop.write("cart.py", before)
    res = await shop.call("edit", path="cart.py", old=old, new=new)
    assert res.ok, res.error
    assert path.read_text() == after


async def test_errors_in_a_broken_file_can_be_fixed_one_by_one(shop: Project) -> None:
    path = shop.write("broken.py", "a = (1\n\ndef f(:\n    pass\n")
    first = await shop.call("edit", path="broken.py", old="a = (1", new="a = (1)")
    assert first.ok and "still has an error" in first.output
    second = await shop.call("edit", path="broken.py", old="def f(:", new="def f():")
    assert second.ok and "error" not in second.output
    compile(path.read_text(), "broken.py", "exec")


async def test_what_the_user_changed_while_the_question_was_open_is_kept(shop: Project) -> None:
    """The user may type in their own editor for minutes before they press Allow."""
    path = shop.write("cart.py", "TAX = 1\nLIMIT = 5\n")

    async def _slow_yes(_request: PermissionPromptRequest) -> PermissionDecision:
        path.write_text("TAX = 1\nLIMIT = 99\n")
        return PermissionDecision(allowed=True, reason="Allowed by user.")

    await shop.store.update_session_settings(shop.session.id, terminal_mode=TerminalMode.ADVANCED)
    shop.bundle.permissions.approval_callback = _slow_yes
    res = await shop.call("edit", path="cart.py", old="TAX = 1", new="TAX = 2")
    assert not res.ok and "changed" in (res.error or "")
    assert path.read_text() == "TAX = 1\nLIMIT = 99\n"

    async def _yes(_request: PermissionPromptRequest) -> PermissionDecision:
        return PermissionDecision(allowed=True, reason="Allowed by user.")

    shop.bundle.permissions.approval_callback = _yes
    assert (await shop.call("edit", path="cart.py", old="TAX = 1", new="TAX = 2")).ok
    assert path.read_text() == "TAX = 2\nLIMIT = 99\n"


async def test_a_protected_file_is_never_quoted_before_the_user_agrees(shop: Project) -> None:
    shop.write(".env", "KEY=hunter2\n")
    for arguments in ({"old": "KEY=x", "new": "KEY=y"}, {"new": "KEY=y"}):
        res = await shop.call("edit", path=".env", **arguments)
        assert not res.ok and "protected" in (res.error or "") and "hunter2" not in (res.error or "")
    assert (await shop.call("search", pattern="hunter2")).output == "(no matches)"
    (shop.root / "notes.txt").symlink_to(".env")
    assert (await shop.call("search", pattern="hunter2")).output == "(no matches)"


# ---------------------------------------------------------------------------------- search


async def test_matches_are_listed_by_file(shop: Project) -> None:
    shop.write("src/cart.py", _CODE)
    shop.write("src/shop.py", "from cart import total\n")
    res = await shop.call("search", pattern="total")
    assert res.output == "src/cart.py\n1: def total(cart):\nsrc/shop.py\n1: from cart import total"
    assert (await shop.call("search", pattern="def total(")).output.endswith("1: def total(cart):")
    assert (await shop.call("search", pattern="login")).output == "(no matches)"
    assert "src/shop.py" in (await shop.call("search", pattern="shop")).output  # found by its name


@pytest.mark.parametrize(
    ("pattern", "names"),
    [
        ("*.py", ["src/cart.py", "src/a/test_cart.py"]),
        ("src/**/*.py", ["src/cart.py", "src/a/test_cart.py"]),
        ("test_*", ["src/a/test_cart.py"]),
        ("*.{ts,tsx}", ["src/app.ts", "src/view.tsx"]),
        ("cart.*", ["src/cart.py"]),
    ],
)
async def test_files_are_found_by_name(shop: Project, pattern: str, names: list[str]) -> None:
    for name in ("src/cart.py", "src/a/test_cart.py", "src/app.ts", "src/view.tsx", "node_modules/x.py"):
        shop.write(name, "nothing\n")
    assert (await shop.call("search", pattern=pattern)).output.splitlines() == names


async def test_a_regex_is_not_taken_for_a_file_name(shop: Project) -> None:
    shop.write("a.py", "def log_in_user():\n    pass\n")
    for pattern in ("def .*user", r"log\w*user", "log.*"):
        assert "1: def log_in_user" in (await shop.call("search", pattern=pattern)).output, pattern


# --------------------------------------------------------------------------- earlier names


async def test_the_earlier_names_still_work_with_their_own_format(shop: Project) -> None:
    """Saved sessions show these calls to the model, so it goes on using them."""
    path = shop.write("cart.py", _CODE)
    read = await shop.call("fs_read", path="cart.py", start_line=2, end_line=2)
    row = read.output.splitlines()[1]
    assert row.endswith("|     amount = sum(cart)")
    edit = {"start_anchor": row.split("|")[0], "new": "    amount = 0"}
    res = await shop.call("fs_edit", path="cart.py", edits=[edit])
    assert res.ok and "Fresh anchors:" in res.output
    assert path.read_text() == _CODE.replace("sum(cart)", "0")
    assert (await shop.call("fs_search", mode="grep", pattern="amount")).output.startswith("cart.py:2:")
    assert (await shop.call("exec_cmd", command="ls")).ok
    unknown = await shop.call("open_file", path="cart.py")
    assert "Use read, edit, search or run" in (unknown.error or "")
