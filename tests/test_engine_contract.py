"""What a browser engine has to do for the app. Every engine is asked the same, on the pages of `benchmarks/browser`.

Each test here is one ability, see `engines.py` for what an answer means. On GitHub they run with the app's own Chromium on
Linux, Windows and macOS. Here they run with a stand-in, which tries the tests themselves.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import socket
import struct
import time
from pathlib import Path
from typing import Any

import pytest

from harnass.engine.page_check import _one_colour, _points
from harnass.runtime import cdp
from harnass.runtime.cdp import BrowserError, Tab
from tests import engines
from tests.engines import Engine, Opened, Page, ability, opened, until  # noqa: F401  a fixture

PAGES = engines.ROOT / "benchmarks" / "browser" / "pages"


# ---------------------------------------------------------------------------------------- pages and spaces


@ability
async def test_tabs(opened: Opened) -> None:
    one, two = await opened.page(), await opened.page()
    await asyncio.gather(one.go("pages/text.html"), two.go("pages/form.html"))
    assert [await page.value("document.title") for page in (one, two)] == ["Plain text", "Order tea"]
    await one.send("Page.bringToFront")
    await one.tab.close()
    with pytest.raises(BrowserError, match="the page was closed"):
        await one.value("1")
    assert await two.value("document.title") == "Order tea"


@ability
async def test_spaces(opened: Opened) -> None:
    """Two chats do not see each other's cookies and storage, and one that ends leaves the other alone."""
    spaces = [await opened.space(), await opened.space()]
    pages = [await opened.page(space) for space in spaces]
    for number, page in enumerate(pages):
        await page.go("probes/tools.html")
        await page.value(f"document.cookie = 'who={number}'; localStorage.setItem('who', '{number}'); 0")
    kept = "document.cookie + ' ' + localStorage.getItem('who')"
    assert [await page.value(kept) for page in pages] == ["who=0 0", "who=1 1"]
    await opened.line.send("Target.disposeBrowserContext", browserContextId=spaces[0])
    await until(lambda: pages[0].tab.ended, "the end of the first page")
    assert await pages[1].value(kept) == "who=1 1"
    late = await opened.page(await opened.space())
    await late.go("probes/tools.html")
    assert await late.value(kept) == " null"


@ability
async def test_navigation(opened: Opened) -> None:
    page = await opened.page()
    await page.go("pages/text.html")
    page.heard.clear()
    await page.value('document.querySelector("a").click()')
    await page.hears("Page.loadEventFired")
    assert await page.value("location.href") == f"{page.site}/pages/text-2.html"
    page.heard.clear()
    await page.send("Page.reload", ignoreCache=True)
    await page.hears("Page.loadEventFired")
    assert [ask["path"] for ask in opened.site.asked].count("/pages/text-2.html") == 2
    await page.go("go?to=/pages/form.html")
    assert await page.value("location.href") == f"{page.site}/pages/form.html"
    with socket.socket() as nobody:
        nobody.bind(("127.0.0.1", 0))  # it does not listen, and nobody else gets this port meanwhile
        said = await page.send("Page.navigate", url=f"http://127.0.0.1:{nobody.getsockname()[1]}/")
    assert said.get("errorText") == "net::ERR_CONNECTION_REFUSED"


@ability
async def test_history(opened: Opened) -> None:
    page = await opened.page()
    await page.go("pages/text.html")
    await page.go("pages/text-2.html")
    for step, title in ((-1, "Plain text"), (1, "Second page")):
        history = await page.send("Page.getNavigationHistory")
        assert [entry["url"].rpartition("/")[2] for entry in history["entries"][-2:]] == ["text.html", "text-2.html"]
        await page.send("Page.navigateToHistoryEntry", entryId=history["entries"][history["currentIndex"] + step]["id"])
        await page.becomes("document.title", title)  # no load event, as a page may come back just as it was


