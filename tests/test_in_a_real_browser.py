"""The app's browser tool and its checks in a real browser, on small pages of a local project, without the internet.

Most of these tests also run with the stand-in of `fakes/cdp_browser.py`. That tries the tests themselves, and keeps the
stand-in like Chrome. It runs no script, so the comments in the pages tell it what the script beside them does.
"""

from __future__ import annotations

import asyncio
import http.server
import socket
import struct
import sys
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

from harnass.engine import page_check
from harnass.runtime.browser_runtime import BrowserRuntime
from harnass.tools import browser as browser_tool
from harnass.tools.browser import SOFTWARE_NOTE
from tests import real_browser as browsers
from tests.test_browser_finish import GOOD, _call, _session, _Work, loading_browser  # noqa: F401  a fixture
from tests.test_browser_tool import fake_browser, project  # noqa: F401  fixtures

#: It names no icon, so Chrome asks for one by itself
PAGE = "<!doctype html><title>Shop</title><h1>Shop</h1>\n"


@pytest.fixture(params=["stand-in", "real"])
def browser(request: pytest.FixtureRequest) -> str:
    """Which browser the test runs in."""
    if request.param == "real":
        request.getfixturevalue("real_browser")
    elif sys.platform == "win32":
        pytest.skip("the stand-in is a shell script, which Windows does not start")
    else:
        request.getfixturevalue("loading_browser")
    return request.param


class _Server(http.server.ThreadingHTTPServer):
    """A server of the project: data below `/api`, and two pages that lack something. Keeps what it was asked."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Answer)
        self.asked: list[str] = []


class _Answer(http.server.BaseHTTPRequestHandler):
    server: _Server
    pages = {"/shop": f'{PAGE}<script src="/gone.js"></script><img src="/hero.png">', "/tea": f'{PAGE}<img src="/hero.png">'}

    def do_GET(self) -> None:
        self.server.asked.append(f"{self.headers['Host']}{self.path}")
        page = self.pages.get(self.path)
        self.send_response(200 if page or self.path.startswith("/api/") else 404)
        self.send_header("Content-Type", "text/html" if page else "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write((page or "[]").encode())

    def log_message(self, *_: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[_Server]:
    with _Server() as server:
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        yield server
        server.shutdown()


def _free_port() -> int:
    """A port at which nobody answers."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture
async def work(project: Path, tmp_path: Path, server: _Server, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Work]:
    """A chat that builds a page, with the checks of finished work at Deep. Two local ports are allowed."""
    monkeypatch.delenv("HARNASS_NO_FINISH_CHECKS", raising=False)
    nobody = _free_port()
    chat = _Work(project, tmp_path, allowed={server.server_port, nobody})
    chat.nobody = nobody  # type: ignore[attr-defined]
    yield chat
    await chat.tools.close_all()


async def _open(work: _Work, url: str = "index.html") -> str:
    opened = await work.do("open", url=url)
    if not opened.ok and "did not start" in (opened.error or ""):
        browsers.missing(f"the browser does not work here. {opened.error}")
    assert opened.ok, opened.error
    return str(opened.output)


async def _until(there: Callable[[], object], seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while not there():
        assert time.monotonic() < end, "It did not come"
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.2)  # what comes just after it


# ---------------------------------------------------------------------------------------- what counts as a mistake


async def test_a_page_without_an_icon_is_clean(browser: str, work: _Work) -> None:
    work.write("index.html", PAGE)
    assert (await _open(work)).startswith('Page: "')
    assert await work.finish() == GOOD and work.note == ""


async def test_an_uncaught_error_is_found_and_gone_after_the_repair(browser: str, work: _Work) -> None:
    work.write("index.html", f'{PAGE}<script src="shop.js"></script>')
    work.write("shop.js", 'const left = 0;\nif (!left) throw new Error("no stock"); // THROW Error: no stock\n')
    await _open(work)
    assert await work.finish() == "FAILED Checked in the browser: 1 problem"
    assert "> - exception: Error: no stock (shop.js line 2)" in work.note and "showed at index.html" in work.note
    work.write("shop.js", "const left = 1;\n")  # and the app looks again by itself
    assert await work.finish() == GOOD and "problem" not in work.verdict
    await _open(work)  # as the note asked the model to
    assert await work.finish() == GOOD


