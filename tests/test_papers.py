"""The services for papers, answered by a stand-in: no test talks to the internet."""

from __future__ import annotations

import json

import httpx
import pytest

from harnass.tools.papers import Paper, Papers, _without_references
from tests.fakes.pdf import make_pdf
from tests.fakes.research import FakeWeb, ResearchModel, ResearchServer

OPENALEX = {
    "results": [
        {
            "id": "https://openalex.org/W1",
            "title": "Sleep and memory in <i>students</i>",
            "publication_year": 2023,
            "doi": "https://doi.org/10.1/SLEEP",
            "authorships": [{"author": {"display_name": "Ann Miller"}}],
            "primary_location": {"source": {"display_name": "Journal of Sleep"}},
            "abstract_inverted_index": {"memory.": [2], "Sleep": [0], "helps": [1]},
            "best_oa_location": {"pdf_url": "https://example.org/sleep.pdf"},
        },
        {"id": "https://openalex.org/W2", "title": "Cooking rice", "publication_year": 2001},
    ]
}
ARXIV = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
 <entry><id>http://arxiv.org/abs/2301.00001v1</id><title>Sleep and
  memory in students</title><summary>About sleep and memory.</summary>
  <published>2023-01-01T00:00:00Z</published><author><name>Ann Miller</name></author></entry>
