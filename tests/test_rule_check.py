"""The app keeps the rules of a task and has the finished work compared with them."""

import json
from pathlib import Path

import pytest

from harnass.engine.rule_check import RuleBook, is_small_talk, split_rules
from harnass.engine.unused_code import Unused

TASK = """Build a lawn mower game in this folder.

THE MOWER
- Top speed is 9 km/h forwards and 4 km/h backwards. It cannot turn on the spot: the smallest circle has a radius of 1.5 m.
- The bag holds 100 litres, and 1 square metre gives 1 litre. When it is full, nothing more is cut until it is
  emptied at the compost heap.
- A full tank lasts 3 minutes.

THE GAME:
1. At 95 percent I win. My best time is still there, e.g. after I close the page.
```
not a rule: this is code. And this too. Neither is this.
```
Thanks!"""


def test_a_task_is_cut_into_its_single_rules() -> None:
    rules = split_rules(TASK)
    assert [(r.about, r.text) for r in rules] == [
        ("", "Build a lawn mower game in this folder."),
        ("THE MOWER", "Top speed is 9 km/h forwards and 4 km/h backwards."),
        ("THE MOWER", "It cannot turn on the spot: the smallest circle has a radius of 1.5 m."),
        ("THE MOWER", "The bag holds 100 litres, and 1 square metre gives 1 litre."),
        ("THE MOWER", "When it is full, nothing more is cut until it is emptied at the compost heap."),
        ("THE MOWER", "A full tank lasts 3 minutes."),
        ("THE GAME", "At 95 percent I win."),
        ("THE GAME", "My best time is still there, e.g. after I close the page."),
    ]


@pytest.mark.parametrize("text", ["continue", "Continue exactly where you stopped.", "ok, go on please", "yes do it"])
def test_going_on_is_no_rule(text: str) -> None:
    assert is_small_talk(text) and split_rules(text) == []


def _book(tmp_path: Path, task: str = TASK) -> RuleBook:
    (tmp_path / "game.js").write_text("const TOP = 2.5; // m/s\nconst BACK = 1.11;\nconst bag = 100;\n")
    book = RuleBook.load(tmp_path / "rules.json")
    book.take(task)
    book.note_files(["game.js"])
    return book


async def _compare(book: RuleBook, root: Path, *answers: str) -> list[str]:
    asked: list[str] = []
    left = list(answers)

    async def ask(prompt: str) -> str:
        asked.append(prompt)
        return left.pop(0) if left else ""

    assert [n async for n in book.compare(root, ask, 4_000)] or not answers
    return asked


async def test_only_a_line_that_is_really_there_counts(tmp_path: Path) -> None:
    book = _book(tmp_path)
    asked = await _compare(
        book,
        tmp_path,
        "Here is my list:\n"
        "1 | SKIP | this is the whole task\n"
        "2 | DONE | game.js | `const TOP = 2.5;   // m/s`\n"
        "**3** | MISSING | the radius is not limited\n"
        "4. | DONE | game.js | const bagSize = 100 * litres;\n"  # invented
        "5 | done | const bag = 100;\n"  # without the file
        "6 | MISSING | there is no tank",
        "4 | DONE | game.js | const bagSize = 100 * litres;",
    )
    assert "=== game.js\nconst TOP = 2.5; // m/s" in asked[0] and "\n2. THE MOWER: Top speed" in asked[0]
    assert [r.state for r in book.rules] == ["unclear", "done", "open", "open", "done", "open", "unclear", "unclear"]
    assert (book.rules[1].file, book.rules[1].line) == ("game.js", "const TOP = 2.5;   // m/s")
    assert book.rules[3].why == "the app found no line that does it"
    # What was left out or could not be found is asked once more, and nothing else
    again = asked[1].split("Rules of the task:")[1]
    assert "You were asked about these rules before" in asked[1] and [n for n in range(1, 9) if f"\n{n}. " in again] == [4, 7, 8]
    assert book.for_user == "Compared with your task: 2 of 8 rules are done, 3 missing, 3 cannot be seen in the code"
    note = book.next_note()
    assert note and "- A full tank lasts 3 minutes. (there is no tank)" in note.for_model and "Do them now" in note.for_model


