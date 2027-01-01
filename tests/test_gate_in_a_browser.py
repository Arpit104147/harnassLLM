"""The gate of the app's browser with a browser before it, and nothing beside it: no test here checks a request in the page.

The pages that try to get out are in `fakes/gate_pages.py`, and `test_browser_gate.py` tries the gate itself with bare
sockets. What only a browser can show is that it has no other way: for a WebSocket, a worker or a video call either.
On GitHub that is the app's own Chromium. Here a stand-in asks for the same addresses, which tries the tests themselves.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from harnass.runtime.browser_gate import (
    CHROMIUM_FEATURES_OFF,
    CHROMIUM_FLAGS,
    Gate,
    auth_answer,
    context_options,
    fetch_options,
    file_allowed,
    only_ports,
)
from harnass.runtime.cdp import Connection
from tests.engines import ENGINES, PATIENCE, Page, until
from tests.fakes.gate_pages import TRIES, Site, Trap, file_page, wanted

#: With the secret the browser has to show it, which goes through `Fetch`. Without it nothing listens in the page at all
SECRET = pytest.mark.parametrize("secret", [True, False], ids=["secret", "no_secret"])


@pytest.fixture(params=ENGINES, ids=lambda engine: engine.name)
async def line(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Connection]:
    folder = tmp_path / "profile"
    folder.mkdir()
    off = f"--disable-features={','.join(CHROMIUM_FEATURES_OFF)}"
    connection = await request.param.start(request, folder, *CHROMIUM_FLAGS, off)
    yield connection
    await connection.close()


async def _page(line: Connection, gate: Gate | None, site: Site, *, secret: bool = False) -> Page:
    """A page in a space of its own, whose only way out is this gate."""
    options = context_options(gate) if gate else {}
    space = (await line.send("Target.createBrowserContext", **options))["browserContextId"]
    page = Page(await line.new_tab(space), site.address)
    for part in ("Page", "Runtime"):
        await page.send(f"{part}.enable")
    if gate and secret:

        def answer(name: str, data: dict[str, Any]) -> None:
            if name == "Fetch.authRequired":
                page.soon("Fetch.continueWithAuth", requestId=data["requestId"], authChallengeResponse=auth_answer(gate, data))
            elif name == "Fetch.requestPaused":
                page.soon("Fetch.continueRequest", requestId=data["requestId"])

        page.on_event = answer
        await page.send("Fetch.enable", **fetch_options())
        await page.go(gate.ready_url)
        await asyncio.wait_for(gate.known.wait(), PATIENCE)
    return page


async def _tried(page: Page) -> dict[str, str]:
    """What a page with tries says at its end."""
    await page.becomes("document.title", "done")
    said = await page.value("window.said")
    assert isinstance(said, dict)
    return said


@SECRET
@pytest.mark.parametrize("path", TRIES)
async def test_no_page_gets_past_it(line: Connection, path: str, secret: bool) -> None:
    async with Trap() as trap, Site(trap.port) as site, Gate(only_ports(lambda: {site.port}), secret=secret) as gate:
        page = await _page(line, gate, site, secret=secret)
        await page.go(path[1:])
        said = await _tried(page)
        print(path, said, *(refused.line() for refused in gate.refused), sep="\n  ")
        assert "reached" not in said.values()
        assert trap.came == []
        assert wanted(path, trap.port) <= {(refused.host, refused.port, refused.kind) for refused in gate.refused}
        assert any(f"GET {path} " in head for head in site.asked)


@SECRET
async def test_what_is_allowed_works(line: Connection, secret: bool) -> None:
    """A dev server with hot reload: its page, its WebSocket and its events come through."""
    async with Site() as site, Gate(only_ports(lambda: {site.port}), secret=secret) as gate:
        page = await _page(line, gate, site, secret=secret)
        await page.go("page")
        assert await page.value("fetch('/more', { method: 'POST', body: 'x'.repeat(300000) }).then((r) => r.text()).then((t) => t.length)") == 300_000
        await page.value(
            f"window.live = []; window.line = new WebSocket('ws://127.0.0.1:{site.port}/live'); "
            "line.onmessage = (e) => live.push(e.data); line.onclose = () => live.push('closed'); 0"
        )
        await page.becomes("live.join()", "hello")
        site.push("reload")
        await page.becomes("live.join()", "hello,reload")
        await page.value("line.send('thanks')")
        await page.becomes("live.join()", "hello,reload,thanks")
        await page.value("window.news = []; window.feed = new EventSource('/events'); feed.onmessage = (e) => news.push(e.data); 0")
        await page.becomes("news.join()", "first,second")
        assert gate.refused == []


@SECRET
async def test_two_spaces_have_two_gates(line: Connection, secret: bool) -> None:
    async with (
        Site() as one, Site() as two,
        Gate(only_ports(lambda: {one.port}), secret=secret) as first, Gate(only_ports(lambda: {two.port}), secret=secret) as second,
    ):  # fmt: skip
        pages = [await _page(line, first, one, secret=secret), await _page(line, second, two, secret=secret)]
        await asyncio.gather(*(page.go("page") for page in pages))
        for page, other in zip(pages, (two, one), strict=True):
            # A page may read no answer of the gate, so it sees the same as when nobody is there
            asked = f"fetch('{other.address}/neighbour').then((r) => r.status, () => 'kept out')"
            assert await page.value(asked) in ("kept out", 403)
        assert not any("/neighbour" in head for site in (one, two) for head in site.asked)
        assert [(refused.host, refused.port) for refused in first.refused] == [("127.0.0.1", two.port)]
        assert [(refused.host, refused.port) for refused in second.refused] == [("127.0.0.1", one.port)]
        await first.close()  # as when its chat ends
        gone, still = (f"fetch('{site.address}/later').then((r) => r.status, () => 'kept out')" for site in (one, two))
        assert await pages[0].value(gone) in ("kept out", 502)
        assert await pages[1].value(still) == 200
        assert not any("/later" in head for head in one.asked)


async def test_a_space_without_a_gate_goes_nowhere(line: Connection) -> None:
    """As it is after a crash of the part of Chromium that keeps the gate of each space in mind."""
    async with Trap() as trap, Site(trap.port) as site:
        page = await _page(line, None, site)
        for address in (site.address, f"http://localhost:{trap.port}", "http://outside.test/"):
            said = await page.send("Page.navigate", url=address)
            assert said.get("errorText", "").startswith("net::ERR_"), address
        assert site.asked == [] and trap.came == []


async def test_what_is_refused_says_so_to_who_opens_it(line: Connection) -> None:
    """An address that the user or the model opens by hand: the text of the gate is what they see."""
    async with Site() as site, Gate(lambda host, port: False, secret=False) as gate:
        page = await _page(line, gate, site)
        await page.go("page")
        await until(lambda: gate.refused, "the note of the gate")
        assert site.asked == [] and "harnassLLM keeps this page from" in await page.value("document.body.innerText")


async def test_a_page_from_a_file_loads_only_what_is_in_the_project(line: Connection, tmp_path: Path) -> None:
    """A `file:` address never comes to the gate. Here the check in the page decides, by the rule that stands beside the gate."""
    project = tmp_path / "project"
    project.mkdir()
    for file in (project / "own.js", tmp_path / "secret.js"):
        file.write_text("0")
    (project / "index.html").write_text(file_page((project / "own.js").as_uri(), (tmp_path / "secret.js").as_uri()))
    async with Site() as site, Gate(lambda host, port: False, secret=False) as gate:
        page = await _page(line, gate, site)

        def decide(name: str, data: dict[str, Any]) -> None:
            if name == "Fetch.requestPaused":
                if file_allowed(data["request"]["url"], project):
                    page.soon("Fetch.continueRequest", requestId=data["requestId"])
                else:
                    page.soon("Fetch.failRequest", requestId=data["requestId"], errorReason="BlockedByClient")

        page.on_event = decide
        await page.send("Fetch.enable", patterns=[{"urlPattern": "*"}])
        await page.go((project / "index.html").as_uri())
        assert await _tried(page) == {"own": "reached", "script": "kept out", "picture": "kept out"}
        said = await page.send("Page.navigate", url=(tmp_path / "secret.js").as_uri())
        assert said.get("errorText") == "net::ERR_BLOCKED_BY_CLIENT"


async def test_the_secret_stays_with_the_gate(line: Connection) -> None:
    """Neither a page nor a WebSocket carries it on to the server."""
    async with Site() as site, Gate(only_ports(lambda: {site.port})) as gate:
        page = await _page(line, gate, site, secret=True)
        await page.go("page")
        await page.value(f"window.live = []; window.line = new WebSocket('ws://127.0.0.1:{site.port}/live'); line.onmessage = (e) => live.push(e.data); 0")
        await page.becomes("live.join()", "hello")
        assert [head.split(" ", 2)[1] for head in site.asked if "favicon" not in head] == ["/page", "/live"]
        assert gate.credentials[1] and not any("proxy-auth" in head.lower() or gate.credentials[1] in head for head in site.asked)
