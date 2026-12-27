"""Known methods as animations: the app calculates every step, so the results must be right, and be seen well."""

import json
import random
from typing import Any

import pytest

from harnass.engine import animation_kinds as kinds
from harnass.engine.animation import Animation
from harnass.engine.animation_board import WIDTH, edges_of, wide
from harnass.engine.animation_methods import METHODS, Ask, exact, left_over, methods_in
from harnass.engine.animation_methods.life import balance, shells
from harnass.engine.code_walk import CannotRun, walk
from tests.fakes.animation_kinds_demo import ANSWERS


def _pictures(animation: Animation) -> list[dict[str, dict[str, Any]]]:
    """Return what is on the board after every step, as the interface puts it together."""
    now: dict[str, dict[str, Any]] = {}
    pictures = []
    for step in animation.steps:
        assert step.put is not None
        now = {name: item for name, item in now.items() if name not in step.gone} | step.put
        pictures.append(now)
    return pictures


def _said(animation: Animation) -> str:
    return " ".join(f"{s.title} {s.say}" for s in animation.steps)


def _facts(animation: Animation) -> list[str]:
    return [item["text"] for name, item in _pictures(animation)[-1].items() if name.startswith("fact")]


def _overlap(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    return min(min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1]))


def problems(animation: Animation) -> list[str]:
    """Say what could not be read or seen well."""
    found = []
    for n, (step, picture) in enumerate(zip(animation.steps, _pictures(animation), strict=True), 1):
        where = f"{animation.title} step {n}"
        if not picture:
            found.append(f"{where}: empty")
        if not 8 < len(step.say) < 260 or step.say[-1] not in ".?!…”:" or not 0 < len(step.title) < 76:
            found.append(f"{where}: words {step.title!r} {step.say!r}")
        boxes = {name: edges_of(item) for name, item in picture.items()}
        for name, item in picture.items():
            left, top, right, low = boxes[name]
            if left < -3 or right > WIDTH + 3 or top < -4 or low > animation.height + 2:
                found.append(f"{where}: {name} is outside {boxes[name]}")
            size = item.get("size", 14)
            if item["kind"] == "box" and any(wide(line, size) > item["w"] + 2 for line in item.get("text", "").split("\n")):
                found.append(f"{where}: {name} is too small for {item['text']!r}")
        solid = [n for n, i in picture.items() if i["kind"] in ("box", "dot") and i.get("text") and i.get("tone") not in ("frame", "words")]
        words = [n for n, i in picture.items() if i["kind"] in ("text", "pointer") and i.get("text")]
        for i, a in enumerate(solid):
            found += [f"{where}: {a} covers {b}" for b in solid[i + 1 :] if _overlap(boxes[a], boxes[b]) > 8]
        for i, a in enumerate(words):
            found += [f"{where}: {a} and {b} lie on each other" for b in words[i + 1 :] if _overlap(boxes[a], boxes[b]) > 4]
    return found


@pytest.mark.parametrize("name", [m.name for m in METHODS])
def test_every_known_method_can_be_seen_well(name: str) -> None:
    method = next(m for m in METHODS if m.name == name)
    from harnass.engine.animation_board import Board

    board = Board(name)
    method.draw(board, Ask(""))
    animation = board.finish()
    assert 3 <= len(animation.steps) <= 48 and animation.height < 480
    assert problems(animation) == []
    assert len(animation.block()) < 60_000


def test_names_are_there_once_and_find_their_method() -> None:
    names = [m.name for m in METHODS]
    assert len(names) == len(set(names)) and len(names) > 220


@pytest.mark.parametrize("sort", ["bubble sort", "insertion sort", "selection sort", "shell sort", "merge sort", "quick sort", "counting sort", "radix sort", "heap sort"])
def test_sorting_really_sorts(sort: str) -> None:
    dice = random.Random(3)
    for _ in range(12):
        values = [dice.randint(0, 9) for _ in range(dice.randint(3, 9))]
        animation = exact(f"{sort} {' '.join(map(str, values))}")
        assert animation
        last = _pictures(animation)[-1]
        cells = [i for n, i in last.items() if i["kind"] == "box" and i.get("tone") == "done" and n[0] in "ao"]
        shown = [int(i["text"]) for i in sorted(cells, key=lambda i: i["x"])]
        assert shown == sorted(values), (sort, values)