async def test_a_missing_script_counts_and_a_missing_picture_does_not(browser: str, work: _Work, server: _Server) -> None:
    here = f"http://127.0.0.1:{server.server_port}"
    work.write("server.py", "x = 1\n")
    await _open(work, f"{here}/shop")
    assert (await work.finish()).startswith("FAILED Checked in the browser: ")
    assert f"> - request 404 {here}/gone.js" in work.note and "hero.png" not in work.note
    await _open(work, f"{here}/tea")
    said = await work.finish()
    assert said.startswith("passed Checked in the browser: nothing that is surely wrong") and f"- request 404 {here}/hero.png" in said


async def test_a_script_that_the_app_blocks_is_no_mistake_of_the_page(browser: str, work: _Work) -> None:
    code = "const scene = new THREE.Scene(); // needs(THREE)"
    work.write("index.html", f'{PAGE}<script src="https://cdn.example.com/three.min.js"></script><script>\n{code}\n</script>')
    await _open(work)
    said = await work.finish()
    assert said.startswith("not_checked Browser check not complete: The app keeps pages off the internet")
    assert "- the app keeps pages off the internet: cdn.example.com" in said and "THREE is not defined" in said
    assert work.note == "" and "problem" not in work.verdict
    assert "blocked https://cdn.example.com/three.min.js: only the project" in (await work.do("network", full=True)).output


async def test_calls_to_this_computer_arrive_under_both_names(browser: str, work: _Work, server: _Server) -> None:
    names = [f"localhost:{server.server_port}/api/items", f"127.0.0.1:{server.server_port}/api/items"]
    calls = "\n".join(f'fetch("http://{name}"); // GET http://{name}' for name in names)
    work.write("index.html", f"{PAGE}<script>\n{calls}\n</script>")
    await _open(work)
    await _until(lambda: set(server.asked) >= set(names))
    assert await work.finish() == GOOD


async def test_an_answer_that_may_be_404_is_only_a_note(browser: str, work: _Work) -> None:
    work.write("index.html", f'{PAGE}<script>\nfetch("saved.json"); // GET saved.json\n</script>')
    await _open(work)
    await _until(lambda: work.tools.findings("s1").network)
    said = await work.finish()
    assert said.startswith("passed Checked in the browser: nothing that is surely wrong") and "- request 404 saved.json" in said
    assert work.note == ""


async def test_a_page_that_hangs_is_never_called_clean(browser: str, work: _Work, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_tool._Run.settle, "__defaults__", (3.0,))
    work.write("index.html", f"{PAGE}<script>while (true) {{}} // NEVER\n</script>")
    opened = await work.do("open", url="index.html")
    if "did not start" in (opened.error or ""):
        browsers.missing(f"the browser does not work here. {opened.error}")
    assert (await work.finish()).startswith("not_checked Browser check not complete: ")
    assert work.note == "" and "no console errors" not in work.verdict


# ---------------------------------------------------------------------------------------- what the model reads


async def test_the_console_and_the_requests_that_failed(browser: str, work: _Work, server: _Server) -> None:
    nobody = work.nobody  # type: ignore[attr-defined]
    elsewhere = min(server.server_port, nobody) - 1  # which was not allowed
    addresses = f"http://127.0.0.1:{nobody}/stock", f"http://127.0.0.1:{elsewhere}/x"
    calls = "\n".join(f'fetch("{url}").catch(() => 0); // GET {url}' for url in addresses)
    work.write("index.html", f'{PAGE}<script src="shop.js"></script><script>\n{calls}\n</script>')
    work.write("shop.js", '"use strict";\nconsole.error("no price for", "tea"); // LOG no price for tea\n')
    assert "1 new console error: read with action console." in await _open(work)
    said = (await work.do("console")).output
    assert said.startswith("error: no price for tea (shop.js line 2)\n") and said.endswith(browser_tool.DATA_NOTE)
    assert (await work.do("console")).output == "No errors, warnings or exceptions since the last read."
    await _until(lambda: len(work.tools.findings("s1").network) >= 2)
    failed = (await work.do("network", full=True)).output
    assert f"failed {addresses[0]}: net::ERR_CONNECTION_REFUSED" in failed
    assert f"blocked {addresses[1]}: only the project and allowed local servers can be reached" in failed


