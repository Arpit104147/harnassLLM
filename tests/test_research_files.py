"""The user's own files as sources of a research."""

from collections.abc import Callable

from harnass.engine import research_files
from harnass.models import Attachment
from tests.fakes.research import TOWER, ResearchServer
from tests.test_research import HEIGHT, DONE, _report, _run, model, serve  # noqa: F401


async def _upload(server: ResearchServer, name: str, text: str) -> str:
    answer = await server.http.post(
        f"/sessions/{server.id}/attachments", params={"name": name}, content=text.encode()
    )
    return answer.json()["id"]


async def test_the_files_answer_and_the_web_is_not_asked(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve() as server:
        ids = [
            await _upload(server, "tower.md", TOWER),
            await _upload(server, "bread.md", "Bread is baked from flour and water."),
        ]
        research = await _run(server, "Tell me about the Eiffel Tower.", files=ids, web="never")
        assert research["status"] == "done"
        assert {p["way"] for p in research["parts"]} == {"files"}
        [source] = research["sources"]
        assert (source["kind"], source["title"]) == ("file", "tower.md")
        assert source["site"].startswith("lines ")
        assert server.web.queries == [] == server.web.fetched
        report = await _report(server)
        assert f"1. tower.md, {source['site']}" in report
        assert "- tower.md: used\n- bread.md: nothing found" in report


async def test_with_web_never_a_part_the_files_do_not_answer_stays_empty(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve() as server:
        ids = [await _upload(server, "bread.md", "Bread is baked from flour and water.")]
        research = await _run(server, "Tell me about the Eiffel Tower.", files=ids, web="never")
        assert {(p["status"], p["why"]) for p in research["parts"]} == {("not_found", "Not in your files")}
        assert server.model.asked("facts") == [] == server.model.asked("knows")


async def test_the_web_is_asked_when_the_files_do_not_answer(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve() as server:
        ids = [await _upload(server, "bread.md", "Bread is baked from flour and water.")]
        research = await _run(server, "Tell me about the Eiffel Tower.", files=ids, web="always")
        assert server.web.queries
        assert {s["kind"] for s in research["sources"]} == {"web"}


async def test_a_picture_or_an_unknown_file_is_refused(serve: Callable[..., ResearchServer]) -> None:  # noqa: F811
    async with serve() as server:
        picture = await server.http.post(
            f"/sessions/{server.id}/attachments", params={"name": "a.png"}, content=b"\x89PNG\r\n\x1a\n1234"
        )
        assert (await server.start("What is it?", files=[picture.json()["id"]])).status_code == 422
        assert (await server.start("What is it?", files=["0" * 12])).status_code == 404


def test_a_file_that_is_gone_is_left_out() -> None:
    gone = Attachment(id="a", name="x.txt", kind="text", mime="", size=0, path="/nowhere/x")
    assert research_files.best([gone], "What is x?") == []
