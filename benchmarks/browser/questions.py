"""The questions about one engine at a time: start and memory (b), the pipe (c), WebGL (f), single abilities (h), the hard end (i)."""

from __future__ import annotations

import asyncio
import base64
import os
import statistics
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from benchmarks.browser import processes, start, wire
from benchmarks.browser.kit import Kit, show, until
from harnass.engine.page_check import _one_colour
from harnass.runtime.devtools import BrowserError

_THREE_SECONDS = 3.0


def _why(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:1800]


# ---------------------------------------------------------------------------------------- b: start and memory


async def start_and_memory(kit: Kit, name: str) -> dict[str, Any]:
    """How long until the browser answers, cold and warm, and what all its processes take with no, one and two pages."""
    found: dict[str, Any] = {"cold_start": await asyncio.to_thread(_cool_down)}
    times = []
    for _ in range(4):
        async with kit.started(name) as engine:
            began = time.monotonic()
            await engine.tab()
            times.append((engine.ready, engine.ready + time.monotonic() - began))
    found |= {
        "first_start_s": round(times[0][0], 3), "first_start_with_a_page_s": round(times[0][1], 3),
        "next_start_s": round(statistics.median(ready for ready, _ in times[1:]), 3),
        "next_start_with_a_page_s": round(statistics.median(with_page for _, with_page in times[1:]), 3),
    }  # fmt: skip
    found["memory"] = await _memory(kit, name)
    return found


def _cool_down() -> str:
    """Ask the system to forget the files that it keeps in memory, so that the first start is one after switching on."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return "no: on a person's computer the files stay in memory as they are"
    if sys.platform == "win32":
        return "no: Windows offers no such command, so the files may still have been in memory"
    command = ["sudo", "-n", "sh", "-c", "sync; echo 3 > /proc/sys/vm/drop_caches"] if sys.platform != "darwin" else ["sudo", "-n", "purge"]
    with suppress(OSError, TimeoutError):
        if processes.run(command, seconds=60).returncode == 0:
            return "yes: the files were read from the disk again"
    return "no: that needs the administrator, so the files may still have been in memory"


async def _memory(kit: Kit, name: str) -> dict[str, Any]:
    found: dict[str, Any] = {}

    async def look(title: str) -> None:
        await asyncio.sleep(2.5)  # until the page is at rest
        found[title] = await asyncio.to_thread(lambda: processes.memory(processes.of_folder(kit.folder)))

    async with kit.started(name) as engine:
        await look("no page")
        for title, page in (("one page", "text.html"), ("two pages", "form.html")):
            await show(await engine.tab(), f"{kit.pages.address}/{page}")
            await look(title)
    for title, page in (("a long table", "table.html"), ("a WebGL scene", "webgl.html")):
        async with kit.started(name) as engine:
            await show(await engine.tab(), f"{kit.pages.address}/{page}")
            await look(title)
    return found


# ---------------------------------------------------------------------------------------- c: the pipe


async def pipe(kit: Kit, name: str) -> dict[str, Any]:
    """Whether the browser can be driven over a pipe with Python's own event loop, in which way, and with no port open."""
    found: dict[str, Any] = {"works": False, "ways": {}}
    for way in start.PIPE_WAYS:
        try:
            async with asyncio.timeout(90), start.chromium(kit.programs[name], way=way, flags=kit.flags) as engine:
                found["ways"][way] = await _use_the_pipe(kit, engine)
        except Exception as exc:  # the exact reason is what is asked for, whatever it is
            found["ways"][way] = {"works": False, "reason": _why(exc)}
        if found["ways"][way]["works"] and not kit.pipe_way:
            kit.pipe_way = way
    found["works"] = any(way["works"] for way in found["ways"].values())
    try:  # to see that an open port would be found
        async with asyncio.timeout(60), start.chromium(kit.programs[name], way="port", flags=kit.flags):
            found["open_ports_when_a_port_is_asked_for"] = await asyncio.to_thread(lambda: processes.listening(processes.of_folder(kit.folder)))
    except (BrowserError, OSError, TimeoutError) as exc:
        found["open_ports_when_a_port_is_asked_for"] = _why(exc)
    return found