async def test_open_rules_come_back_in_small_portions_and_not_for_ever(tmp_path: Path) -> None:
    task = "Do this:\n" + "\n".join(f"- The rule number {n} has to hold" for n in range(1, 8))
    book = _book(tmp_path, task)
    await _compare(book, tmp_path, "\n".join(f"{n} | MISSING | nothing there" for n in range(1, 8)))
    first = book.next_note()
    assert first and first.for_model.count("- The rule") == 5 and "2 more follow after these" in first.for_model
    asked = await _compare(book, tmp_path, "\n".join(f"{n} | {'DONE | game.js | const bag = 100;' if n < 5 else 'MISSING | no'}" for n in range(1, 6)))
    assert len(asked) == 1
    assert asked[0].count("has to hold") == 5  # only what the model has worked on
    second = book.next_note()
    assert second and second.for_model.count("- The rule") == 3
    rounds = 0
    while any(rule.given for rule in book.rules):
        await _compare(book, tmp_path, "5 | MISSING | no\n6 | MISSING | no\n7 | MISSING | no")
        book.next_note()
        rounds += 1
    assert rounds == 2 and not book.active and book.next_note() is None
    assert book.still_open == (
        "3 of 7 rules of your task are still open: The rule number 5 has to hold The rule number 6 has to hold The rule number 7 has to hold"
    )
    book.take("continue")
    assert book.active  # new tries, because the user wants it


async def test_a_line_that_is_gone_makes_its_rule_open_again(tmp_path: Path) -> None:
    book = _book(tmp_path)
    await _compare(book, tmp_path, "\n".join(f"{n} | DONE | game.js | const bag = 100;" for n in range(1, 9)))
    assert not book.open and not book.active
    assert book.due(tmp_path) == []
    (tmp_path / "game.js").write_text("const TOP = 2.5;\n")
    assert len(book.due(tmp_path)) == 8


async def test_a_model_that_does_not_understand_is_left_alone(tmp_path: Path) -> None:
    book = _book(tmp_path)

    async def ask(prompt: str) -> str:
        return "I think everything looks great!"

    assert [n async for n in book.compare(tmp_path, ask, 4_000)] == []
    assert not any(rule.seen for rule in book.rules)


def test_the_list_stays_after_a_restart_and_hears_later_words(tmp_path: Path) -> None:
    book = _book(tmp_path)
    book.take("The tank should last 5 minutes instead.")
    again = RuleBook.load(tmp_path / "rules.json")
    assert [r.text for r in again.rules] == [r.text for r in book.rules] and again.later == ["The tank should last 5 minutes instead."]
    assert "It counts more than the rules:\n- The tank should last 5 minutes" in again._question("", again.rules[:1])
    (tmp_path / "rules.json").write_text("{broken")
    assert RuleBook.load(tmp_path / "rules.json").rules == []


def test_which_files_belong_to_a_task_is_kept_at_once(tmp_path: Path) -> None:
    book = _book(tmp_path)
    book.note_files(["b.js", "a.js"], ["b.js"])
    book.note_page(["a.js line 1: x is not defined"])
    again = RuleBook.load(tmp_path / "rules.json")
    assert (again.files, again.made, again.page) == (["a.js", "b.js", "game.js"], ["b.js"], ["a.js line 1: x is not defined"])
    old = json.loads((tmp_path / "rules.json").read_text())
    del old["made"], old["page"]  # as 0.8.4 wrote it
    (tmp_path / "rules.json").write_text(json.dumps(old))
    assert RuleBook.load(tmp_path / "rules.json").made == ["a.js", "b.js", "game.js"]


async def test_a_small_project_is_shown_whole(tmp_path: Path) -> None:
    book = _book(tmp_path)
    (tmp_path / "page.html").write_text("<h1>Hi</h1>\n")
    assert list(book._code(tmp_path, 10_000, ["game.js", "page.html", "gone.js"])[0]) == ["game.js", "page.html"]
    assert list(book._code(tmp_path, 60, ["game.js", "page.html"])[0]) == ["game.js"]  # no room for all of it
    due = [n async for n in book.compare(tmp_path / "nowhere", lambda _: None, 4_000)]
    assert due == []  # there is nothing to compare


def test_a_new_task_begins_a_new_list_when_the_old_one_is_done(tmp_path: Path) -> None:
    book = _book(tmp_path)
    second = "Now the shop:\n- It has a cart with prices\n- It shows the total sum\n- It sends an email"
    book.take(second)
    assert len(book.rules) == 11  # the first task is not finished
    for rule in book.rules:
        rule.state = "done"
    book.take(second.replace("cart", "basket"))
    assert [r.text for r in book.rules][0] == "It has a basket with prices" and book.files == []


