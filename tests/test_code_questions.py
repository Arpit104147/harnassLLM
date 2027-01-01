"""Questions in ordinary words find the code that answers them, and exact names are found as before."""

from __future__ import annotations

import json
import shutil
import sqlite3
import time
from pathlib import Path

import pytest

from harnass.config import HarnessConfig
from harnass.engine import retrieval
from harnass.engine.code_words import other_words, told_and_code
from harnass.engine.retrieval import CodeIndex

REPO = Path(__file__).resolve().parents[1]
QUESTIONS = Path(__file__).parent / "fixtures" / "code_questions.json"
OTHERS = {f"other_{n}.py": f"def part_{n}(x):\n    return x * {n}\n" for n in range(20)}  # so that words can be rare


def _index(root: Path) -> CodeIndex:
    index = CodeIndex(root, HarnessConfig(workspace_root=root, global_config_dir=root.parent / "settings"))
    until = time.monotonic() + 120
    while not index.update().complete:
        assert time.monotonic() < until
    return index


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def _found(index: CodeIndex, question: str) -> list[str]:
    return [hit.path for hit in index.retrieve(question, max_tokens=6_000, shown_lines=30)]


# (part of the file with questions, folders with the code, least hits in the first 3 and in the first 8).
# Before the search was changed for such questions, they were 10 and 12 of 39, and 8 and 11 of 18.
# Of those that were held back until the end: 3 and 3 of 13 before, 5 and 8 after; 3 and 4 of 6 before, 4 and 5 after
# The app's own browser brought 11,000 lines more to look through: 22 and 30 became 19 and 31
@pytest.mark.parametrize(
    ("part", "folders", "in_3", "in_8"),
    [("app", ("backend", "frontend/src", "tests", "evals", "installer"), 19, 27), ("interface", ("frontend/src",), 8, 12)],
)
def test_questions_in_ordinary_words_find_their_files(
    tmp_path: Path, part: str, folders: tuple[str, ...], in_3: int, in_8: int
) -> None:
    root = tmp_path / "code"
    left_out = shutil.ignore_patterns("fixtures", "__pycache__", ".*", "*.pyc")
    for folder in folders:
        if not (REPO / folder).is_dir():
            pytest.skip("only a part of the repository is here")
        shutil.copytree(REPO / folder, root if len(folders) == 1 else root / folder, ignore=left_out)
    index = _index(root)
    places = {}
    for question, files in json.loads(QUESTIONS.read_text("utf-8"))[part]:
        assert all((root / file).is_file() for file in files), question  # an answer that moved has to be looked up again
        places[question] = next((n for n, path in enumerate(_found(index, question), 1) if path in files), 99)
    missed = "\n".join(f"{place:>3} {question}" for question, place in places.items() if place > 3)
    assert sum(place <= 3 for place in places.values()) >= in_3, missed
    assert sum(place <= 8 for place in places.values()) >= in_8, missed


def test_an_everyday_word_is_no_name_but_a_word_that_is_meant_as_one_is(tmp_path: Path) -> None:
    index = _index(_write(tmp_path / "code", {
        "app/pick.py": "def decide(items):\n    return items[0]\n",
        "app/view.py": "class Terminal:\n    size = 3\n\n\ndef run():\n    return Terminal()\n",
        "rules/policy.py": '"""Whether a command in the terminal may run, or the user is asked first."""\n\n\n'
        "def verdict_for(text):\n    # A command that only looks is allowed\n    return text in ('ls', 'pwd')\n",
        **OTHERS,
    }))  # fmt: skip
    assert _found(index, "Where do we decide whether the model may run a terminal command?")[0] == "rules/policy.py"
    for question in ("What does decide do?", "make decide quicker", "Where is `decide`?", "decide"):
        assert _found(index, question)[0] == "app/pick.py", question
    assert _found(index, "Why is the Terminal class so small?")[0] == "app/view.py"