@pytest.mark.parametrize(
    ("question", "wanted"),
    [
        ("binary search for 23 in 2 5 8 12 16 23 38 56 72 91", "Looks here: 3"),
        ("linear search for 4 in 1 2 3", "Looks here: 3"),
        ("dijkstra", "To F: 13"),
        ("kruskal", "Total cost: 13"),
        ("prim's algorithm", "Total cost: 13"),
        ("max flow", "Biggest flow: 15"),
        ("dfs", "Order: A B C D E F"),
        ("bfs from D", "Order: D B C E F A"),
        ("topological sort", "Order: A B C D E F"),
        ("knapsack weights 1 3 4 5 values 1 4 5 7 capacity 7", "Best value: 9"),
        ("lcs", "Longest: ONE"),
        ("edit distance between SUNDAY and SATURDAY", "Distance: 3"),
        ("coin change with coins 1 3 4 for amount 6", "Fewest coins: 2"),
        ("tower of hanoi with 4", "Moves: 15"),
        ("kadane -2 1 -3 4 -1 2 1 -5 4", "Biggest sum: 6"),
        ("evaluate postfix 5 1 2 + 4 * + 3 -", "Result: 14"),
        ("infix to postfix a+b*c", "Postfix: A B C * +"),
        ("fcfs burst times 5 3 8 2 arrival times 0 1 2 3", "Average waiting time: 5.75"),
        ("sjf burst times 6 8 7 3", "Average waiting time: 7"),
        ("round robin with quantum 2 burst times 5 3 1", "Average waiting time: 4.33"),
        ("srtf burst times 8 4 9 5 arrival times 0 1 2 3", "Average waiting time: 6.5"),
        ("fifo page replacement 1 2 3 4 1 2 5 1 2 3 4 5 with 3 frames", "Page faults: 9"),
        ("fifo page replacement 1 2 3 4 1 2 5 1 2 3 4 5 with 4 frames", "Page faults: 10"),
        ("lru page replacement 1 2 3 4 1 2 5 1 2 3 4 5 with 3 frames", "Page faults: 10"),
        ("optimal page replacement 1 2 3 4 1 2 5 1 2 3 4 5 with 3 frames", "Page faults: 7"),
        ("fcfs disk scheduling 98 183 37 122 14 124 65 67 head 53", "Tracks moved: 640"),
        ("sstf 98 183 37 122 14 124 65 67 head 53", "Tracks moved: 236"),
        ("look disk scheduling", "Tracks moved: 299"),
        ("banker's algorithm", "Safe order: P1 P3 P0 P2 P4"),
        ("crc", "Rest: 1110"),
        ("decimal 156 to binary", "Binary: 10011100"),
        ("binary to decimal 11010", "Decimal: 26"),
        ("subnetting 10.0.5.130/25", "Network: 10.0.5.128/25"),
        ("ieee 754 of 0.15625", "Hex: 0x3E200000"),
        ("gcd of 1071 and 462", "GCD: 21"),
        ("prime factorization of 84", "84: 2^2 · 3 · 7"),
        ("sieve of eratosthenes up to 30", "Primes: 10"),
        ("multiply 123 by 45", "Result: 123 · 45 = 5535"),
        ("divide 1000 by 7", "Rest: 6"),
        ("solve x^2 - 5x + 6 = 0", "Solutions: 2 and 3"),
        ("solve 3x + 4 = 19", "x: 5"),
        ("solve the system of equations 2x + y = 5, x - 3y = -8", "y: 3"),
        ("determinant [[1,2,3],[4,5,6],[7,8,10]]", "Determinant: -3"),
        ("mean median mode 4 8 6 5 3 8 15", "Median: 6"),
        ("15% of 240", "15 % of 240: 36"),
        ("1/2 + 1/3", "Result: 5/6"),
        ("compound interest 1000 at 10% for 2 years", "Simple: 1,300"),
        ("projectile motion at 20 m/s angle 45", "Distance: 40.77 m"),
        ("pendulum length 1", "One swing: 2.01 s"),
        ("ohm's law 12 volts", "Current: I = V : R"),
        ("newton raphson method x^2 - 2", "Found: 1.41"),
        ("punnett square Aa x aa", "Purple: 2 of 4"),
        ("caesar cipher ABC", "Secret: DEF"),
    ],
)
def test_results_are_right(question: str, wanted: str) -> None:
    animation = exact(question)
    assert animation, question
    assert wanted in _facts(animation), _facts(animation)
    assert problems(animation) == []