@ability
async def test_early_script(opened: Opened) -> None:
    """Code of the app runs in each new page before its own first line. The tool watches the page with it."""
    page = await opened.page()
    await page.send("Page.addScriptToEvaluateOnNewDocument", source="window.early = document.querySelector('h1') === null")
    for place in ("pages/text.html", "pages/form.html"):
        await page.go(place)
        assert await page.value("window.early") is True


@ability
async def test_windows(opened: Opened) -> None:
    """A window that a page opens is closed before it loads anything, or becomes a page of the app, as the app says."""
    page = await opened.page(await opened.space())
    await page.go("probes/tools.html")
    opens = {"expression": "window.open('/pages/text-2.html', '_blank') && 0", "userGesture": True}
    await page.send("Runtime.evaluate", **opens)
    assert await page.value("1 + 1") == 2
    assert "/pages/text-2.html" not in [ask["path"] for ask in opened.site.asked]
    taken: list[Tab] = []

    def take(tab: Tab) -> list[cdp.Call]:
        taken.append(tab)
        return []

    opened.line.on_child = take
    await page.send("Runtime.evaluate", **opens)
    window = (await until(lambda: [tab for tab in taken if tab.kind == "page"], "the window"))[0]
    assert window.opener is page.tab and window.context == page.tab.context
    await (await opened.page(tab=window)).becomes("document.title", "Second page")