async def _use_the_pipe(kit: Kit, engine: start.Engine) -> dict[str, Any]:
    first, second = await engine.tab(), await engine.tab()
    await asyncio.gather(show(first, f"{kit.pages.address}/text.html"), show(second, f"{kit.pages.address}/form.html"))
    titles = [await tab.evaluate("document.title") for tab in (first, second)]
    big = "x" * 300_000  # larger than what a pipe holds at once, in both directions
    came_back = await first.evaluate(f"'{big}'.repeat(4).length + '{big}'") == f"{4 * len(big)}{big}"
    ports = await asyncio.to_thread(lambda: processes.listening(processes.of_folder(kit.folder)))
    return {
        "works": titles == ["Plain text", "Order tea"] and came_back, "two_pages_on_one_pipe": titles, "large_messages": came_back,
        "open_ports": ports, "ready_s": round(engine.ready, 3), "reason": "",
    }  # fmt: skip


# ---------------------------------------------------------------------------------------- f: canvas and WebGL

_CONTEXTS = """(() => {
  const found = {};
  for (const kind of ["webgl", "webgl2", "webgpu"]) {
    const gl = new OffscreenCanvas(8, 8).getContext(kind);
    if (!gl || !gl.getParameter) { found[kind] = gl ? "there" : null; continue; }
    const info = gl.getExtension("WEBGL_debug_renderer_info");
    found[kind] = String(gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER));
  }
  return found;
})()"""


async def drawing(kit: Kit, name: str) -> dict[str, Any]:
    """Which kinds of WebGL there are, who draws, and how many frames come in three seconds, in software and with the graphics card."""
    found: dict[str, Any] = {}
    for title, gpu in (("software", False), ("graphics card", True)):
        if name == "lightpanda" and gpu:
            continue
        try:
            async with asyncio.timeout(70), kit.started(name, **({} if name == "lightpanda" else {"gpu": gpu})) as engine:
                found[title] = await _draw(kit, engine)
        except (BrowserError, OSError, TimeoutError) as exc:
            found[title] = {"error": _why(exc)}
    return found


async def _draw(kit: Kit, engine: start.Engine) -> dict[str, Any]:
    tab = await engine.tab()
    await show(tab, f"{kit.pages.address}/game.html")
    found: dict[str, Any] = {"renderer": await _try(tab.evaluate(_CONTEXTS))}
    found["canvas_game"] = await _frames(tab, "game.frames")
    await show(tab, f"{kit.pages.address}/webgl.html")
    found["webgl_scene"] = await _frames(tab, "window.scene ? scene.frames : document.getElementById('said').textContent")
    found["webgl_colours"] = await _try(tab.evaluate("window.scene ? scene.colours() : 0"))
    return found


async def _try(work: Any) -> Any:
    try:
        return await work
    except BrowserError as exc:
        return f"error: {exc}"


async def _frames(tab: wire.Session, counter: str) -> Any:
    """How many frames the page itself counted in three seconds, and whether a screenshot shows more than one colour."""
    await asyncio.sleep(0.5)
    before = await _try(tab.evaluate(counter))
    began = time.monotonic()
    await asyncio.sleep(_THREE_SECONDS)
    after = await _try(tab.evaluate(counter))
    if not isinstance(before, int) or not isinstance(after, int):
        return {"frames": None, "said": str(after)[:200]}
    picture = await _try(tab.send("Page.captureScreenshot", format="png", wait=20.0))
    seen = not _one_colour(base64.b64decode(picture["data"])) if isinstance(picture, dict) else picture
    return {"frames": after - before, "seconds": round(time.monotonic() - began, 2), "picture_shows_something": seen}


# ---------------------------------------------------------------------------------------- h: single abilities