async def test_only_a_model_that_sees_gets_a_picture(browser: str, work: _Work, project: Path, tmp_path: Path) -> None:
    work.write("index.html", f'{PAGE}<div style="background: #c00; height: 300px">Tea</div>')
    await _open(work)
    look = {"tc": _call("screenshot"), "save_dir": tmp_path / "files"}
    read = await work.tools.run(_session(project), vision=False, **look)
    assert read.ok and read.attachments == [] and "In words, it shows:" in read.output
    assert "base64" not in read.output and "PNG" not in read.output
    seen = await work.tools.run(_session(project), vision=True, **look)
    assert seen.ok and [file.kind for file in seen.attachments] == ["image"]
    picture = Path(seen.attachments[0].path).read_bytes()
    assert picture.startswith(b"\x89PNG")
    if browser == "real":
        assert 'h1 "Shop"' in read.output and "Tea" in read.output and "one single colour" not in read.output
        assert min(struct.unpack(">II", picture[16:24])) > 300


CONTROLS = """<!doctype html><title>Controls</title><meta name="viewport" content="width=device-width">
<style>body { margin: 0; height: 3000px } #box { position: absolute; left: 20px; top: 200px; width: 40px; height: 40px; background: #c00 }</style>
<button id="go">Start</button> <input id="name" placeholder="Your name"> <div id="box"></div>
<script src="controls.js"></script>"""
CONTROLS_JS = """const seen = { clicks: 0, keys: [] };
const box = document.getElementById("box");
let grip = null;
document.getElementById("go").addEventListener("click", (e) => { if (e.isTrusted) seen.clicks += 1; });
document.getElementById("name").addEventListener("keydown", (e) => { seen.keys.push(e.key); });
box.addEventListener("pointerdown", (e) => { grip = [e.clientX - box.offsetLeft, e.clientY - box.offsetTop]; box.setPointerCapture(e.pointerId); });
box.addEventListener("pointermove", (e) => {
  if (grip) { box.style.left = `${e.clientX - grip[0]}px`; box.style.top = `${e.clientY - grip[1]}px`; }
});
box.addEventListener("pointerup", () => { grip = null; });
"""
#: The wheel can move the page smoothly, which takes a moment
SCROLLED = (
    "new Promise((done) => { const end = Date.now() + 2500; "
    "const look = () => scrollY >= 500 ? done(true) : Date.now() > end ? done(false) : setTimeout(look, 50); look(); })"
)


async def test_click_type_drag_scroll_and_resize(real_browser: str, work: _Work) -> None:
    async def holds(code: str) -> None:
        said = (await work.do("assert", code=code)).output
        assert said.startswith("PASSED"), said

    async def do(action: str, **arguments: Any) -> str:
        done = await work.do(action, **arguments)
        assert done.ok, done.error
        return str(done.output)

    work.write("index.html", CONTROLS)
    work.write("controls.js", CONTROLS_JS)
    await _open(work)
    assert (await do("click", target="Start")).startswith('Clicked button#go "Start".')
    await holds("seen.clicks === 1")
    assert 'It now holds "Ada".' in await do("type", target="#name", text="Ada", key="Enter")
    await holds("document.getElementById('name').value === 'Ada' && seen.keys.join() === 'Enter'")
    assert (await do("drag", target="#box", to="220,300")).startswith("Dragged div#box to 220,300.")
    await holds("Math.abs(box.offsetLeft - 200) <= 2 && Math.abs(box.offsetTop - 280) <= 2 && grip === null")
    assert (await do("scroll", y=600)).startswith("Scrolled by 0,600.")
    await holds(SCROLLED)
    assert "into view" in await do("scroll", target="#go")
    await holds("scrollY < 50")
    assert await do("resize", width=800, height=600) == "The view is 800x600 now."
    await holds("innerWidth === 800 && innerHeight === 600")
    await do("resize", width=400, height=700)  # as a phone
    await holds("matchMedia('(max-width: 480px)').matches && !matchMedia('(max-width: 380px)').matches")
    said = await work.finish()
    assert said.startswith("passed Checked in the browser: ") and "no console errors and no failed requests" in said


