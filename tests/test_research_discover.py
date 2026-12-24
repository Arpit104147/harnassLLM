"""Discover: gaps from the pages, ideas that are checked, and never the word new."""

from collections.abc import Callable

import pytest

from harnass.engine import research_runner
from harnass.tools.papers import Paper
from tests.fakes.research import FakeWeb, ResearchModel, ResearchServer, quoting
from tests.test_research import _report, _run, _stopped_at, serve  # noqa: F401

QUESTION = "Ideas for a project about solar stills"
PAGE = """# Solar stills

A solar still turns salt water into drinking water with the heat of the sun in a closed box.
Little is known about how solar stills behave with black sand in the basin over many months.
"""
STILL = "A wick of jute cloth raises the water output of solar stills in summer."
ABSTRACT = "We show that a wick of jute cloth raises the water output of solar stills in hot weather."
FIRST = "Put black sand in the basin of a solar still to store heat."


class FakePapers:
    async def search(self, words: str, count: int = 8) -> list[Paper]:
        return [Paper(title="Jute wicks in stills", url="https://example.org/jute", abstract=ABSTRACT, year="2020")]


@pytest.fixture(autouse=True)
def papers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(research_runner, "Papers", FakePapers)


def web() -> FakeWeb:
    return FakeWeb({"https://en.wikipedia.org/wiki/Solar_still": ("Solar still", PAGE)})


def thinker(**changed: object) -> ResearchModel:
    ideas = [
        {"idea": FIRST, "gap": 1},
        {"idea": FIRST.replace("Put", "Lay"), "gap": 1},  # the same again
        {"idea": STILL, "gap": 1},
        {"idea": "Paint a bicycle blue.", "gap": 1},  # not about the question
        {"idea": "Cool the glass of a solar still with a fan.", "gap": 9},  # no such gap
    ]
    answers = {
        "answer": "I don't know",
        "queries": {"queries": ["solar still"]},
        "facts": quoting(("A solar still turns salt water into drinking water.", "A solar still turns salt water")),
        "write": {"text": "A solar still turns salt water into drinking water."},
        "split": {"parts": ["What is a solar still?"]},
        "gaps": {"gaps": []},
        "ideas": {"ideas": ideas},
        "closest": lambda request: (
            {"verdict": "same", "result": 1, "quote": "wick of jute cloth raises the water output"}
            if "Idea: A wick" in request.messages[-1]["content"]
            else {"verdict": "different", "result": 1, "quote": ""}
        ),
        "judge": {"for": "Sand is cheap.", "against": "It may cool fast.", "do": "Build two stills.",
                  "measure": "Water per day.", "wrong_if": "Both give the same."},
    }
    return ResearchModel(**{**answers, **changed})


async def test_ideas_are_checked_and_never_called_new(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve(thinker(), web()) as server:
        research = await _run(server, QUESTION)
        assert research["aim"] == "discover"
        assert "black sand" in research["gaps"][0]["text"]
        ideas = [p for p in research["parts"] if p["kind"] == "idea"]
        assert [(p["question"], p["result"]) for p in ideas] == [(FIRST, "Nothing found"), (STILL, "Already done")]
        assert "Searched for: " in ideas[0]["text"] and "First test: Build two stills." in ideas[0]["text"]
        assert "First test" not in ideas[1]["text"]
        paper = next(s for s in research["sources"] if s["kind"] == "paper")
        assert f"**Already done [{paper['n']}]" in ideas[1]["text"]
        assert research["answer"].startswith("**2 ideas. 1 of them exists already.**")
        report = await _report(server)
        assert "## Idea: " in report and "Jute wicks" in report
        assert " new" not in report.lower()


async def test_a_quote_that_is_not_there_counts_for_nothing(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    lie = {"verdict": "same", "result": 1, "quote": "these words are not in any result at all"}
    async with serve(thinker(closest=lie), web()) as server:
        research = await _run(server, QUESTION)
        assert {p["result"] for p in research["parts"] if p["kind"] == "idea"} == {"Not checked"}


async def test_without_the_web_no_ideas_are_made_up(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve(thinker(knows={"text": "A solar still cleans water."}), web()) as server:
        research = await _run(server, QUESTION, web="never")
        assert not [p for p in research["parts"] if p["kind"] == "idea"]
        assert "only looked for with the web" in research["note"]
        assert server.web.queries == [] and server.model.asked("ideas") == []


async def test_stop_and_continue_in_the_middle(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve(thinker(), web()) as server:
        stopped = await _stopped_at(server, "judge", question=QUESTION)
        assert stopped["status"] == "paused" and stopped["gaps"]
        server.model.answers["judge"] = thinker().answers["judge"]
        await server.go_on()
        research = await server.research()
        assert research["status"] == "done"
        assert [p["result"] for p in research["parts"] if p["kind"] == "idea"] == ["Nothing found", "Already done"]
        assert len(server.model.asked("ideas")) == 1


async def test_the_report_ends_with_what_is_open_and_what_to_ask(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve(thinker(), web()) as server:
        research = await _run(server, QUESTION)
        assert "## Still open" in await _report(server)
        assert research["next"][0] == f"What speaks against this idea: {FIRST.rstrip('.')}?"
        assert research["next"][1].startswith("What is known about this open point: ")


async def test_the_report_ends_with_what_is_open_and_what_to_ask(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve(thinker(), web()) as server:
        research = await _run(server, QUESTION)
        assert "## Still open" in await _report(server)
        assert research["next"][0] == f"What speaks against this idea: {FIRST.rstrip('.')}?"
        assert research["next"][1].startswith("What is known about this open point: ")
