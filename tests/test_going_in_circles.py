"""A model that tries the same few ways in turn, or guesses at one line, is told what has failed already."""

import time

import pytest

from harnass.engine.attempts import GUESSES, MOST_ROUNDS, Attempts, _kind
from harnass.error_lines import error_in
from harnass.models import ToolCall, ToolExecutionResult
from tests.fakes.project import Project
from tests.test_progress import CIRCLE, _ended, _say, project  # noqa: F401

# From a real run: the class that needs the customers has no way to reach them, so every try at this line has to fail
WAYS = {
    "customer = self.by_id.get(order.customer_id)": "AttributeError: 'Order' object has no attribute 'discount_percent'",
    "customer = self.customers.by_id.get(order.customer_id)": "AttributeError: 'Orders' object has no attribute 'customers'",
    "customer = shop.customers.by_id.get(order.customer_id)": "NameError: name 'shop' is not defined",
    "customer = self.shop.customers.by_id.get(order.customer_id)": "AttributeError: 'Orders' object has no attribute 'shop'",
}
CHECK = 'cd /work/shop && python -c "\nfrom shop.shop import Shop\nprint(Shop())"'


def diff(*lines: str) -> str:
    return "--- a/orders.py\n+++ b/orders.py\n@@ -1 +1 @@\n-old\n" + "\n".join(f"+    {line}" for line in lines)


def trace(error: str, line: int = 42) -> str:
    return f'Traceback (most recent call last):\n  File "/work/shop/orders.py", line {line}, in create_invoice\n    customer = x\n{error}'


def work(attempts: Attempts, *steps: tuple[str, str], command: str = CHECK) -> list[str]:
    """Write a line and run the check, again and again. Returns what the model is told each time."""
    said = []
    for n, (line, error) in enumerate(steps):
        attempts.changed("orders.py", diff(line))
        said.append(attempts.failed(command, trace(error, 40 + n)))
    return said


def test_the_circle_of_a_real_run_is_noticed() -> None:
    attempts, ways = Attempts(), list(WAYS.items())
    said = work(attempts, *ways)
    assert [bool(s) for s in said] == [False, False, True, False]
    assert "changed this line 3 times" in said[2] and not attempts.hopeless
    again = work(attempts, ways[0], ways[1], ways[3])
    for told in again:
        assert "round in circles" in told and "Do not try any of them again" in told
        assert all(f"- `{line}`: {error}" in told for line, error in ways)
        assert told.count("\n- ") == len(ways)  # each way once, however often it was tried
    assert attempts.rounds == MOST_ROUNDS and not attempts.hopeless
    assert work(attempts, ways[0])[0] and attempts.hopeless


def test_who_gets_further_is_left_alone() -> None:
    attempts = Attempts()
    said = work(
        attempts,
        ("import csv", "NameError: name 'csv' is not defined"),
        ("def export(self):", "AttributeError: 'Shop' object has no attribute 'export'"),
        ("total = sum(row.price for row in rows)", "TypeError: unsupported operand type(s) for +: 'int' and 'str'"),
        ("writer.writerow([number, name])", "KeyError: 'name'"),
        ("rows = sorted(rows)", "ValueError: too many values to unpack (expected 2)"),
    )
    assert not any(said) and attempts.rounds == 0


def test_a_way_out_ends_the_counting() -> None:
    attempts, ways = Attempts(), list(WAYS.items())
    work(attempts, *ways, ways[0], ways[1])
    assert attempts.rounds == 2
    assert work(attempts, ("def __init__(self, catalog, customers):", "TypeError: Orders.__init__() missing 1 required positional argument"))[0] == ""
    assert attempts.rounds == 0


def test_two_checks_with_an_open_mistake_each_are_no_circle() -> None:
    attempts = Attempts()
    for n in range(4):
        for command, error in (("npm run lint", "error: 'total' is never used"), ("npm test", "TypeError: total is not a function")):
            attempts.changed("cart.js", diff(f"const line{n} = {n};"))
            assert attempts.failed(command, error) == ""


def test_the_same_error_again_or_no_change_is_no_circle() -> None:
    attempts, [(line, error), (other, second), *_] = Attempts(), list(WAYS.items())
    assert not any(work(attempts, (line, error), ("total = 1", error), (other, second)))
    assert [attempts.failed(CHECK, trace(e)) for e in (error, second, error)] == ["", "", ""]  # nothing was written in between
    assert attempts.failed(CHECK, "2 failed, 5 passed") == ""  # which mistake it was is not known


