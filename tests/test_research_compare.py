"""Compare papers, with a scripted model and papers without any service."""

from __future__ import annotations

from harnass.tools.papers import Paper
from tests.fakes.research import FakeWeb, ResearchModel, ResearchServer
from tests.test_papers import FoundPapers

QUESTION = "Compare studies on sleep and memory"


def _paper(n: int, percent: int) -> Paper:
    return Paper(
        title=f"Sleep and memory {n}",
        url=f"https://doi.org/10.1/{n}",
        year=str(2019 + n),
        abstract=f"We studied sleep and memory in students. Recall of words rose by {percent} percent after sleep.",
    )


class Whole(FoundPapers):
    async def read(self, paper: Paper) -> list[tuple[str, str]]:
        return [("Methods", "We tested 40 students twice.")] if paper.url.endswith("/1") else []


def _form(request) -> dict:
    text = request.messages[-1]["content"]
    percent = 20 if "20 percent" in text else 35
    quote = f"Recall of words rose by {percent} percent after sleep."
    empty = {"said": "not said", "quote": ""}
    return {
        "asked": empty,
        "how": {"said": "They did a brain scan.", "quote": "we scanned every brain twice"},
        "on": {"said": "They tested 40 students.", "quote": "We tested 40 students twice."},
        "result": {"said": quote, "quote": quote},
        "limits": empty,
    }


async def test_papers_become_one_table_with_checked_fields(tmp_path):
    web = FakeWeb({})
    web.papers = Whole(_paper(1, 20), _paper(2, 35), Paper(title="Rice", url="https://doi.org/10.1/r", abstract="Rice."))

    def answer(request):
        if "Fill in a form" in request.messages[-1]["content"]:
            return _form(request)
        return {"text": "Both found that recall of words rose after sleep [1][2]. It cured 99 diseases [1]."}

    model = ResearchModel(queries={"queries": []}, chat=answer)
    async with ResearchServer(tmp_path, model, web) as server:
        await server.new_session()
        await server.start(QUESTION, aim="compare")
        research = await server.research()
        [report] = [m for m in await server.messages() if m.get("name") == "research_report"]
    assert research["status"] == "done", research["note"]
    assert [p["question"] for p in research["parts"]] == ["Sleep and memory 1", "Sleep and memory 2"]
    text = report["content"]
    assert "**2 papers**: 1 read whole, 1 only as an abstract, from 2020 to 2021." in text
    assert "| Sleep and memory 1 (2020) [1] | not said | not said | They tested 40 students. |" in text
    assert "brain scan" not in text and "99 diseases" not in text
    assert "**What they agree on, where they differ:** Both found" in text
    assert "## Sleep and memory" not in text


async def test_no_service_for_papers_is_said(tmp_path):
    class Down(FoundPapers):
        async def search(self, words: str, count: int = 8) -> list[Paper]:
            raise OSError("no")

    web = FakeWeb({})
    web.papers = Down()
    async with ResearchServer(tmp_path, ResearchModel(queries={"queries": []}), web) as server:
        await server.new_session()
        await server.start(QUESTION, aim="compare")
        research = await server.research()
    assert research["note"] == "No service for papers answered, so nothing could be compared."