async def abilities(kit: Kit, name: str) -> dict[str, Any]:
    """Things that later steps of the plan want to use, each tried alone: works or not, with what came back."""
    tries = {
        "isolated_world": _isolated_world, "accessibility_tree": _accessibility, "screencast": _screencast, "file_input": _file_input,
        "downloads_for_each_space": _downloads, "place_of_an_error": _place_of_an_error, "pause_a_script": _pause,
        "answer_a_dialog": _dialog, "close_a_space": _close_a_space,
    }  # fmt: skip
    found: dict[str, Any] = {}
    for title, work in tries.items():
        try:
            async with asyncio.timeout(45), kit.started(name) as engine:
                found[title] = await work(kit, engine)
        except Exception as exc:  # an answer of another shape than Chrome's is an answer too, and the next ability gets its turn
            found[title] = {"works": False, "reason": _why(exc)}
    return found


async def _isolated_world(kit: Kit, engine: start.Engine) -> dict[str, Any]:
    """Code of the app beside the page's own: it sees the same elements but not the page's names, and the page not its."""
    tab = await engine.tab()
    await show(tab, f"{kit.probes.address}/tools.html")
    frame = (await tab.send("Page.getFrameTree"))["frameTree"]["frame"]["id"]
    world = (await tab.send("Page.createIsolatedWorld", frameId=frame, worldName="app", grantUniveralAccess=False))["executionContextId"]

    async def inside(code: str) -> Any:
        said = await tab.send("Runtime.evaluate", expression=code, contextId=world, returnByValue=True)
        return said.get("result", {}).get("value")

    await inside("globalThis.ours = 1; document.body.dataset.seen = 'yes'")
    facts = {
        "same_page": await inside("document.querySelector('h1').textContent") == "Files and worlds",
        "page_is_hidden_from_us": await inside("typeof window.secret") == "undefined",
        "we_are_hidden_from_the_page": await tab.evaluate("typeof window.ours") == "undefined",
        "changes_arrive": await tab.evaluate("document.body.dataset.seen") == "yes",
    }
    return {"works": all(facts.values()), **facts}


async def _accessibility(kit: Kit, engine: start.Engine) -> dict[str, Any]:
    tab = await engine.tab()
    await show(tab, f"{kit.probes.address}/tools.html")
    nodes = (await tab.send("Accessibility.getFullAXTree"))["nodes"]
    named = [f"{node.get('role', {}).get('value')} \"{node['name'].get('value')}\"" for node in nodes if node.get("name", {}).get("value")]
    return {"works": any(line.startswith("button") and "Start now" in line for line in named), "nodes": len(nodes), "named": named[:12]}


async def _screencast(kit: Kit, engine: start.Engine) -> dict[str, Any]:
    """Pictures that the browser sends by itself while a game runs, for the live picture in the Browser tab."""
    tab = await engine.tab()
    await show(tab, f"{kit.pages.address}/game.html")
    sizes: list[int] = []
    answers: list[asyncio.Future[Any]] = []

    def hear(event: str, data: dict[str, Any]) -> None:
        if event == "Page.screencastFrame":
            sizes.append(len(data["data"]) * 3 // 4)
            answers.append(asyncio.ensure_future(tab.send("Page.screencastFrameAck", sessionId=data["sessionId"])))

    tab.on_event = hear
    await tab.send("Page.startScreencast", format="jpeg", quality=60, maxWidth=960, maxHeight=540, everyNthFrame=1)
    await asyncio.sleep(_THREE_SECONDS)
    await tab.send("Page.stopScreencast")
    await asyncio.gather(*answers, return_exceptions=True)
    return {
        "works": len(sizes) > 1, "pictures_each_second": round(len(sizes) / _THREE_SECONDS, 1),
        "kb_each": round(statistics.mean(sizes) / 1024, 1) if sizes else 0,
    }  # fmt: skip


async def _file_input(kit: Kit, engine: start.Engine) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="et-") as folder:
        file = Path(folder) / "cup.txt"
        file.write_text("a blue cup", "utf-8")
        tab = await engine.tab()
        await show(tab, f"{kit.probes.address}/tools.html")
        node = await tab.send("Runtime.evaluate", expression="document.getElementById('file')")
        await tab.send("DOM.setFileInputFiles", files=[str(file)], objectId=node["result"]["objectId"])
        await asyncio.sleep(0.5)
        said = await tab.evaluate("document.getElementById('read').textContent")
    return {"works": said == "cup.txt: a blue cup", "page_read": said}


