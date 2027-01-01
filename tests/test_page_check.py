"""The app opens a finished page once by itself and writes down what goes wrong there."""

import struct
import sys
import zlib
from pathlib import Path
from typing import Any

import pytest

from harnass.engine import page_check
from harnass.engine.name_check import NameCheck
from harnass.engine.page_check import PageReport, _one_colour, _points, _Visit, look, pages_to_open
from harnass.runtime import devtools
from harnass.runtime.browser_gate import file_allowed
from harnass.runtime.browser_runtime import BrowserRuntime
from tests.real_browser import missing


def _pages(root: Path, changed: list[str], **files: str) -> list[str]:
    names = []
    for name, text in files.items():
        path = root / name.replace("__", "/").replace("_html", ".html").replace("_js", ".js")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        names.append(path.relative_to(root).as_posix())
    return pages_to_open(NameCheck(root, names), changed)


def test_the_page_that_belongs_to_a_change(tmp_path: Path) -> None:
    files = {
        "index_html": '<h1>x</h1><script type="module">import "./js/main.js";</script>',
        "js__main_js": 'import { a } from "./deep.js"; a();',
        "js__deep_js": "export const a = () => 1;",
        "js__alone_js": "export const b = 1;",
        "about_html": "<p>About</p>",
    }
    assert _pages(tmp_path, ["js/deep.js"], **files) == ["index.html"]
    assert _pages(tmp_path, ["js/alone.js"], **files) == []
    assert _pages(tmp_path, ["about.html", "index.html"], **files) == ["index.html", "about.html"]


@pytest.mark.parametrize(
    "text",
    [
        "<h1>{{ title }}</h1>",
        "{% extends 'base.html' %}",
        '<p>x</p><script src="/static/app.js"></script>',
        '<p>x</p><script src="https://cdn.example/three.js"></script>',
        '<p>x</p><script type="module">import x from "https://esm.sh/x";</script>',
        '<p>x</p><script type="importmap">{"imports": {"three": "https://cdn.example/three.js"}}</script><script type="module">import "three";</script>',
        '<p>x</p><script>fetch("/api/items").then(show); function show() {}</script>',
        "<p>x</p><script>const url = 'x'; fetch(url)</script>",
        '<p>x</p><script>new WebSocket("ws://localhost:3000")</script>',
        "",
    ],
)
def test_pages_that_need_a_server_or_the_internet_are_left_out(tmp_path: Path, text: str) -> None:
    assert _pages(tmp_path, ["index.html"], index_html=text) == []


def test_a_page_that_reads_its_own_files_is_opened(tmp_path: Path) -> None:
    (tmp_path / "levels.json").write_text("[]")
    assert _pages(tmp_path, ["index.html"], index_html='<p>x</p><script>fetch("levels.json");</script>') == ["index.html"]