SPINNING = """<canvas id="view" width="300" height="200"></canvas><script>
const gl = document.getElementById("view").getContext("webgl");
let turn = 0;
(function draw() {
  gl.clearColor((turn++ % 60) / 60, 0.3, 0.6, 1);
  gl.clear(gl.COLOR_BUFFER_BIT);
  requestAnimationFrame(draw);
})();
gl.enable(1); // there is no such switch
</script>"""


async def test_a_webgl_page_is_drawn_in_software_and_its_mistakes_are_named(real_browser: str, work: _Work) -> None:
    work.write("index.html", PAGE + SPINNING)
    await _open(work)
    said = (await work.do("measure", ms=1000)).output
    label = said.splitlines()[0]
    print(label)
    assert label.startswith(SOFTWARE_NOTE) and "SwiftShader" in label and "was asked for" not in label
    assert " fps on average" in said and "WebGL: 1 context, errors: INVALID_ENUM x" in said
    assert (await work.finish()).startswith("FAILED Checked in the browser: ") and "INVALID_ENUM" in work.note


async def test_with_the_graphics_card_wanted_the_label_says_what_really_drew(real_browser: str, work: _Work) -> None:
    work.tools._gpu = lambda: True
    work.write("index.html", PAGE)
    await _open(work)
    label = (await work.do("measure", ms=600)).output.splitlines()[0]
    print(label)  # what a computer without a graphics card says here is worth knowing, see `-rP`
    assert label.startswith(("Rendering: software", "Rendering: graphics card", "Rendering: unknown"))
    assert ("was asked for, but the browser drew in software" in label) == label.startswith(SOFTWARE_NOTE)


# ---------------------------------------------------------------------------------------- the end


def _still_there(group: int, profile: Path) -> list[str]:
    """What still runs of a browser: programs of its group, and those that work in its profile. Only Linux can say."""
    found = []
    for folder in Path("/proc").glob("[0-9]*"):
        with suppress(OSError, ValueError, IndexError):
            words = (folder / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            session = int((folder / "stat").read_text("utf-8", "replace").rpartition(")")[2].split()[3])
            if words and (session == group or str(profile) in words):
                found.append(words[:200])
    return found


def _profiles() -> set[Path]:
    return set(Path(tempfile.gettempdir()).glob("harnass-browser-*"))


async def test_the_browser_ends_and_leaves_nothing(browser: str, work: _Work, project: Path, browser_runtime: BrowserRuntime) -> None:
    before = _profiles()
    work.write("index.html", PAGE)
    await _open(work)
    process, profile = work.tools.process_of("s1"), work.tools.profile_of("s1")
    assert process and profile and profile.is_dir()
    if sys.platform == "linux":
        assert _still_there(process.pid, profile)
    await work.tools.close_all()
    assert process.returncode is not None
    await _until(lambda: not profile.exists() and not _still_there(process.pid, profile))
    if browser == "real":  # the look that the app takes itself has a browser of its own
        report = await page_check.look(project, "index.html", browser_runtime)
        assert report and report.good, report
        await browser_runtime.close()
        await _until(lambda: _profiles() <= before)


# ---------------------------------------------------------------------------------------- without a browser


def test_a_missing_browser_is_only_a_failure_where_one_is_needed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HARNASS_BROWSER_TESTS", raising=False)
    with pytest.raises(pytest.skip.Exception, match=browsers.NONE_HERE):
        browsers.missing()
    monkeypatch.setenv("HARNASS_BROWSER_TESTS", "required")
    with pytest.raises(pytest.fail.Exception, match="says that it is needed"):
        browsers.missing()