async def _downloads(kit: Kit, engine: start.Engine) -> dict[str, Any]:
    """One space may save a file into its own folder, and another one may not. Done for each space, not for the whole browser."""
    with tempfile.TemporaryDirectory(prefix="et-", ignore_cleanup_errors=True) as folder:
        events: list[str] = []
        engine.link.listen("", lambda event, data: events.append(f"{event} {data.get('state', data.get('suggestedFilename', ''))}"))
        free, closed = Path(folder) / "free", Path(folder) / "closed"
        for place, behaviour in ((free, "allowAndName"), (closed, "deny")):
            place.mkdir()
            space = await engine.space()
            await engine.link.send("Browser.setDownloadBehavior", behavior=behaviour, browserContextId=space, downloadPath=str(place), eventsEnabled=True)
            tab = await engine.tab(space)
            await show(tab, f"{kit.probes.address}/tools.html")
            await tab.evaluate("document.getElementById('get').click()")
            await until(lambda place=place: any(place.iterdir()), 3.0)
        await asyncio.sleep(0.5)
        saved = {place.name: [file.stat().st_size for file in place.iterdir()] for place in (free, closed)}
    downloads = [event for event in events if event.startswith("Browser.download")]
    return {"works": saved == {"free": [600], "closed": []}, "saved": saved, "events": list(dict.fromkeys(downloads))[:10]}


async def _place_of_an_error(kit: Kit, engine: start.Engine) -> dict[str, Any]:
    """The line and column of an error in a packed script, and the name of the map that leads back to the source."""
    tab = await engine.tab()
    thrown: list[dict[str, Any]] = []
    maps: dict[str, str] = {}

    def hear(event: str, data: dict[str, Any]) -> None:
        if event == "Runtime.exceptionThrown":
            thrown.append(data["exceptionDetails"])
        elif event == "Debugger.scriptParsed" and data.get("sourceMapURL"):
            maps[data["scriptId"]] = data["sourceMapURL"]

    tab.on_event = hear
    for part in ("Runtime", "Debugger"):
        await tab.send(f"{part}.enable")
    await show(tab, f"{kit.probes.address}/broken.html")
    await until(lambda: thrown, 3.0)
    facts = thrown[0]
    frames = facts.get("stackTrace", {}).get("callFrames", [])
    inner = frames[0] if frames else {}
    place = {"line": inner.get("lineNumber", facts.get("lineNumber")), "column": inner.get("columnNumber", facts.get("columnNumber"))}
    script = inner.get("scriptId") or facts.get("scriptId", "")
    return {
        "works": place == {"line": 0, "column": 42} and maps.get(script) == "broken.min.js.map",
        "place": place, "place_wanted": {"line": 0, "column": 42}, "address": inner.get("url") or facts.get("url", ""),
        "map": maps.get(script, ""), "functions": [frame.get("functionName") for frame in frames],
    }  # fmt: skip


async def _pause(kit: Kit, engine: start.Engine) -> dict[str, Any]:
    """Stop a page in the middle of a loop that never ends, which is how the app finds the loop."""
    tab = await engine.tab()
    stopped: list[str] = []

    def hear(event: str, data: dict[str, Any]) -> None:
        if event == "Debugger.paused":
            stopped.append(next((frame.get("functionName") for frame in data.get("callFrames", [])), ""))

    tab.on_event = hear
    await tab.send("Debugger.enable")
    await show(tab, f"{kit.pages.address}/hangs.html")
    await asyncio.sleep(1.2)
    await tab.send("Debugger.pause", wait=5.0)
    await until(lambda: stopped, 5.0)
    return {"works": stopped[:1] == ["countForEver"], "stopped_in": stopped[:1]}