def test_the_pages_of_a_browser_extension_are_left_out(tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text('{"manifest_version": 3}')
    assert _pages(tmp_path, ["index.html"], index_html="<p>x</p><script>chrome.storage.sync.get();</script>") == []


def test_a_project_with_a_build_tool_is_left_out(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"devDependencies": {"vite": "7"}}')
    assert _pages(tmp_path, ["index.html"], index_html='<p>x</p><script type="module" src="a.js"></script>') == []


def _png(rows: list[list[tuple[int, int, int]]], ways: list[int]) -> bytes:
    """Write a picture the way a browser does, with a different filter in every line."""
    width, above, raw = len(rows[0]), bytes(len(rows[0]) * 3), b""
    for way, row in zip(ways, rows, strict=False):
        line, out = bytes(v for point in row for v in point), bytearray()
        for i, value in enumerate(line):
            left, up, corner = (line[i - 3] if i > 2 else 0), above[i], (above[i - 3] if i > 2 else 0)
            guess = left + up - corner
            paeth = min((abs(guess - left), 0, left), (abs(guess - up), 1, up), (abs(guess - corner), 2, corner))[2]
            out.append((value - (0, left, up, (left + up) // 2, paeth)[way]) & 255)
        raw, above = raw + bytes([way]) + bytes(out), line

    def part(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, len(rows), 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", head) + part(b"IDAT", zlib.compress(raw)) + part(b"IEND", b"")


def test_pictures_are_read_right() -> None:
    rows = [[(x * 9 % 256, y * 40 % 256, (x + y) * 7 % 256) for x in range(20)] for y in range(5)]
    assert _points(_png(rows, [0, 1, 2, 3, 4])) == [bytes(point) for row in rows for point in row]
    assert not _one_colour(_png(rows, [0, 1, 2, 3, 4]))
    same = [[(26, 38, 26)] * 100 for _ in range(50)]
    assert _one_colour(_png(same, [2] * 50))
    same[20][30:40] = [(255, 0, 0)] * 10
    assert not _one_colour(_png(same, [1] * 50))


class _Tab:
    on_event: Any = None


class _Space:
    decide: Any = None

    def __init__(self, root: Path) -> None:
        self.root = root

    def may(self, url: str) -> bool:
        return not url.startswith("file:") or file_allowed(url, self.root)


def _visit(root: Path, address: str = "") -> _Visit:
    return _Visit(root, _Space(root), _Tab(), address)  # type: ignore[arg-type]


def _thrown(text: str, url: str, line: int) -> dict[str, Any]:
    return {"exceptionDetails": {"text": "Uncaught", "url": url, "lineNumber": line, "exception": {"description": text}}}


def test_what_the_page_says(tmp_path: Path) -> None:
    visit = _visit(tmp_path, "http://127.0.0.1:9")
    where = "http://127.0.0.1:9/js/renderer.js"
    visit._hear("Runtime.exceptionThrown", _thrown("ReferenceError: st is not defined\n    at f (x.js:1:1)", where, 40))
    visit._hear("Runtime.exceptionThrown", _thrown("ReferenceError: st is not defined\n    at g (x.js:9:1)", where, 40))
    log = "ERROR: 0:2: '\n' : #version directive must occur on the first line of the shader\nERROR: 0:3: 'in' : x"
    frames = {"callFrames": [{"url": where, "lineNumber": 3}]}
    visit._hear("Runtime.consoleAPICalled", {"type": "error", "args": [{"value": log}], "stackTrace": frames})
    visit._hear("Runtime.consoleAPICalled", {"type": "log", "args": [{"value": "started"}]})
    visit._hear("Runtime.consoleAPICalled", {"type": "warning", "args": [{"value": "deprecated"}]})
    missing = {"source": "network", "level": "error", "text": "Failed to load resource: 404"}
    visit._hear("Log.entryAdded", {"entry": missing | {"url": "http://127.0.0.1:9/pictures/a.png"}})
    visit._hear("Log.entryAdded", {"entry": missing | {"url": "http://127.0.0.1:9/favicon.ico"}})
    visit._hear("Log.entryAdded", {"entry": missing | {"url": "https://fonts.example/x.woff"}})
    visit.touched = True
    visit._hear("Runtime.exceptionThrown", _thrown("TypeError: a is null", where, 5))
    assert visit.result() == [
        "js/renderer.js line 41: ReferenceError: st is not defined",
        "js/renderer.js line 4: ERROR: 0:2: '(line break)' : #version directive must occur on the first line of the shader ERROR: 0:3: 'in' : x",
        "could not load pictures/a.png, it is not there",
        "js/renderer.js line 6: TypeError: a is null (after a click or a key)",
    ]


def test_a_double_click_that_does_not_work_is_noticed(tmp_path: Path) -> None:
    visit = _visit(tmp_path)
    text = "Access to script at 'file:///x/game.js' from origin 'null' has been blocked by CORS policy: ..."
    visit._hear("Log.entryAdded", {"entry": {"source": "javascript", "level": "error", "text": text}})
    assert visit.needs_server and visit.result() == []


def test_a_page_gets_its_own_files_and_nothing_else(tmp_path: Path) -> None:
    visit, here = _visit(tmp_path, "http://127.0.0.1:9"), "http://127.0.0.1:9"
    asks = {f"{here}/a.js": True, "data:,x": True, "http://127.0.0.1:1234/v1/models": False, "https://cdn.example/x.js": False, "file:///etc/hostname": False}
    assert {url: visit._may_ask(None, {"request": {"url": url}, "resourceType": "Script"}) for url in asks} == asks
    visit = _visit(tmp_path)
    assert visit._may_ask(None, {"request": {"url": (tmp_path / "a.js").as_uri()}, "resourceType": "Script"})
    outside = (tmp_path.parent / "a.png").as_uri()
    visit._may_ask(None, {"request": {"url": outside}, "resourceType": "Image"})
    visit._hear("Log.entryAdded", {"entry": {"source": "network", "level": "error", "text": "net::ERR_BLOCKED_BY_CLIENT", "url": outside}})
    assert visit.result() == []  # the app kept it away, so nobody can say that it is missing
    visit._may_ask(None, {"request": {"url": outside.replace(".png", ".js")}, "resourceType": "Script"})
    assert visit.result() is None  # and without a script nobody can say anything


def test_the_words_for_the_user_and_the_model() -> None:
    assert PageReport("index.html", []).for_user == "Opened index.html: it runs without a mistake"
    bad = PageReport("index.html", ["a.js line 1: x"])
    assert bad.for_user == "Opened index.html: 1 mistake" and "- a.js line 1: x" in bad.for_model


async def test_without_a_browser_nothing_is_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, browser_runtime: BrowserRuntime) -> None:
    assert await look(tmp_path, "index.html", None) is None
    assert await look(tmp_path, "index.html", browser_runtime) is None
    monkeypatch.setenv("HARNASS_BROWSER", sys.executable)  # it does not know these options
    assert await look(tmp_path, "index.html", browser_runtime) is None
    assert "It does not start" in browser_runtime.which().why  # so that nobody waits for it again and again


def test_a_browser_from_the_snap_store_gets_a_folder_it_can_see(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert devtools._place_for("/usr/bin/google-chrome") is None
    if sys.platform.startswith("linux"):
        assert devtools._place_for("/snap/bin/chromium") == str(tmp_path / "snap/chromium/common")


async def test_with_the_real_browser_of_this_computer(tmp_path: Path, real_browser: str, browser_runtime: BrowserRuntime) -> None:
    draw = 'const c=document.querySelector("canvas").getContext("2d");c.fillRect(0,0,900,600);'
    (tmp_path / "index.html").write_text(
        f'<!doctype html><title>x</title><canvas width="900" height="600"></canvas><script type="module" src="a.js"></script><script>{draw}</script>'
    )
    (tmp_path / "a.js").write_text('addEventListener("keydown", (e) => { if (e.key === "w") missing(); });\n')
    report = await look(tmp_path, "index.html", browser_runtime)
    if report is None:
        missing(f"{real_browser} cannot be started hidden here")
    assert [line.split(":")[0] for line in report.mistakes] == ["With a double click nothing starts", "a.js line 1", "The canvas is empty"]
    (tmp_path / "index.html").write_text(f'<!doctype html><title>x</title><h1>Hi</h1><canvas width="900" height="600"></canvas><script>{draw}c.clearRect(50,50,99,99)</script>')
    good = await look(tmp_path, "index.html", browser_runtime)
    assert good and good.good, good


@pytest.mark.parametrize(
    ("script", "said"),
    [
        (
            "function free(taken) {\n  let x = 0;\n  while (taken.has(x)) x = 1 - x;\n  return x;\n}\nfree(new Set([0, 1]));",
            "It never comes out of `free` in a.js line 3. Either",
        ),
        (  # every step takes longer than the time it stands for
            "function wait(ms) { const t = performance.now(); while (performance.now() - t < ms); }\n"
            "let last = performance.now(), left = 0;\nfunction loop(now) {\n  left += now - last; last = now;\n"
            "  while (left > 16) { wait(60); left -= 16; }\n  requestAnimationFrame(loop);\n}\n"
            "setTimeout(() => { left = 60000; requestAnimationFrame(loop); }, 100);",
            "It never comes out of `loop` in a.js line 5. Most of the time goes into `wait` in a.js line 1. Either",
        ),
        ("debugger;\ndocument.title = 'goes on';", ""),
    ],
)
async def test_where_a_page_hangs(
    tmp_path: Path, real_browser: str, browser_runtime: BrowserRuntime, monkeypatch: pytest.MonkeyPatch, script: str, said: str
) -> None:
    monkeypatch.setattr(page_check, "_ANSWER_SECONDS", 1.5)
    monkeypatch.setattr(page_check, "_LEAVES_SECONDS", 1.0)
    (tmp_path / "index.html").write_text("<!doctype html><title>x</title><h1>Hi</h1><script src=a.js></script>")
    (tmp_path / "a.js").write_text(script)
    report = await look(tmp_path, "index.html", browser_runtime)
    if report is None:
        missing(f"{real_browser} cannot be started hidden here")
    if not said:
        assert report.good, report
        return
    assert report.sure and len(report.mistakes) == 1
    assert report.mistakes[0].startswith(f"The page does not answer any more after it was opened. {said}"), report.mistakes[0]