</feed>"""
EUROPEPMC = {
    "resultList": {
        "result": [
            {
                "source": "MED",
                "id": "7",
                "pmcid": "PMC7",
                "isOpenAccess": "Y",
                "title": "Naps and learning.",
                "pubYear": "2020",
                "abstractText": "<h4>Aim</h4>Sleep and memory were studied.",
                "authorList": {"author": [{"firstName": "Bo", "lastName": "Chen"}]},
                "journalInfo": {"journal": {"title": "Memory"}},
            }
        ]
    }
}
JATS = """<?xml version="1.0"?><!DOCTYPE article PUBLIC "x" "x.dtd"><article><body>
<sec><title>Methods</title><p>We asked 40 students.</p></sec>
<sec><title>Results</title><p>Recall rose by 20 percent.</p></sec></body>
<back><ref-list><ref>Someone 1999</ref></ref-list></back></article>"""


class Services:
    def __init__(self, broken: tuple[str, ...] = ()) -> None:
        self.asked: list[httpx.Request] = []
        self.broken = broken

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        host, path = request.url.host, request.url.path
        if host in self.broken:
            return httpx.Response(503)
        if path.endswith("fullTextXML"):
            return httpx.Response(200, text=JATS)
        if path.endswith("moved.pdf"):
            return httpx.Response(302, headers={"location": "http://127.0.0.1/secret"})
        answers = {"api.openalex.org": json.dumps(OPENALEX), "export.arxiv.org": ARXIV}
        return httpx.Response(200, text=answers.get(host) or json.dumps(EUROPEPMC))


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(Papers, "arxiv_gap", 0.0)


def papers(services: Services) -> Papers:
    return Papers(httpx.MockTransport(services))


async def test_the_same_paper_is_one_and_the_fitting_ones_come_first():
    services = Services()
    found = await papers(services).search("sleep memory students")
    assert [p.title for p in found] == ["Sleep and memory in students", "Naps and learning", "Cooking rice"]
    first = found[0]
    assert (first.doi, first.venue, first.year, first.authors) == ("10.1/sleep", "Journal of Sleep", "2023", ["Ann Miller"])
    assert first.full_text == "https://arxiv.org/pdf/2301.00001v1"
    assert found[1].authors == ["Bo Chen"]
    assert found[1].abstract == "Aim Sleep and memory were studied."
    assert {r.url.scheme for r in services.asked} == {"https"}
    assert {r.headers["user-agent"] for r in services.asked} == {"harnassLLM"}
    assert not any("@" in str(r.url) for r in services.asked)


async def test_one_service_is_enough_and_none_is_an_error():
    some = await papers(Services(("api.openalex.org", "export.arxiv.org"))).search("sleep")
    assert [p.title for p in some] == ["Naps and learning"]
    assert some[0].full_text.endswith("/PMC7/fullTextXML")
    with pytest.raises(OSError):
        await papers(Services(("api.openalex.org", "export.arxiv.org", "www.ebi.ac.uk"))).search("sleep")


async def test_the_whole_text_has_no_references():
    paper = Paper(title="t", url="u", full_text="https://www.ebi.ac.uk/europepmc/webservices/rest/PMC7/fullTextXML")
    assert await papers(Services()).read(paper) == [
        ("Methods", "We asked 40 students."),
        ("Results", "Recall rose by 20 percent."),
    ]
    blocks = [["page 1", "Contents\nReferences\n" + "words " * 200], ["page 2", "The end.\n7. References\n[1] X"]]
    assert _without_references(blocks) == [blocks[0], ["page 2", "The end.\n"]]


@pytest.mark.parametrize(
    "address",
    ["http://example.org/a.pdf", "https://127.0.0.1/a.pdf", "https://example.org/moved.pdf"],
)
async def test_no_private_or_unsafe_address_is_read(address):
    services = Services()
    assert await papers(services).read(Paper(title="t", url="u", full_text=address)) == []
    assert all(r.url.host == "example.org" for r in services.asked)


async def test_entities_are_refused():
    bomb = '<!DOCTYPE a [<!ENTITY x "y">]><article><body><p>&x;</p></body></article>'
    reader = Papers(httpx.MockTransport(lambda r: httpx.Response(200, text=bomb)))
    paper = Paper(title="t", url="u", full_text="https://www.ebi.ac.uk/europepmc/webservices/rest/PMC7/fullTextXML")
    assert await reader.read(paper) == []


async def test_a_free_pdf_is_read_by_pages_without_its_references():
    pdf = make_pdf(["We asked 40 students about their sleep. " * 20, "Recall rose.\nReferences\nSomeone 1999"])
    reader = Papers(httpx.MockTransport(lambda r: httpx.Response(200, content=pdf)))
    found = await reader.read(Paper(title="t", url="u", full_text="https://arxiv.org/pdf/2301.00001"))
    assert found[0][0] == "1" and "Recall rose." in found[-1][1]
    assert "Someone" not in " ".join(text for _, text in found)


class FoundPapers:
    """Papers without any service."""

    def __init__(self, *found: Paper) -> None:
        self.found = list(found)

    async def search(self, words: str, count: int = 8) -> list[Paper]:
        return self.found[:count]

    async def read(self, paper: Paper) -> list[tuple[str, str]]:
        return []


async def test_a_question_of_science_also_reads_papers(tmp_path, monkeypatch):
    abstract = "Sleep and memory were studied in 40 students. Students who slept remembered 20 percent more words."
    web = FakeWeb({})
    web.papers = FoundPapers(
        Paper(title="Sleep and memory", url="https://doi.org/10.1/a", authors=["Ann Miller"], year="2023",
              abstract=abstract, doi="10.1/a"),
        Paper(title="Cooking rice", url="https://doi.org/10.1/b", abstract="How rice is cooked in a pot at home."),
    )
    fact = {"fact": "Students who slept remembered 20 percent more words.", "passage": 1,
            "quote": "Students who slept remembered 20 percent more words."}
    model = ResearchModel(
        split={"parts": ["Does sleep help the memory of students?"]},
        queries={"queries": []},
        facts={"facts": [fact]},
        write={"text": "Students who slept remembered 20 percent more words [1]."},
    )
    async with ResearchServer(tmp_path, model, web) as server:
        await server.new_session()
        await server.start("Does sleep help the memory of students?", web="always")
        research = await server.research()
    assert [s["url"] for s in research["sources"]] == ["https://doi.org/10.1/a"]
    assert (research["sources"][0]["kind"], research["sources"][0]["authors"]) == ("paper", ["Ann Miller"])