def test_a_message_that_was_changed_replaces_its_rules(tmp_path: Path) -> None:
    book = RuleBook.load(tmp_path / "rules.json")
    book.take("- one is red here\n- two is blue here\n- three is green here", turn=1)
    book.take("- four is black here\n- five is white here\n- six is grey here", turn=2)
    book.take("- four is black here\n- five is yellow here\n- six is grey here", turn=2)
    assert [rule.text.split()[2] for rule in book.rules] == ["red", "blue", "green", "black", "yellow", "grey"]


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("Fix the bug.\nWhen I click on Start nothing happens. The console says that x is not defined. I tried it twice.", 0),
        ("- make the header blue\n- add a search box", 0),
        ("- make the header blue\n- add a search box\n- show ten rows on a page", 3),
        ("What does this project do?", 0),
        ("Please read this. " + "The sky was very blue that day. " * 50, 0),
        ("- 按钮必须是蓝色的\n- 添加一个搜索框架吧\n- 每页显示十行内容", 3),
        ("- शीर्षक नीला होना चाहिए\n- एक खोज बॉक्स जोड़ें\n- हर पेज पर दस पंक्तियाँ दिखाएँ", 3),
    ],
)
def test_short_messages_need_no_list(tmp_path: Path, text: str, count: int) -> None:
    book = RuleBook.load(tmp_path / "rules.json")
    book.take(text)
    assert len(book.rules) == count
    assert (tmp_path / "rules.json").exists() == bool(count)


def test_big_files_are_named_and_not_shown(tmp_path: Path) -> None:
    book = _book(tmp_path)
    (tmp_path / "big.js").write_text("x();\n" * 9_000)
    (tmp_path / "game.test.js").write_text("test();\n")
    book.note_files(["big.js", "game.test.js", "gone.js"])
    shown, code = book._code(tmp_path, 10_000)
    assert list(shown) == ["game.js", "game.test.js"]
    assert "Not shown: big.js. If a rule can be done there, write SKIP." in code
    assert json.loads((tmp_path / "rules.json").read_text())["rules"]


GARDEN = """Build a garden game in this folder.

THE GARDEN
- The garden is 24 x 18 metres.
- The sun throws real shadows.
- There are 60,000 blades of grass.

THE MOWER
- B switches the blades on and off.
- My best time is still there after I close the page.
- The bag holds 100 litres.
"""
_CODE = """const GAME = { best: null };
function saveBest() { localStorage.setItem("best", GAME.best); }
function setInput(mower, keys) {
  const blade = keys["b"] || keys["B"] ? true : false;
  mower.bladesOn = blade;
}
"""


async def test_a_model_that_begins_to_count_again_at_every_heading(tmp_path: Path) -> None:
    """Sarvam 105B did this, and three rules got the reasons of other rules."""
    book = _book(tmp_path, GARDEN)
    await _compare(
        book,
        tmp_path,
        "1 | SKIP | the whole work\n2 | DONE | game.js | const TOP = 2.5;\n3 | MISSING | no shadows\n4 | MISSING | 300 blades\n"
        "5 | MISSING | no B key\n6 | MISSING | not kept\n7 | DONE | game.js | const bag = 100;\n\n"
        "THE GARDEN\n1 | DONE | game.js | const TOP = 2.5;\n2 | MISSING | no shadows\n3 | MISSING | 300 blades",
    )
    assert [(r.state, r.why) for r in book.rules[:4]] == [("unclear", "the whole work"), ("done", ""), ("open", "no shadows"), ("open", "300 blades")]


@pytest.mark.parametrize("numbers", [range(9, 12), range(1, 4)])
async def test_the_numbers_go_on_in_the_second_question(tmp_path: Path, numbers: range) -> None:
    task = "Do this:\n" + "\n".join(f"- The rule number {n} has to hold" for n in range(1, 12))
    book = _book(tmp_path, task)
    first = "\n".join(f"{n} | DONE | game.js | const bag = 100;" for n in range(1, 9))
    asked = await _compare(book, tmp_path, first, "\n".join(f"{n} | MISSING | reason {at}" for at, n in enumerate(numbers, 9)))
    assert len(asked) == 2 and "\n9. Do this: The rule number 9 has to hold" in asked[1]
    assert [r.why for r in book.rules[8:]] == ["reason 9", "reason 10", "reason 11"]


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ('const blade = keys["b"] || keys["B"] ? true : false; mower.bladesOn = blade;', True),  # two lines as one, with |
        ("setInput(mower, keys) { ... mower.bladesOn = blade; }", True),  # shortened
        ("saveBest() keeps it in localStorage", True),  # only the names, and all of them are there
        ("drawShadows(gl, world, sunDirection)", False),
        ("mower.toggleBlades(!mower.bladesOn)", False),
        ("true", False),
        ("const x", False),
    ],
)
async def test_a_line_that_was_not_copied_exactly(tmp_path: Path, line: str, found: bool) -> None:
    book = _book(tmp_path, GARDEN)
    (tmp_path / "game.js").write_text(_CODE)
    others = "\n".join(f"{n} | SKIP | x" for n in range(1, 8) if n != 5)
    for said in (f"5 | DONE | game.js | {line}", f"5 | DONE | {line}"):  # with and without the name of the file
        book.rules[4].state, book.rules[4].seen = "open", False
        await _compare(book, tmp_path, f"{others}\n{said}" if not book.rules[0].seen else said, said)
        assert book.rules[4].state == ("done" if found else "open"), said
        assert book.rules[4].file == ("game.js" if found else "")