async def _dialog(kit: Kit, engine: start.Engine) -> dict[str, Any]:
    """`confirm` waits for an answer. With Lightpanda the answer has to be given before the question."""
    tab = await engine.tab()
    await show(tab, f"{kit.pages.address}/dialogs.html")
    opened: list[str] = []
    tab.on_event = lambda event, data: opened.append(data["message"]) if event == "Page.javascriptDialogOpening" else None
    press, read = "document.getElementById('ask').click()", "document.getElementById('said').textContent"
    pressed = asyncio.ensure_future(tab.evaluate(press))
    await until(lambda: opened, 3.0)
    afterwards = await _try(tab.send("Page.handleJavaScriptDialog", accept=True, wait=3.0))
    await asyncio.wait({pressed}, timeout=3.0)
    pressed.cancel()
    found = {"asked": opened, "answer_after_the_question": await _try(tab.evaluate(read, wait=3.0))}
    found["works"] = found["answer_after_the_question"] == "Yes, delete it."
    if isinstance(afterwards, str):
        found["said"] = afterwards
        await _try(tab.send("LP.handleJavaScriptDialog", accept=True, wait=3.0))
        await _try(tab.evaluate(press, wait=3.0))
        found["answer_before_the_question"] = await _try(tab.evaluate(read, wait=3.0))
    return found


async def _close_a_space(kit: Kit, engine: start.Engine) -> dict[str, Any]:
    """Two spaces do not see each other's cookies and storage, and closing one leaves the other alone."""
    spaces = [await engine.space(), await engine.space()]
    tabs = [await engine.tab(space) for space in spaces]
    for number, tab in enumerate(tabs):
        await show(tab, f"{kit.probes.address}/tools.html")
        await tab.evaluate(f"document.cookie = 'who={number}'; localStorage.setItem('who', '{number}')")
    seen = [await tab.evaluate("document.cookie + ' ' + localStorage.getItem('who')") for tab in tabs]
    await engine.link.send("Target.disposeBrowserContext", browserContextId=spaces[0])
    left = await tabs[1].evaluate("document.title")
    return {"works": seen == ["who=0 0", "who=1 1"] and left == "Files and worlds", "seen": seen, "other_one_after_closing": left}


# ---------------------------------------------------------------------------------------- i: the hard end


async def hard_end(kit: Kit, name: str) -> dict[str, Any]:
    """What is left ten seconds after the main process was ended hard, and after its connection was closed."""
    found: dict[str, Any] = {}
    async with kit.started(name) as engine:
        await show(await engine.tab(), f"{kit.pages.address}/webgl.html")
        before = await asyncio.to_thread(lambda: processes.of_folder(kit.folder))
        engine.process.kill()
        began = time.monotonic()
        found["main_process_ended_hard"] = {"processes_before": [process.kind for process in before], **await _left(kit, began)}
        await asyncio.to_thread(processes.end_all, kit.folder)
    async with kit.started(name) as engine:
        await show(await engine.tab(), f"{kit.pages.address}/webgl.html")
        await engine.link.close()  # as when the app itself is ended hard: nobody is at the other end any more
        began = time.monotonic()
        way = "socket file" if name == "lightpanda" else kit.pipe_way or "port"
        found["connection_closed"] = {"connected_by": way, **await _left(kit, began)}
        await asyncio.to_thread(processes.end_all, kit.folder)
    return found


async def _left(kit: Kit, began: float) -> dict[str, Any]:
    gone = None
    while time.monotonic() - began < 10:
        await asyncio.sleep(0.25)
        if not await asyncio.to_thread(lambda: processes.of_folder(kit.folder)):
            gone = round(time.monotonic() - began, 1)
            break
    left = [] if gone is not None else [process.kind for process in await asyncio.to_thread(lambda: processes.of_folder(kit.folder))]
    return {"left_after_10_s": left, "all_gone_after_s": gone}