@ability
async def test_workers(opened: Opened) -> None:
    """A worker runs, and the app hears of what it asks for before that leaves the browser."""
    page = await opened.page(await opened.space())
    asked: list[str] = []

    def watch(tab: Tab | Page) -> None:
        def hear(name: str, data: dict[str, Any]) -> None:
            if name == "Fetch.requestPaused":
                asked.append(data["request"]["url"].removeprefix(page.site))
                begun.append(asyncio.create_task(tab.send("Fetch.continueRequest", requestId=data["requestId"])))

        tab.on_event = hear

    def take(tab: Tab) -> list[cdp.Call]:
        watch(tab)
        return [("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})]

    begun: list[asyncio.Task[Any]] = []
    opened.line.on_child = take
    watch(page)
    await page.send("Fetch.enable", patterns=[{"urlPattern": "*"}])
    await page.go("probes/tools.html")
    worker = "new Worker('/probes/gate-worker.js?to=/seen/worker')"
    assert await page.value(f"new Promise((done) => {{ {worker}.onmessage = (e) => done(e.data); }})") == "200 basic"
    assert "/seen/worker" in asked and "/seen/worker" in [ask["path"] for ask in opened.site.asked]


# ---------------------------------------------------------------------------------------- what a page says


@ability
async def test_dialogs(opened: Opened) -> None:
    page = await opened.page()
    await page.go("pages/dialogs.html")
    for button, kind, message, answer, said in (
        ("#tell", "alert", "The tea is ready.", {"accept": True}, "Told."),
        ("#ask", "confirm", "Delete the order?", {"accept": True}, "Yes, delete it."),
        ("#ask", "confirm", "Delete the order?", {"accept": False}, "No, keep it."),
        ("#name", "prompt", "What is your name?", {"accept": True, "promptText": "Ada"}, "The name is Ada."),
    ):
        page.heard.clear()
        pressed = asyncio.create_task(page.value(f'document.querySelector("{button}").click()'))  # which waits for the answer
        dialog = await page.hears("Page.javascriptDialogOpening")
        assert (dialog["type"], dialog["message"]) == (kind, message)
        await page.send("Page.handleJavaScriptDialog", **answer)
        await pressed
        assert await page.text("#said") == said


def _line_of(file: str, words: str) -> int:
    """Where these words stand in a page, counted from 0 as the browser does."""
    return next(number for number, line in enumerate((PAGES / file).read_text("utf-8").splitlines()) if words in line)


@ability
async def test_console(opened: Opened) -> None:
    """What a page prints and what it throws, with the place of each."""
    page = await opened.page()
    await page.go("pages/errors.html")
    printed = await page.hears("Runtime.consoleAPICalled", lambda data: data["type"] == "error")
    assert [value["value"] for value in printed["args"]] == ["no price for", "tea"]
    frame = printed["stackTrace"]["callFrames"][0]
    assert (frame["url"], frame["lineNumber"]) == (f"{page.site}/pages/errors.html", _line_of("errors.html", "console.error("))
    await page.hears("Runtime.consoleAPICalled", lambda data: data["type"] == "warning")
    for words, file, line in (
        ("ReferenceError: pricse is not defined", "errors.js", "pricse.tea"),
        ("TypeError: the shop is closed", "errors.html", "throw new TypeError"),
    ):
        thrown = await page.hears("Runtime.exceptionThrown", lambda data, words=words: words in str(data))
        facts = thrown["exceptionDetails"]
        assert facts["exception"]["description"].startswith(words)
        assert (facts["url"], facts["lineNumber"]) == (f"{page.site}/pages/{file}", _line_of(file, line))
    await page.hears("Runtime.exceptionThrown", lambda data: "nobody waited for this" in str(data))


@ability
async def test_requests(opened: Opened) -> None:
    """Each request with its answer, and each one that failed."""
    page = await opened.page()
    await page.send("Network.enable")
    await page.go("pages/errors.html")
    sent = {data["requestId"]: data["request"]["url"] for data in page.events("Network.requestWillBeSent")}
    for file, kind in (("missing.js", "Script"), ("missing.css", "Stylesheet"), ("missing.png", "Image"), ("missing.json", "Fetch")):
        address = f"{page.site}/pages/{file}"
        answer = await page.hears("Network.responseReceived", lambda data, address=address: data["response"]["url"] == address)
        assert (answer["response"]["status"], answer["type"]) == (404, kind)
    failed = await page.hears("Network.loadingFailed", lambda data: "library.invalid" in sent.get(data["requestId"], ""))
    assert failed["errorText"].startswith("net::ERR_") and failed["type"] == "Script" and not failed.get("canceled")


@ability
async def test_interception(opened: Opened) -> None:
    """The app decides about each request before it leaves the browser."""
    page = await opened.page()
    await page.send("Network.enable")
    asked = []

    def decide(name: str, data: dict[str, Any]) -> None:
        if name == "Fetch.requestPaused":
            asked.append(data["request"]["url"].rpartition("/")[2])
            if asked[-1] == "errors.js":
                page.soon("Fetch.failRequest", requestId=data["requestId"], errorReason="BlockedByClient")
            else:
                page.soon("Fetch.continueRequest", requestId=data["requestId"])

    page.on_event = decide
    await page.send("Fetch.enable", patterns=[{"urlPattern": "*"}])
    await page.go("pages/errors.html")
    await until(lambda: {"errors.html", "missing.css", "missing.js", "errors.js", "missing.json"} <= set(asked), "all requests")
    assert "/pages/errors.js" not in [ask["path"] for ask in opened.site.asked]
    await page.hears("Network.loadingFailed", lambda data: data["errorText"] == "net::ERR_BLOCKED_BY_CLIENT")
    assert await page.value("document.title") == "A page with mistakes"  # the script would have changed it
    page.on_event = lambda name, data: None
    said = asyncio.create_task(page.send("Page.navigate", url=f"{page.site}/pages/text.html"))
    held = await page.hears("Fetch.requestPaused", lambda data: data["request"]["url"].endswith("/text.html"))
    await page.send("Fetch.failRequest", requestId=held["requestId"], errorReason="BlockedByClient")
    assert (await said)["errorText"] == "net::ERR_BLOCKED_BY_CLIENT"


@ability
async def test_websocket(opened: Opened) -> None:
    page = await opened.page()
    await page.go(f"pages/socket.html?port={opened.site.port}")
    await page.shows("#said", "openecho: hello")
    await page.click("#send")
    await page.shows("#said", "openecho: helloecho: again")


# ---------------------------------------------------------------------------------------- mouse and keyboard


@ability
async def test_click_and_type(opened: Opened) -> None:
    page = await opened.page()
    await page.go("pages/form.html")
    await page.click("#send")
    assert await page.text("#said") == "Nothing sent yet."  # as the name is missing
    await page.click("#name")
    await page.send("Input.insertText", text="Ada Ünal")
    assert await page.value('document.querySelector("#name").value') == "Ada Ünal"
    await page.click("#gift")
    await page.click("#green")
    await page.click("#send")
    await page.shows("#said", "Order 1: name=Ada Ünal, secret=, count=1, note=, gift=on, kind=green, size=s")


@ability
async def test_keys(opened: Opened) -> None:
    page = await opened.page()
    await page.go("pages/form.html")
    await page.click("#note")
    await page.press("a", "KeyA", 65, "a")
    await page.press("Enter", "Enter", 13, "\r")
    await page.press("ArrowLeft", "ArrowLeft", 37)
    await page.press("b", "KeyB", 66, "b")
    await page.shows("#keys", "a Enter ArrowLeft b")
    assert await page.value('document.querySelector("#note").value') == "ab\n"


@ability
async def test_select(opened: Opened) -> None:
    """As the tool does it: a list of the system cannot be clicked from here."""
    page = await opened.page()
    await page.go("pages/form.html")
    chosen = await page.value(
        '(() => { const list = document.querySelector("#size"); list.value = "l"; '
        'for (const kind of ["input", "change"]) list.dispatchEvent(new Event(kind, { bubbles: true })); return list.selectedOptions[0].textContent; })()'
    )
    assert chosen == "Large"
    await page.click("#name")
    await page.send("Input.insertText", text="Ada")
    await page.press("Enter", "Enter", 13, "\r")  # which sends the form
    await page.shows("#said", "Order 1: name=Ada, secret=, count=1, note=, kind=black, size=l")


@ability
async def test_hover(opened: Opened) -> None:
    page = await opened.page()
    await page.go("pages/menu.html")
    shown = 'getComputedStyle(document.querySelector("#items")).display'
    assert await page.value(shown) == "none"
    await page.point_at("#menu")
    await page.shows("#over", "The pointer came to the menu.")
    await page.becomes(shown, "block")
    await page.click("#cups")
    await page.shows("#said", "Chosen: Cups")


@ability
async def test_drag(opened: Opened) -> None:
    page = await opened.page()
    await page.go("pages/game.html")
    await page.mouse("mouseMoved", 430, 280)
    await page.mouse("mousePressed", 430, 280, button="left", buttons=1, clickCount=1)
    for step in range(1, 6):
        await page.mouse("mouseMoved", 430 + step * 20, 280 - step * 20, button="left", buttons=1)
    await page.mouse("mouseReleased", 530, 180, button="left", clickCount=1)
    await page.becomes("[Math.round(game.box.x), Math.round(game.box.y), game.grip]", [500, 150, None])


@ability
async def test_scroll(opened: Opened) -> None:
    page = await opened.page()
    await page.go("pages/text.html")
    assert await page.value("scrollY") == 0
    await page.mouse("mouseWheel", 300, 300, deltaX=0, deltaY=500)
    await page.becomes("scrollY >= 450", True)


@ability
async def test_files(opened: Opened, tmp_path: Path) -> None:
    file = tmp_path / "cup.txt"
    file.write_text("a blue cup", "utf-8")
    page = await opened.page()
    await page.go("probes/tools.html")
    field = await page.send("Runtime.evaluate", expression='document.querySelector("#file")')
    await page.send("DOM.setFileInputFiles", files=[str(file)], objectId=field["result"]["objectId"])
    await page.shows("#read", "cup.txt: a blue cup")


@ability
async def test_downloads_refused(opened: Opened) -> None:
    space, seen = await opened.space(), []
    opened.line.on_event = lambda session, name, data: seen.append((name, data)) if name.startswith("Browser.download") else None
    await opened.line.send("Browser.setDownloadBehavior", behavior="deny", browserContextId=space, eventsEnabled=True)
    page = await opened.page(space)
    await page.go("probes/tools.html")
    await page.click("#get")
    ends = lambda: [data["state"] for name, data in seen if name == "Browser.downloadProgress" and data["state"] != "inProgress"]
    assert set(await until(ends, "the end of the download")) == {"canceled"}
    assert await page.value("document.title") == "Files and worlds"
    assert [file for file in opened.folder.rglob("*") if "trial" in file.name or file.suffix == ".crdownload"] == []


# ---------------------------------------------------------------------------------------- how it looks


@ability
async def test_layout(opened: Opened) -> None:
    """Styles, sizes, and what lies where."""
    page = await opened.page()
    await page.go("pages/text.html")
    for name, wanted in (("color", "rgb(20, 60, 120)"), ("fontSize", "32px")):
        assert await page.value(f'getComputedStyle(document.querySelector("h1")).{name}') == wanted
    box = await page.box("h1")
    assert box["width"] > 200 and 30 < box["height"] < 80
    x, y = box["x"] + 5, box["y"] + box["height"] / 2
    assert await page.value(f"document.elementFromPoint({x}, {y}).tagName") == "H1"


@ability
async def test_view_size(opened: Opened) -> None:
    """A page can be looked at as on a phone."""
    page = await opened.page()
    await page.go("pages/text.html")
    for width, height, phone in ((400, 700, True), (1000, 600, False)):
        await page.send("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=phone)
        await page.becomes("[innerWidth, innerHeight]", [width, height])
        assert await page.value("matchMedia('(max-width: 480px)').matches") is phone


async def _picture(page: Page, **more: Any) -> bytes:
    picture = base64.b64decode((await page.send("Page.captureScreenshot", format="png", **more))["data"])
    assert picture.startswith(b"\x89PNG")
    return picture


def _size(png: bytes) -> tuple[int, int]:
    return struct.unpack(">II", png[16:24])


def _has(points: list[bytes], *colour: int) -> float:
    """Which part of the points has this colour, or nearly this one: a Mac may mix its colours a little differently."""
    return sum(all(abs(a - b) <= 12 for a, b in zip(point, colour, strict=False)) for point in points) / len(points)


@ability
async def test_picture(opened: Opened) -> None:
    """Of what is in view, and of one part of the page that lies below it."""
    page = await opened.page()
    await page.send("Emulation.setDeviceMetricsOverride", width=800, height=600, deviceScaleFactor=1, mobile=False)
    await page.go("pages/header.html")
    view = await _picture(page)
    points = _points(view)
    assert _size(view) == (800, 600) and len(points) == 800 * 600
    assert _has(points[: 800 * 4], 0x11, 0x22, 0x33) > 0.95  # the bar at the top. A scroll bar may stand beside it
    assert _has(points, 255, 255, 255) > 0.7
    box = await page.box("#two")
    assert box["y"] > 600
    part = await _picture(page, clip={**box, "scale": 1}, captureBeyondViewport=True)
    assert _size(part) == (round(box["width"]), round(box["height"]))
    assert _has(_points(part), 0xEE, 0xEE, 0xFF) > 0.9


async def _moves(page: Page, place: str, frames: str, element: str) -> None:
    """A page that draws: its frames go on, and a picture of its canvas shows something."""
    await page.go(place)
    await page.becomes(f"{frames} > 3", True)
    before = await page.value(frames)
    await page.becomes(f"{frames} > {before + 3}", True)
    box = await page.box(element)
    assert box["width"] >= 640
    assert not _one_colour(await _picture(page, clip={**box, "scale": 1}))


@ability
async def test_canvas(opened: Opened) -> None:
    await _moves(await opened.page(), "pages/game.html", "game.frames", "#board")


@ability
async def test_webgl(opened: Opened) -> None:
    page = await opened.page()
    await _moves(page, "pages/webgl.html", "(window.scene?.frames ?? 0)", "#scene")
    assert await page.text("#said") == "The cubes turn."
    assert await page.value("scene.colours()") > 3


@ability
async def test_live_picture(opened: Opened) -> None:
    """Pictures that come by themselves while a page moves, each after the one before was taken."""
    page = await opened.page()

    def take(name: str, data: dict[str, Any]) -> None:
        if name == "Page.screencastFrame":
            page.soon("Page.screencastFrameAck", sessionId=data["sessionId"])

    page.on_event = take
    await page.go("pages/game.html")
    await page.send("Page.startScreencast", format="jpeg", quality=60, maxWidth=640, maxHeight=400, everyNthFrame=1)
    frames = await until(lambda: len(found := page.events("Page.screencastFrame")) >= 3 and found, "a third picture")
    await page.send("Page.stopScreencast")
    assert all(base64.b64decode(frame["data"]).startswith(b"\xff\xd8\xff") for frame in frames)


# ---------------------------------------------------------------------------------------- looking into a page


@ability
async def test_own_world(opened: Opened) -> None:
    """Code of the app beside that of the page: the same elements, but neither sees the other's names."""
    page = await opened.page()
    await page.go("probes/tools.html")
    frame = (await page.send("Page.getFrameTree"))["frameTree"]["frame"]["id"]
    world = (await page.send("Page.createIsolatedWorld", frameId=frame, worldName="app"))["executionContextId"]

    async def inside(code: str) -> Any:
        return (await page.send("Runtime.evaluate", expression=code, contextId=world, returnByValue=True))["result"].get("value")

    await inside("globalThis.ours = 1; document.body.dataset.seen = 'yes'")
    assert await inside('document.querySelector("h1").textContent') == "Files and worlds"
    assert await inside("typeof window.secret") == "undefined" and await page.value("typeof window.secret") == "string"
    assert await inside("typeof window.ours") == "number" and await page.value("typeof window.ours") == "undefined"
    assert await page.value("document.body.dataset.seen") == "yes"


@ability
async def test_reading_tree(opened: Opened) -> None:
    """The page as a program for blind people reads it."""
    page = await opened.page()
    await page.go("probes/tools.html")
    nodes = (await page.send("Accessibility.getFullAXTree"))["nodes"]
    named = {(node.get("role", {}).get("value"), node.get("name", {}).get("value")) for node in nodes}
    assert {("button", "Start now"), ("heading", "Files and worlds")} <= named


@ability
async def test_pause(opened: Opened) -> None:
    """Stop a page in a loop that never ends, and name the function. That is how the app finds it."""
    page = await opened.page()
    await page.send("Debugger.enable")
    await page.go("pages/hangs.html")
    with pytest.raises(BrowserError, match="no answer to Runtime.evaluate"):
        for _ in range(100):  # the loop begins a moment after the page has loaded
            await page.send("Runtime.evaluate", expression="1", wait=1.5)
            await asyncio.sleep(0.05)
    page.soon("Debugger.pause")
    stopped = await page.hears("Debugger.paused")
    assert stopped["callFrames"][0]["functionName"] == "countForEver"


@ability
async def test_measuring(opened: Opened) -> None:
    """The memory of a page, and who draws it."""
    page = await opened.page()
    await page.go("pages/text.html")
    await page.send("Performance.enable")
    numbers = {metric["name"]: metric["value"] for metric in (await page.send("Performance.getMetrics"))["metrics"]}
    assert numbers["JSHeapUsedSize"] > 10_000
    assert isinstance((await opened.line.send("SystemInfo.getInfo", wait=engines.PATIENCE))["gpu"]["devices"], list)


# ---------------------------------------------------------------------------------------- when it goes wrong


@ability
async def test_crash_of_a_page(opened: Opened) -> None:
    """Whoever waits for the page hears of it at once. The others go on, and the page can be opened anew."""
    page, other = await opened.page(), await opened.page()
    await asyncio.gather(page.go("pages/text.html"), other.go("pages/text.html"))
    waits = asyncio.create_task(page.value("new Promise(() => {})"))
    await page.value("1")
    began = time.monotonic()
    page.soon("Page.crash")
    with pytest.raises(BrowserError, match="the page crashed"):
        await waits
    assert time.monotonic() - began < 10 and page.tab.crashed
    assert await other.value("document.title") == "Plain text"
    page.heard.clear()
    await page.send("Page.navigate", url=f"{page.site}/pages/form.html", wait=engines.PATIENCE)
    await page.becomes("document.title", "Order tea")


@ability
async def test_end_of_the_browser(opened: Opened) -> None:
    """When its process is gone, all waiting ends at once, with words for the user."""
    page = await opened.page()
    await page.go("pages/text.html")
    waits = asyncio.create_task(page.value("new Promise(() => {})"))
    await page.value("1")
    assert opened.line.process is not None
    opened.line.process.kill()
    with pytest.raises(BrowserError, match="the browser (ended with code|closed the connection)"):
        await asyncio.wait_for(waits, 5)
    with pytest.raises(BrowserError, match="the browser (ended with code|closed the connection)"):
        await opened.page()


# ---------------------------------------------------------------------------------------- the verdict itself


class _Line:
    version = {"product": "Nobody/1.0"}


async def _judged(monkeypatch: pytest.MonkeyPatch, engine: Engine, does: Any) -> str:
    """What comes of one shared test with this engine: how it ended, and the word in the list."""
    monkeypatch.setattr(engines, "answers", found := {})

    async def test_hover(opened: Opened) -> None:
        if isinstance(does, Exception):
            raise does

    try:
        await ability(test_hover)(Opened(engine, _Line(), None, Path()))  # type: ignore[arg-type]
        end = "passed"
    except (pytest.skip.Exception, pytest.xfail.Exception) as exc:
        end = type(exc).__name__.lower()
    except (Exception, pytest.fail.Exception):
        end = "failed"
    return f"{end}, {found[engine.name]['can']['hover']}"


async def test_who_says_no_is_told_from_who_is_wrong(monkeypatch: pytest.MonkeyPatch) -> None:
    async def start() -> None: ...

    whole, half = Engine("a", start), Engine("a", start, complete=False)
    known = Engine("a", start, complete=False, wrong={"hover": "it never comes"})
    no, wrong, silent = BrowserError("'Input.x' wasn't found"), AssertionError("none == block"), BrowserError("no answer to Input.x")
    assert [await _judged(monkeypatch, whole, does) for does in (None, no, wrong)] == ["passed, yes", "failed, no", "failed, wrong"]
    assert [await _judged(monkeypatch, half, does) for does in (None, no, wrong, silent)] == [
        "passed, yes", "skipped, no", "failed, wrong", "failed, wrong",
    ]  # fmt: skip
    assert [await _judged(monkeypatch, known, does) for does in (None, no, wrong)] == ["failed, yes", "skipped, no", "xfailed, wrong"]


async def test_the_list_holds_real_engines_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def start() -> None: ...

    monkeypatch.setenv("HARNASS_ENGINE_LIST", str(tmp_path / "list.json"))
    for name in ("stand-in", "chromium"):
        await _judged(monkeypatch, Engine(name, start), None)
    (facts,) = json.loads((tmp_path / "list.json").read_text()).items()
    assert facts[0] == "chromium" and facts[1]["version"] == "Nobody/1.0" and facts[1]["can"] == {"hover": "yes"}


def test_every_ability_has_a_plain_name() -> None:
    names = [name.removeprefix("test_") for name, test in globals().items() if name.startswith("test_") and hasattr(test, "__wrapped__")]
    assert len(names) > 25 and all(re.fullmatch(r"[a-z_]+", name) for name in names)