async def test_what_is_surely_missing_comes_first(tmp_path: Path) -> None:
    book = _book(tmp_path, GARDEN)
    invented = "\n".join(f"{n} | DONE | game.js | nothingLikeThis{n}(at, all)" for n in range(1, 7))
    await _compare(book, tmp_path, f"{invented}\n7 | MISSING | no bag", invented)
    note = book.next_note()
    assert note and note.for_model.splitlines()[3] == "- The bag holds 100 litres. (no bag)"


async def _look_twice(book: RuleBook, root: Path, *answers: str, unused: tuple = ()) -> list[str]:
    asked, left = [], list(answers)

    async def ask(prompt: str) -> str:
        asked.append(prompt)
        return left.pop(0)

    assert [n async for n in book.compare(root, ask, 4_000, unused=unused, strict=True)] and not left
    return asked


async def test_a_stricter_look_at_what_the_first_one_calls_done(tmp_path: Path) -> None:
    """Sarvam 105B called 16 of 18 rules done that were not. Asked part by part, it found all but two of them."""
    book = _book(tmp_path, GARDEN)
    kind = "1 | SKIP | the whole\n" + "\n".join(f"{n} | DONE | game.js | const bag = 100;" for n in range(2, 7)) + "\n7 | MISSING | no bag"
    asked = await _look_twice(
        book, tmp_path, kind,
        "2 | YES | game.js | const TOP\n3 | YES | game.js | a light\n3 | NO | the shadow map is never read\n4 | NO | | 300 blades",
        "6 | NO | never saved",
    )
    assert len(asked) == 3 and "Split every rule into its single parts" in asked[1] and "\n7. " not in asked[1] + asked[2]
    assert asked[0].split("Rules of the task:")[0] == asked[1].split("Rules of the task:")[0]  # read again for a fraction of the price
    assert [r.state for r in book.rules] == ["unclear", "done", "doubt", "doubt", "done", "doubt", "open"]
    assert book.for_user == "Compared with your task: 2 of 7 rules are done, 1 missing, 3 in doubt, 1 cannot be seen in the code"
    note = book.next_note()
    sure, unsure = note.for_model.split("These may be wrong.")
    assert "- The bag holds 100 litres. (no bag)" in sure and "it can be mistaken" in unsure
    assert "- The sun throws real shadows. (the shadow map is never read)" in unsure and "- There are 60,000 blades of grass. (300 blades)" in unsure
    # What is only in doubt goes to the model once, and does not keep the task open
    book.rules[6].state = "done"
    assert book.waiting and not book.active and book.next_note() is None and book.open == []
    again = RuleBook.load(tmp_path / "rules.json")
    assert [r.state for r in again.rules].count("doubt") == 3


async def test_code_that_nothing_uses_proves_nothing(tmp_path: Path) -> None:
    book = _book(tmp_path, GARDEN)
    (tmp_path / "game.js").write_text(_CODE)
    unused = (Unused("game.js", 2, "saveBest", "nothing calls `saveBest()`", True), Unused("game.js", 1, "GAME", "`GAME` is set, but nothing ever reads it", False))
    said = "\n".join(f"{n} | SKIP | x" for n in (1, 2, 3, 4, 7)) + '\n5 | DONE | game.js | mower.bladesOn = blade;\n6 | DONE | game.js | function saveBest() { localStorage.setItem("best", GAME.best); }'
    [first, _] = await _look_twice(book, tmp_path, said, "5 | YES | game.js | mower.bladesOn = blade;", unused=unused)
    assert "it does nothing:\n- game.js line 2: nothing calls `saveBest()`\n- game.js line 1: `GAME` is set" in first
    assert (book.rules[5].state, book.rules[5].why) == ("open", "the code is there, but nothing calls `saveBest()`")
    assert book.rules[4].state == "done"


def test_rules_are_numbered_and_a_new_list_counts_from_one(tmp_path: Path) -> None:
    book = _book(tmp_path)
    assert [r.id for r in book.rules] == [f"R{n}" for n in range(1, 9)]
    for rule in book.rules:
        rule.state = "done"
    book.take("Now the shop:\n- It has a cart with prices\n- It shows the total sum\n- It sends an email")
    assert [(r.id, r.text) for r in book.rules][:1] == [("R1", "It has a cart with prices")]
    assert book._number(book.rules[2]) == 3  # the numbers in the questions stay as they were
