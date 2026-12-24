"""Solve: two ways, the app calculates and compares, and says when it is not settled."""

from collections.abc import Callable
from typing import Any

import pytest

from harnass.engine import research_checks as checks
from harnass.engine.calculator import CalcError, calculate
from tests.fakes.jobs import SILENT
from tests.fakes.research import FakeWeb, ResearchModel, ResearchServer, quoting
from tests.test_research import _report, _run, _stopped_at, serve  # noqa: F401

PROBLEM = "A train travels 150 km in 2.5 hours. How long does it take for 240 km at the same speed?"
READ = {
    "given": [{"name": "distance", "value": "150", "unit": "km"}, {"name": "made up", "value": "99", "unit": ""}],
    "wanted": "the time",
    "unit": "hours",
    "needs": [],
}


def steps(*calcs: str, answer: str = "") -> dict[str, Any]:
    return {"steps": [{"say": "A step.", "calc": c} for c in calcs], "answer": answer}


def solver(*works: Any, **changed: Any) -> ResearchModel:
    answers = {
        "problem": READ,
        "ways": [{"ways": ["Speed first.", "Compare the two distances."]}, {"ways": ["Time for each km."]}],
        "work": list(works) or [steps("150/2.5", "240/s1"), steps("240/150", "2.5*s1")],
    }
    return ResearchModel(**{**answers, **changed})


async def test_two_ways_give_the_same_result(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve(solver()) as server:
        research = await _run(server, PROBLEM)
        assert (research["aim"], research["status"], research["note"]) == ("solve", "done", "")
        assert [g["value"] for g in research["problem"]["given"]] == ["150"]  # 99 is not in the question
        assert research["answer"] == "**Result: 4 hours**\n\nTwo ways give the same result."
        first, second = research["parts"]
        assert (first["kind"], first["result"], second["result"]) == ("way", "4", "4")
        assert "`240/60` = **4**" in first["text"]
        assert "## Way 2: Compare the two distances." in await _report(server)
        assert server.web.queries == []


async def test_a_third_way_decides(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve(solver(steps("150*2.5"), steps("240/60"), steps("2.5*240/150"))) as server:
        research = await _run(server, PROBLEM)
        assert [p["result"] for p in research["parts"]] == ["375", "4", "4"]
        assert "Result: 4 hours" in research["answer"]
        assert "Two of 3 ways" in research["answer"]
        # 60 turns units, so it is no number that somebody would have to check
        assert "not checked" not in research["answer"]


async def test_no_two_agree_and_it_says_so(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve(solver(steps("1*150"), steps("2*150"), steps("3*150"))) as server:
        research = await _run(server, PROBLEM)
        assert research["status"] == "done"
        assert research["answer"] == (
            "**Not settled.** The ways give different results (way 1: 150 hours; way 2: 300 hours; way 3: 450 hours)."
        )


async def test_a_calculation_that_cannot_be_read_is_asked_again(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve(solver(steps("150 km / 2.5"), steps("240/60"), steps("2.5*240/150"))) as server:
        research = await _run(server, PROBLEM)
        assert "cannot be read" in server.model.asked("work")[1]
        assert [p["result"] for p in research["parts"]] == ["4", "4"]


async def test_one_way_alone_confirms_nothing(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    broken = steps("import os")
    async with serve(solver(broken, broken, steps("999*2"), broken, broken)) as server:
        research = await _run(server, PROBLEM)
        assert "Only one way could be worked out" in research["answer"]
        assert "not in the question and not from a page: 999 (not checked)" in research["answer"]
        assert [p["status"] for p in research["parts"]] == ["not_found", "done", "not_found"]


async def test_the_same_calculation_twice_is_said(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve(solver(steps("240/60"), steps("240 / 60"))) as server:
        research = await _run(server, PROBLEM)
        assert "did the same calculation" in research["answer"]


async def test_a_constant_is_looked_up_and_cited(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    read = {**READ, "needs": ["How tall is the Eiffel Tower?"]}
    fact = ("The Eiffel Tower is 330 metres tall.", "It is 330 metres tall")
    scripted = solver(
        steps("330*2"),
        steps("330+330"),
        problem=read,
        queries={"queries": ["Eiffel Tower height"]},
        facts=quoting(fact),
        write={"text": "The Eiffel Tower is 330 metres tall [1]."},
    )
    async with serve(scripted) as server:
        research = await _run(server, PROBLEM)
        known, first, _ = research["parts"]
        assert (known["kind"], known["status"], known["way"]) == ("known", "done", "web")
        assert "`330*2` = **660** [1]" in first["text"]
        assert "not checked" not in research["answer"]
        assert [s["n"] for s in research["sources"]] == [1]


@pytest.mark.parametrize("more", [{"web": "never"}, {}])
async def test_without_the_web_a_constant_is_marked(serve: Callable[..., ResearchServer], more: dict) -> None:  # noqa: F811
    web = FakeWeb()
    web.offline = True
    scripted = solver(
        problem={**READ, "needs": ["How fast is sound?"]},
        queries={"queries": ["speed of sound"]},
        knows={"text": "Sound travels about 343 metres each second."},
    )
    async with serve(scripted, web) as server:
        research = await _run(server, PROBLEM, **more)
        assert research["parts"][0]["way"] == "knows"
        assert "not checked by the app" in await _report(server)


@pytest.mark.parametrize("kind", ["problem", "ways", "work"])
async def test_stop_and_go_on(serve: Callable[..., ResearchServer], kind: str) -> None:  # noqa: F811
    async with serve(solver()) as server:
        research = await _stopped_at(server, kind, question=PROBLEM)
        assert research["status"] == "paused"
        await server.go_on()
        research = await server.research()
        assert research["status"] == "done"
        assert "Two ways give the same result" in research["answer"]
        assert [p["kind"] for p in research["parts"]] == ["way", "way"]


def test_what_a_question_asks_for() -> None:
    asks = {
        "Calculate 12 squared": "solve",
        PROBLEM: "solve",
        "What is 15% of 80?": "solve",
        "Give me ideas for a project on solar cells": "discover",
        "How tall is the Eiffel Tower?": "find",
        "What changed in Python 3.13?": "find",
        "Which iPhone 15 has 8 GB of memory?": "find",
    }
    assert {q: checks.aim_rule(q) for q in asks} == asks


def test_the_calculator() -> None:
    assert calculate("3.5*12") == 42
    assert calculate("sqrt(s1^2 + 4^2)", {"s1": 3}) == 5
    assert calculate("2^3^2") == 512 and calculate("-2^2") == -4 and calculate("2**3") == 8
    assert calculate("sin(deg(30))") == pytest.approx(0.5)
    assert calculate("1,500 × 2 ÷ 3") == 1000
    for hostile in (
        "9**9**9",
        "(" * 100 + "1" + ")" * 100,
        "-" * 150 + "1",
        "1+" * 150 + "1",
        "9" * 400,
        "1/0",
        "sqrt(-1)",
        "(-8)^(1/3)",
        "__import__('os')",
        "s2+1",
        "exp(10000)",
        "1e999-1e999",
        "2 3",
        "",
    ):
        with pytest.raises(CalcError):
            calculate(hostile)