def test_back_to_the_beginning() -> None:
    attempts = Attempts()
    assert attempts.failed("pytest -q", "FAILED tests/test_cart.py::test_total - assert 5 == 7") == ""
    attempts.changed("cart.py", diff("self.total = price"))
    assert attempts.failed("pytest -q", "FAILED tests/test_cart.py::test_count - assert 0 == 2") == ""
    attempts.changed("cart.py", diff(*[f"line_{n} = {n}" for n in range(20)]))
    told = attempts.failed("pytest -q", "FAILED tests/test_cart.py::test_total - assert 5 == 7")
    assert "- as it was at the beginning: assert 5 == 7" in told
    assert "- `self.total = price`: assert 0 == 2" in told and "- a larger change in `cart.py`: assert 5 == 7" in told


@pytest.mark.parametrize(
    ("output", "error"),
    [
        (trace("KeyError: 'name'"), "KeyError: 'name'"),
        ("node:internal/x:1\nTypeError: a is not a function\n    at main.js:3:5\n\nNode.js v24", "TypeError: a is not a function"),
        ("E       assert 3 == 4\nE        +  where 3 = total()\n1 failed in 0.04s", "assert 3 == 4"),
        ("src/a.ts(3,5): error TS2304: Cannot find name 'x'.", "Cannot find name 'x'."),
        ("error[E0425]: cannot find value `x` in this scope", "cannot find value `x` in this scope"),
        ("main.c:4:9: error: 'x' undeclared", "'x' undeclared"),
        ("./main.go:7:2: undefined: total", "undefined: total"),
        ("make: *** [all] Error 1", ""),
        ("", ""),
    ],
)
def test_the_core_of_an_error(output: str, error: str) -> None:
    assert error_in(output) == error


def test_a_huge_output_does_not_hold_up_the_work() -> None:
    start = time.perf_counter()
    assert error_in("error " + "1" * 200_000) == "" and error_in("no mistake here\n" * 50_000) == ""
    assert time.perf_counter() - start < 1


def test_what_a_command_wrote_does_not_hide_the_edit() -> None:
    attempts = Attempts()
    for line, error in list(WAYS.items())[:3]:
        attempts.changed("orders.py", diff(line))
        attempts.changed("report.txt", "")
        told = attempts.failed(CHECK, trace(error))
    assert told.count("- `customer = ") == 3 and "larger change" not in told


def test_the_kind_of_a_command() -> None:
    assert _kind(CHECK) == _kind("python -c 'print(1)'") == "python -c"
    assert _kind("cd a && cd b; python -m pytest tests/ -v") == "python -m pytest"
    assert _kind("npm run lint") != _kind("npm test")


async def test_a_whole_message_ends_before_it_burns_all_steps(project: Project) -> None:
    """With the real edit tool, so the lines come from a real diff."""
    tried = list(WAYS.items()) * 5
    before = "customer = None"
    project.write("orders.py", f"class Orders:\n    def create_invoice(self, order):\n        {before}\n        return customer.discount_percent\n")
    steps: list[tuple] = [("read", {"path": "orders.py"})]
    for line, _ in tried:
        steps += [("edit", {"path": "orders.py", "old": before, "new": line}), ("run", {"command": CHECK})]
        before = line
    errors = iter(error for _, error in tried)

    async def run(call: ToolCall) -> ToolExecutionResult:
        return ToolExecutionResult(tool_call_id=call.id, tool_name="run", ok=False, output=trace(next(errors)), error="Command exited with code 1")

    project.loop.tool_handlers["run"] = run
    project.cfg.help_when_stuck = False  # how it goes on otherwise, see test_stuck.py
    _, events = await _say(project, *steps)
    results = [f"{m.content}\n{m.skill_note}" for m in await project.store.get_active_messages(project.session.id) if m.name == "run"]
    told = [n for n, text in enumerate(results, 1) if "Do not try any of them again" in text]
    assert told == [GUESSES, 5, 6, 7, 8] and all(f"- `{line}`: {error}" in results[-1] for line, error in WAYS.items())
    assert (await _ended(project, events))[:2] == ("circling", CIRCLE)