def test_chemistry_and_formulas() -> None:
    assert balance(["Fe", "O2"], ["Fe2O3"]) == [4, 3, 2] and balance(["C3H8", "O2"], ["CO2", "H2O"]) == [1, 5, 3, 4]
    assert shells(11) == (2, 8, 1) and shells(26) == (2, 8, 14, 2) and all(sum(shells(n)) == n for n in range(1, 31))
    from harnass.engine.animation_methods.curves import read_formula

    f = read_formula("2x^2 - 3sin(x)")
    assert f and abs(f(0)) < 1e-9 and read_formula("__import__('os')") is None and read_formula("x.real") is None
    assert "1.41421" in _said(exact("newton's method") or Animation(title=""))


def test_two_methods_are_compared_with_the_same_numbers() -> None:
    animation = exact("bubble sort vs merge sort 5 1 4 2 8")
    assert animation and animation.title == "Bubble sort and Merge sort"
    assert animation.steps[-1].title == "Side by side" and "Comparisons here: " in animation.steps[-1].say
    pictures = _pictures(animation)
    assert problems(animation) == [] and len(animation.steps) <= 50
    # Nothing of the first method is left in the second one, and nothing of both in the table
    assert all(name.startswith("vs") for name in pictures[-1])


@pytest.mark.parametrize(
    ("question", "names"),
    [
        ("how does a stack work", ["Stack"]),
        ("difference between stack and queue", ["Stack", "Queue"]),
        ("explain lru cache", ["LRU cache"]),
        ("lru page replacement", ["LRU page replacement"]),
        ("binary search tree traversal", ["Binary search tree"]),
        ("priority queue", ["Heap"]),
        ("tcp 3 way handshake", ["TCP three-way handshake"]),
        ("how does upi work", ["UPI payment"]),
        ("why did rome fall", []),
    ],
)
def test_the_longest_name_counts(question: str, names: list[str]) -> None:
    assert [m.name for m in methods_in(question)] == names


@pytest.mark.parametrize(
    "question",
    [
        "how did the invention of the stack change computer architecture in the sixties",
        "write a poem about my heart and the ocean at night",
        "how did kafka and his novels change european literature in the last century",
        "which waves of immigration changed new york in the last century",
    ],
)
def test_a_question_about_more_goes_to_the_model(question: str) -> None:
    assert exact(question) is None and len(left_over(question, methods_in(question))) > 1


# ---- Pictures that a model fills


@pytest.mark.parametrize("kind", ANSWERS)
def test_every_kind_of_picture_can_be_filled(kind: str) -> None:
    question, answer = ANSWERS[kind]
    data = kinds.read(kind, f"Here it is:\n{json.dumps(answer)}")
    assert data
    animation = kinds.picture(kind, data)
    assert problems(animation) == [] and len(animation.steps) >= 4
    assert kinds.kind_for(question) in (kind, "")
    # Rubbish gives nothing, and never an error
    for rubbish in ("", "{}", "[1, 2]", '{"title": "x"}', json.dumps({k: None for k in answer}), json.dumps({k: ["a", 1, {}] for k in answer})):
        assert kinds.read(kind, rubbish) is None