def test_comments_the_top_of_a_file_and_messages_count_as_words_of_a_place(tmp_path: Path) -> None:
    filler = "\n\n".join(f"def step_{n}(value):\n    return value + {n}" for n in range(12))
    index = _index(_write(tmp_path / "code", {
        "a.py": f'"""Keeps the laptop from falling asleep."""\n\n{filler}\n',
        "b.js": "// Rounds an amount to whole cents\nfunction q7(x) {\n  return Math.round(x * 100) / 100;\n}\n",
        "c.py": "def z9(kind):\n    raise ValueError('Two parcels got the same label')\n",
        **OTHERS,
    }))  # fmt: skip
    assert _found(index, "What stops the laptop from sleeping?")[0] == "a.py"
    assert index.retrieve("Where are amounts rounded to cents?", max_tokens=900)[0].ref == "b.js:1-4 q7"
    assert _found(index, "Why do I read that parcels have the same label?")[0] == "c.py"


def test_tests_come_behind_the_code_unless_they_are_asked_for(tmp_path: Path) -> None:
    index = _index(_write(tmp_path / "code", {
        "shop/refunds.py": "def give_back(order):\n    return -order.total\n",
        "tests/test_refunds.py": "def test_a_refund_of_an_order_gives_the_whole_total_back():\n    refund = order = total = 1\n    assert refund\n",
    }))  # fmt: skip
    assert _found(index, "How do we refund the total of an order?")[0] == "shop/refunds.py"
    assert _found(index, "Which test looks at the refund of an order?")[0] == "tests/test_refunds.py"
    name = "test_a_refund_of_an_order_gives_the_whole_total_back"
    assert _found(index, f"Why does {name} fail?")[0] == "tests/test_refunds.py"


def test_places_in_several_files_come_before_many_of_one(tmp_path: Path) -> None:
    many = "\n\n".join(f"def invoice_{n}(invoice):\n    return invoice + {n}" for n in range(10))
    index = _index(_write(tmp_path / "code", {
        "big.py": f"{many}\n", "one.py": "def send(invoice):\n    return invoice\n", "two.py": "def tax(invoice):\n    return invoice\n",
    }))  # fmt: skip
    assert set(_found(index, "How does an invoice go through all of the program here?")[:3]) == {"big.py", "one.py", "two.py"}
    assert _found(index, "How does an invoice go through all of the program here?").count("big.py") > 1  # the rest comes behind


def test_words_that_mean_the_same_are_known() -> None:
    assert {"gpu", "vram"} <= set(other_words(["graphics"]))
    assert "secret" in other_words(["passwords"]) and "download" in other_words(["fetching"])
    assert "delete" not in other_words(["remove", "delete"])  # it is there already
    assert other_words(["lantern", "of"]) == []


def test_what_is_told_to_people_is_split_from_the_code() -> None:
    lines = ["# Adds it up", "def add(a, b):", '    """The sum', '    of both."""', '    log("two numbers came in", "add")', "    return a + b"]
    told, code = told_and_code(lines, ("#",))
    assert told.splitlines() == ["# Adds it up", '    """The sum', '    of both."""', "two numbers came in"]
    assert code.splitlines() == ["def add(a, b):", '    log( , "add")', "    return a + b"]
    page = ['<button title="Close">Save and go on</button>']
    assert told_and_code(page, ("//",))[0] == "Save and go on"
    for line in ('"' * 200_000, "'a b" * 60_000, "<>" * 90_000, 'x = "' + "a " * 900):  # long lines take no long time
        began = time.monotonic()
        told_and_code([line], ("#",))
        assert time.monotonic() - began < 1.0


def test_an_index_of_an_older_version_is_made_anew(tmp_path: Path) -> None:
    root = _write(tmp_path / "code", {"a.py": "def alpha():\n    return 1\n"})
    (root / ".harness").mkdir()
    db = sqlite3.connect(root / ".harness" / retrieval.INDEX_NAME)
    db.executescript(
        "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT); INSERT INTO meta VALUES ('version', '2');"
        "CREATE TABLE files(path TEXT PRIMARY KEY, hash TEXT, mtime_ns INTEGER, size INTEGER, stem TEXT);"
        "INSERT INTO files VALUES ('gone.py', 'x', 1, 1, 'gone');"
        "CREATE VIRTUAL TABLE chunk_fts USING fts5(name, body, tokenize='unicode61 remove_diacritics 2');"
    )
    db.commit()
    db.close()
    index = _index(root)
    assert index._build.result.indexed == ["a.py"]
    assert _found(index, "alpha") == ["a.py"]