@pytest.mark.parametrize("kind", ANSWERS)
def test_long_and_strange_words_still_fit(kind: str) -> None:
    """What a small model writes is often too long. Nothing may run out of its box."""

    def longer(value: Any, key: str = "") -> Any:
        if isinstance(value, dict):
            return {k: longer(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [longer(v, key) for v in value]
        if not isinstance(value, str) or key in ("picture", "from", "to", "under", "begin", "lines"):
            return value
        end = "." if key in ("say", "result", "intro") else ""
        return f"{value} and Donaudampfschifffahrtsgesellschaft of the whole wide world{end}"

    data = kinds.read(kind, json.dumps(longer(ANSWERS[kind][1])))
    assert data and problems(kinds.picture(kind, data)) == []


def test_wrong_sums_are_found() -> None:
    assert kinds.wrong_sums("3 · 4 = 13") == [("3 · 4 = 13", "12")]
    assert kinds.wrong_sums("12 + 5 * 2 = 34") == [("12 + 5 * 2 = 34", "22")]
    for fine in ("2x + 3 = 11", "F = 10 * 9.81 = 98.1 N", "10 / 3 = 3.33", "20 - 5 = 15 = 3 * 5", "1,000 * 1.1 = 1,100", "a² + b² = c²", "5! = 120"):
        assert kinds.wrong_sums(fine) == [], fine


def test_any_text_becomes_cards() -> None:
    cards = kinds.cards_from("First you mix flour and water. Then the dough rests for an hour. At last you bake it.")
    assert cards and len(cards.steps) == 3 and problems(cards) == []
    assert kinds.cards_from("no") is None


# ---- Programs, line by line


PROGRAMS = [
    "total = 0\nfor i in range(1, 6):\n    total += i\nprint('sum', total)",
    "def fact(n):\n    if n <= 1:\n        return 1\n    return n * fact(n - 1)\nprint(fact(5))",
    "a = [5, 2, 9, 1]\nfor i in range(len(a)):\n    for j in range(len(a) - 1 - i):\n        if a[j] > a[j + 1]:\n            a[j], a[j + 1] = a[j + 1], a[j]\nprint(a)",
    "n = 12\nwhile n != 1:\n    n = n // 2 if n % 2 == 0 else 3 * n + 1\n    if n > 50:\n        break\nelse_done = True\nprint(n, else_done)",
    "word = 'level'\nprint(word == word[::-1])\ncount = {}\nfor c in word:\n    count[c] = count.get(c, 0) + 1\nprint(count)",
    "x = [n * n for n in range(6) if n % 2]\nprint(x, sum(x), max(x))\nprint(f'{sum(x) / len(x):.2f}|{x!r:>12}')",
    "a, b = 0, 1\nfor _ in range(8):\n    print(a, end=' ')\n    a, b = b, a + b\nprint('end')",
    "stack = []\nfor c in '([)]':\n    if c in '([':\n        stack.append(c)\n    elif not stack or '(['.index(stack.pop()) != ')]'.index(c):\n        print('bad', c)\nprint(len(stack))",
    "base = 3\ndef power(n, times=2):\n    result = base\n    for _ in range(times - 1):\n        result *= n\n    return result\nprint(power(4), power(2, 5))",
]


@pytest.mark.parametrize("source", PROGRAMS)
def test_a_program_does_the_same_as_in_python(source: str, capsys: pytest.CaptureFixture[str]) -> None:
    exec(compile(source, "test", "exec"), {})  # the programs above
    assert "\n".join(walk(source)[-1].output) == capsys.readouterr().out.rstrip("\n")
    animation = kinds.walked(source)
    assert animation and problems(animation) == []


@pytest.mark.parametrize(
    "source",
    [
        "import os\nos.remove('x')", "print(open('/etc/passwd').read())", "x = ().__class__\nprint(x)", "x = 1\nwhile True:\n    x += 1",
        "a = 'x' * 10 ** 9\nprint(a)", "n = 9 ** 9 ** 9\nprint(n)", "def f():\n    return f()\nf()", "a = [1]\nprint(sorted(a, key=len))",
        "for i in [1]:\n    pass\nelse:\n    print(1)", "print(eval('1'))\nx = 1", "int main() {\n  return 0;\n}",
    ],
)  # fmt: skip
def test_nothing_else_is_ever_run(source: str) -> None:
    with pytest.raises(CannotRun):
        walk(source)
    assert kinds.walked(source) is None


def test_a_program_is_found_in_a_message() -> None:
    assert kinds.code_in("animate this:\n```python\nx = 1\nprint(x)\n```") == "x = 1\nprint(x)"
    assert kinds.code_in("animate this code\nfor i in range(3):\n    print(i)") == "for i in range(3):\n    print(i)"
    assert kinds.code_in("how does photosynthesis work") == ""


def test_every_topic_gets_a_picture_that_fits() -> None:
    """435 questions from all subjects. New ones were right in 92 of 100 cases at first sight."""
    from evals.animation_topics import topics

    wrong = []
    for question, methods, fitting in topics():
        drawn = exact(question)
        if methods or drawn:
            found = [m.name for m in methods_in(question)] if drawn else []
            wrong += [question] if found != methods else problems(drawn) if drawn else []
        elif (kinds.kind_for(question) or "-") not in fitting:
            wrong.append(question)
    assert wrong == []
