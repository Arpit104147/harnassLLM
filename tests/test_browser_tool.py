"""The model drives a hidden browser of its own, on the project's pages and its allowed dev servers."""

from __future__ import annotations

import asyncio
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.prompt import PromptAssembler
from harnass.engine.tool_schemas import BROWSER_ACTIONS, build_tool_schemas
from harnass.models import Attachment, ChatMessage, LoadedModelInfo, SessionInfo, ToolCall
from harnass.providers._streaming import build_anthropic_payload
from harnass.providers.base import ProviderRequest
from harnass.runtime.devtools import find_browser
from harnass.storage import WorkspaceLayout
from harnass.tools.browser import (
    DATA_NOTE,
    SOFTWARE_NOTE,
    BrowserRefused,
    BrowserTools,
    _Page,
    address_of,
    allowed_request,
    check_arguments,
    project_file,
    report,
)

FAKE = Path(__file__).parent / "fakes" / "cdp_browser.py"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "game").mkdir(parents=True)
    (root / "index.html").write_text("<h1>Hi</h1>")
    (root / "broken.html").write_text("<script>missing()</script>")
    (root / "game" / "index.html").write_text("<canvas></canvas>")
    (root / ".env").write_text("KEY=1")
    (root / "server.pem").write_text("x")
    (tmp_path / "secret.html").write_text("outside")
    return root


@pytest.fixture
def fake_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A program that starts like Chrome and speaks a little of its language. Returns the file of what it was asked."""
    program = tmp_path / "bin" / "fake-chrome"
    program.parent.mkdir()
    program.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "asked.txt"
    monkeypatch.setenv("HARNASS_BROWSER", str(program))
    monkeypatch.setenv("FAKE_CDP_LOG", str(log))
    return log


def _session(root: Path) -> SessionInfo:
    return SessionInfo(id="s1", workspace_root=str(root), title="t", provider=ProviderType.LLAMA_CPP, active_model_id="m")


def _call(action: str, **arguments: Any) -> ToolCall:
    return ToolCall(id=f"c-{action}", name="browser", arguments={"action": action, **arguments})


# ---------------------------------------------------------------------------------------- when it is offered


def test_the_tool_is_only_offered_when_it_is_switched_on() -> None:
    names = [t["function"]["name"] for t in build_tool_schemas()]
    assert "browser" not in names
    tools = build_tool_schemas(browser_enabled=True)
    browser = next(t for t in tools if t["function"]["name"] == "browser")
    assert browser["function"]["parameters"]["required"] == ["action"]
    assert browser["function"]["parameters"]["properties"]["action"]["enum"] == list(BROWSER_ACTIONS)
    assert "browser" not in [t["function"]["name"] for t in build_tool_schemas(browser_enabled=True, chat_only=True)]
    assert HarnessConfig.model_fields["browser_tool"].default is False


def test_code_mode_offers_it_only_with_the_setting_and_a_browser(tmp_path: Path, fake_browser: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = WorkspaceLayout(tmp_path, tmp_path / "config")
    layout.ensure_initialized()
    session = _session(tmp_path)
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "config")
    assert PromptAssembler.basis(config, layout, session)["browser_enabled"] is False
    config.browser_tool = True
    assert PromptAssembler.basis(config, layout, session)["browser_enabled"] is True
    monkeypatch.setenv("HARNASS_BROWSER", "off")
    assert PromptAssembler.basis(config, layout, session)["browser_enabled"] is False
    chat = session.model_copy(update={"chat_only": True})
    assert "browser_enabled" not in PromptAssembler.basis(config, layout, chat)


# ---------------------------------------------------------------------------------------- arguments


@pytest.mark.parametrize(
    ("action", "arguments", "said"),
    [
        ("jump", {}, "Unknown action 'jump'"),
        ("open", {}, "Action open needs url"),
        ("select", {"target": "#size"}, "Action select needs value"),
        ("click", {}, "Action click needs target, or x and y"),
        ("click", {"x": 4}, "Action click needs target, or x and y"),
        ("scroll", {"y": "far"}, "y must be a number"),
        ("assert", {"code": ""}, "Action assert needs code"),
    ],
)
def test_calls_that_cannot_work_are_refused(action: str, arguments: dict[str, Any], said: str) -> None:
    with pytest.raises(BrowserRefused, match=said):
        check_arguments(action, arguments)


def test_good_calls_pass() -> None:
    check_arguments("click", {"x": 10, "y": "20"})
    check_arguments("click", {"target": "3"})
    check_arguments("screenshot", {"full": True})


async def test_a_wrong_call_starts_no_browser(project: Path, fake_browser: Path) -> None:
    tools = BrowserTools()
    res = await tools.run(_session(project), _call("open"))
    assert not res.ok and res.error == "Action open needs url."
    assert not tools.is_open("s1") and not fake_browser.exists()


async def test_a_browser_that_is_switched_off_does_nothing(project: Path, fake_browser: Path) -> None:
    tools = BrowserTools(enabled=lambda: False)
    res = await tools.run(_session(project), _call("open", url="index.html"))
    assert not res.ok and "switched off" in (res.error or "")
    assert not tools.is_open("s1")


# ---------------------------------------------------------------------------------------- where it may go


def test_project_files_and_nothing_else(project: Path) -> None:
    assert project_file("index.html", project) == "index.html"
    assert project_file("/game", project) == "game/index.html"
    assert project_file((project / "broken.html").as_uri(), project) == "broken.html"
    # On Windows, "/etc/passwd" has no drive and so means a file of the project
    unix = ("/etc/passwd",) if os.name != "nt" else ()
    for elsewhere in ("../secret.html", str(project.parent / "secret.html"), (project.parent / "secret.html").as_uri(), *unix):
        with pytest.raises(BrowserRefused, match="Only files of this project"):
            project_file(elsewhere, project)
    for hidden in (".env", "server.pem"):
        with pytest.raises(BrowserRefused, match="Hidden files"):
            project_file(hidden, project)
    with pytest.raises(BrowserRefused, match="There is no file nothing.html"):
        project_file("nothing.html", project)


def test_addresses(project: Path) -> None:
    served = "http://127.0.0.1:40001"
    allowed = {40001, 5173}
    assert address_of("index.html?level=2#top", project, served, allowed) == f"{served}/index.html?level=2#top"
    assert address_of("http://localhost:40001/game/", project, served, allowed) == f"{served}/game/"
    assert address_of("http://localhost:5173/app", project, served, allowed) == "http://127.0.0.1:5173/app"
    with pytest.raises(BrowserRefused, match="Use the web tool"):
        address_of("https://example.com/", project, served, allowed)
    with pytest.raises(BrowserRefused, match="Port 3000 is not a dev server of this session"):
        address_of("http://127.0.0.1:3000/", project, served, allowed)
    with pytest.raises(BrowserRefused, match="Give a project file"):
        address_of("javascript:alert(1)", project, served, allowed)
    with pytest.raises(BrowserRefused, match="Only files of this project"):
        address_of("file:///etc/passwd", project, served, allowed)


def test_the_page_may_only_ask_this_computer_at_allowed_ports() -> None:
    ports = {40001, 5173}
    assert allowed_request("http://127.0.0.1:40001/a.js", ports)
    assert allowed_request("http://localhost:5173/@vite/client", ports)
    assert allowed_request("http://[::1]:5173/x", ports)
    assert allowed_request("data:image/png;base64,AAAA", ports)
    assert not allowed_request("http://127.0.0.1:8080/", ports)
    assert not allowed_request("https://cdn.example.com/three.js", ports)
    assert not allowed_request("http://10.0.0.5:5173/", ports)
    assert not allowed_request("file:///etc/passwd", ports)


class _Tab:
    """A tab that writes down what it was sent."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []

    async def send(self, method: str, **params: Any) -> dict[str, Any]:
        self.sent.append((method, params))
        return {}


async def test_requests_the_page_makes_are_held_and_judged() -> None:
    tab = _Tab()
    page = _Page(tab, lambda: {40001})  # type: ignore[arg-type]
    page.hear("Fetch.requestPaused", {"requestId": "1", "request": {"url": "https://tracker.example/pixel"}})
    page.hear("Fetch.requestPaused", {"requestId": "2", "request": {"url": "http://127.0.0.1:40001/app.js"}})
    await asyncio.sleep(0.05)
    assert ("Fetch.failRequest", {"requestId": "1", "errorReason": "BlockedByClient"}) in tab.sent
    assert ("Fetch.continueRequest", {"requestId": "2"}) in tab.sent
    assert page.network.unread() == ["blocked https://tracker.example/pixel: only the project and allowed local servers can be reached"]
    assert page.network.unread() == []


# ---------------------------------------------------------------------------------------- with a stand-in browser


async def test_open_a_page_and_read_its_console(project: Path, fake_browser: Path) -> None:
    tools = BrowserTools()
    session = _session(project)
    try:
        res = await tools.run(session, _call("open", url="index.html"))
        assert res.ok, res.error
        assert res.output.startswith('Page: "Fake" index.html')
        asked = fake_browser.read_text()
        assert "Fetch.enable" in asked and "Fetch.continueRequest" in asked  # the first request waited too
        res = await tools.run(session, _call("open", url="broken.html"))
        assert "1 new console error: read with action console." in res.output
        res = await tools.run(session, _call("console"))
        assert res.output.startswith("exception: ReferenceError: missing is not defined (broken.html line 3)")
        assert DATA_NOTE in res.output
        assert (await tools.run(session, _call("console"))).output == "No errors, warnings or exceptions since the last read."
        refused = await tools.run(session, _call("open", url="https://example.com"))
        assert not refused.ok and "web tool" in (refused.error or "")
        state = tools.state("s1", available=True, enabled=True)
        assert state.running and [s.action for s in state.steps] == ["open", "open", "console", "console", "open"]
        assert state.tabs[0].url == "broken.html" and state.console
    finally:
        await tools.close_all()


async def test_a_model_that_sees_gets_the_picture_and_one_that_reads_gets_words(project: Path, fake_browser: Path, tmp_path: Path) -> None:
    tools = BrowserTools()
    session = _session(project)
    save = tmp_path / "files"
    try:
        await tools.run(session, _call("open", url="index.html"), save_dir=save)
        seen = await tools.run(session, _call("screenshot"), vision=True, save_dir=save)
        assert seen.ok and len(seen.attachments) == 1
        picture = seen.attachments[0]
        assert picture.kind == "image" and Path(picture.path).read_bytes().startswith(b"\x89PNG")
        assert (save / f"{picture.id}.json").is_file()  # so the interface can show it
        assert "attached" in seen.output
        read = await tools.run(session, _call("screenshot"), vision=False, save_dir=save)
        assert read.ok and read.attachments == []
        assert "one single colour" in read.output and '[1] button "Start"' in read.output
        assert "div#app at 0,0 1280x720" in read.output and DATA_NOTE in read.output
        assert "base64" not in read.output and "PNG" not in read.output
        state = tools.state("s1", available=True, enabled=True)
        assert state.screenshot_id and state.screenshot_id != picture.id
    finally:
        await tools.close_all()


async def test_assert_says_passed_or_failed(project: Path, fake_browser: Path) -> None:
    tools = BrowserTools()
    session = _session(project)
    try:
        assert (await tools.run(session, _call("assert", code="1 + 1 === 2"))).output == "PASSED: 1 + 1 === 2"
        failed = await tools.run(session, _call("assert", code="document.title === 'x'"))
        assert failed.output.startswith("FAILED: document.title === 'x'")
        assert tools.state("s1", available=True, enabled=True).checks[0] == "PASSED: 1 + 1 === 2"
    finally:
        await tools.close_all()


async def _ended(process: asyncio.subprocess.Process) -> bool:
    await asyncio.wait_for(process.wait(), 5)
    return process.returncode is not None


async def test_close_removes_the_profile_and_ends_the_browser(project: Path, fake_browser: Path) -> None:
    tools = BrowserTools()
    await tools.run(_session(project), _call("open", url="index.html"))
    profile, process = tools.profile_of("s1"), tools.process_of("s1")
    assert profile and profile.is_dir() and process and process.returncode is None
    assert Path.home() not in profile.parents or "harnass-browser-" in profile.name  # never the user's own
    res = await tools.run(_session(project), _call("close"))
    assert res.output == "Closed the browser and its profile."
    assert not profile.exists() and await _ended(process) and not tools.is_open("s1")


async def test_a_stopped_answer_closes_the_browser(project: Path, fake_browser: Path) -> None:
    tools = BrowserTools()
    await tools.run(_session(project), _call("open", url="index.html"))
    profile, process = tools.profile_of("s1"), tools.process_of("s1")
    stop = asyncio.Event()
    tools.close_on("s1", stop)
    stop.set()
    for _ in range(100):
        if not tools.is_open("s1") and profile and not profile.exists():  # the profile goes just after
            break
        await asyncio.sleep(0.05)
    assert not tools.is_open("s1") and profile and not profile.exists() and process and await _ended(process)
    assert tools.state("s1", available=True, enabled=True).steps[-1].said == "Closed because the answer was stopped."


async def test_a_call_that_is_cancelled_closes_the_browser(project: Path, fake_browser: Path) -> None:
    tools = BrowserTools()
    await tools.run(_session(project), _call("open", url="index.html"))
    profile = tools.profile_of("s1")
    waiting = asyncio.create_task(tools.run(_session(project), _call("wait", ms=5000)))
    await asyncio.sleep(0.2)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    for _ in range(100):
        if profile and not profile.exists():
            break
        await asyncio.sleep(0.05)
    assert not tools.is_open("s1") and profile and not profile.exists()


async def test_a_browser_nobody_uses_closes_by_itself(project: Path, fake_browser: Path) -> None:
    tools = BrowserTools(idle_seconds=0.3)
    await tools.run(_session(project), _call("open", url="index.html"))
    profile = tools.profile_of("s1")
    for _ in range(60):
        if not tools.is_open("s1") and profile and not profile.exists():  # the profile goes just after
            break
        await asyncio.sleep(0.05)
    assert not tools.is_open("s1") and profile and not profile.exists()


async def test_a_vision_model_is_known_by_its_engine() -> None:
    tools = BrowserTools()
    asked = 0

    async def models() -> list[LoadedModelInfo]:
        nonlocal asked
        asked += 1
        return [
            LoadedModelInfo(model_id="sees", provider=ProviderType.LLAMA_CPP, supports_vision=True),
            LoadedModelInfo(model_id="unknown", provider=ProviderType.LLAMA_CPP),
        ]

    assert await tools.sees_pictures("sees", models) is True
    assert await tools.sees_pictures("sees", models) is True and asked == 1
    assert await tools.sees_pictures("unknown", models) is False
    assert await tools.sees_pictures("gone", models) is False


# ---------------------------------------------------------------------------------------- the picture in the prompt


def _shot(folder: Path, name: str) -> Attachment:
    path = folder / name
    path.write_bytes(b"\x89PNG fake")
    return Attachment(id=name, name="browser.png", kind="image", mime="image/png", size=9, path=str(path))


def test_a_screenshot_reaches_a_model_after_the_results(tmp_path: Path) -> None:
    def step(number: int) -> list[ChatMessage]:
        call = ToolCall(id=f"c{number}", name="browser", arguments={"action": "screenshot"})
        return [
            ChatMessage(role="assistant", tool_calls=[call]),
            ChatMessage(role="tool", tool_call_id=call.id, name="browser", content="Screenshot, attached.", attachments=[_shot(tmp_path, f"p{number}")]),
        ]

    messages = [ChatMessage(role="user", content="look"), *step(1), *step(2), *step(3)]
    prompt = PromptAssembler.assemble(workspace_root=tmp_path, active_messages=messages)
    roles = [m["role"] for m in prompt.messages]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "tool", "user", "assistant", "tool", "user"]
    last = prompt.messages[-1]["content"]
    assert last[1]["type"] == "image_url" and last[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert all(isinstance(m["content"], str) for m in prompt.messages if m["role"] == "tool")
    # Anthropic wants the picture in the same message as the result
    payload = build_anthropic_payload(ProviderRequest(model_id="m", messages=prompt.messages))
    final = payload["messages"][-1]
    assert final["role"] == "user" and [b["type"] for b in final["content"]] == ["tool_result", "text", "image"]


def test_without_pictures_the_prompt_is_as_before(tmp_path: Path) -> None:
    messages = [ChatMessage(role="user", content="look"), ChatMessage(role="assistant", content="done")]
    prompt = PromptAssembler.assemble(workspace_root=tmp_path, active_messages=messages)
    assert [m["role"] for m in prompt.messages] == ["system", "user", "assistant"]


# ---------------------------------------------------------------------------------------- measuring


def test_the_measure_report() -> None:
    raw = {
        "nav": {"dom": 120.4, "load": 180.2, "response": 30, "bytes": 20480},
        "paint": {"first-contentful-paint": 95.0},
        "frames": [16.7] * 95 + [60.0, 70.0, 16.6, 16.8, 16.7],
        "start": 1000.0,
        "long": [[200.0, 80.0], [1500.0, 120.0]],
        "glContexts": 1,
        "glErrors": {"1282": 12},
        "lost": 0,
        "heap": [12 * 2**20, 16 * 2**20, 2**31],
        "resources": 4,
        "renderer": "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero) (0x0000C0DE)), SwiftShader driver)",
    }
    text = report(raw, 2000)
    lines = text.splitlines()
    assert lines[0].startswith(f"{SOFTWARE_NOTE} (ANGLE (Google") and "not a real graphics card" in lines[0]
    assert lines[1] == "Load: DOM ready 120 ms, load 180 ms, first contentful paint 95 ms, 4 files, 20 KB"
    assert lines[2].startswith("Frames over 2.0 s: 100 frames, 56.6 fps on average; frame time p50 16.7 ms, p95 16.7 ms, p99 60.0 ms")
    assert "longest 70.0 ms; 2 frames over 50 ms." in lines[2]
    assert lines[3] == (
        "Main thread: 2 long tasks over 50 ms since the page opened, 1 of them while measuring; longest 120 ms, "
        "200 ms blocked in all, 70 ms of blocking time while measuring."
    )
    assert lines[4] == "JS heap: 12.0 MB used of 16.0 MB."
    assert lines[5] == "WebGL: 1 context, errors: INVALID_OPERATION x12."
    assert "fps" not in report({"frames": [], "long": []}, 1000) or "drew 0 frames" in report({"frames": [], "long": []}, 1000)


# ---------------------------------------------------------------------------------------- with the real browser of this computer

_PAGE = """<!doctype html><title>Test page</title>
<button id="go" onclick="document.getElementById('out').textContent = 'clicked ' + (++window.n)">Start</button>
<input id="name" placeholder="Your name">
<p id="out">waiting</p>
<canvas id="c" width="200" height="200"></canvas>
<script>
window.n = 0;
console.error("boom from the page");
const ctx = document.getElementById("c").getContext("2d");
let x = 0;
(function draw() { ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, 200, 200); ctx.fillStyle = "#c00"; ctx.fillRect(x++ % 180, 80, 20, 20); requestAnimationFrame(draw); })();
</script>"""


@pytest.fixture
def real_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HARNASS_BROWSER")
    if os.environ.get("HARNASS_NO_PAGE_CHECK") or find_browser() is None:
        pytest.skip("no browser here that can be started hidden")


async def test_with_the_real_browser(project: Path, real_browser: None) -> None:
    (project / "page.html").write_text(_PAGE)
    tools = BrowserTools()
    session = _session(project)
    try:
        opened = await tools.run(session, _call("open", url="page.html"))
        if not opened.ok and "did not start" in (opened.error or ""):
            pytest.skip("this browser cannot be started hidden here")
        assert opened.ok, opened.error
        assert opened.output.startswith('Page: "Test page" page.html') and "1 new console error" in opened.output
        console = await tools.run(session, _call("console"))
        assert "error: boom from the page" in console.output
        dom = await tools.run(session, _call("dom"))
        assert '[1] button "Start"' in dom.output and "[2] input[text]" in dom.output
        clicked = await tools.run(session, _call("click", target="1"))
        assert clicked.ok and 'Clicked button#go "Start"' in clicked.output
        await tools.run(session, _call("click", target="Start"))
        assert (await tools.run(session, _call("assert", code="document.getElementById('out').textContent === 'clicked 2'"))).output.startswith("PASSED")
        typed = await tools.run(session, _call("type", target="#name", text="Arpit"))
        assert 'It now holds "Arpit"' in typed.output
        styles = await tools.run(session, _call("styles", target="#out", value="display,color"))
        assert "display: block" in styles.output
        measured = await tools.run(session, _call("measure", ms=1500))
        assert measured.output.startswith(SOFTWARE_NOTE), measured.output.splitlines()[0]
        fps = float(measured.output.split(" fps on average")[0].rsplit(" ", 1)[1])
        assert fps > 5
        read = await tools.run(session, _call("screenshot"), vision=False)
        assert '"Test page"' in read.output
        blocked = await tools.run(session, _call("assert", code="fetch('https://example.com/').then(() => false, () => true)"))
        assert blocked.output.startswith("PASSED")
    finally:
        await tools.close_all()


# ---------------------------------------------------------------------------------------- the panel


async def test_the_panel_reads_what_the_browser_did_and_can_close_it(project: Path, fake_browser: Path, tmp_path: Path) -> None:
    import httpx

    from harnass.server import create_app

    config = HarnessConfig(workspace_root=project, global_config_dir=tmp_path / "g", auto_index_graph=False)
    app = create_app(config)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            sid = (await client.post("/sessions", json={"workspace_root": str(project), "active_model_id": "m"})).json()["id"]
            empty = (await client.get(f"/sessions/{sid}/browser")).json()
            assert empty["available"] is True and empty["enabled"] is False and empty["running"] is False
            browsers: BrowserTools = app.state.bundle.browsers
            res = await browsers.run(_session(project).model_copy(update={"id": sid}), _call("open", url="index.html"))
            assert not res.ok and "switched off" in (res.error or "")  # the setting decides
            config.browser_tool = True
            await browsers.run(_session(project).model_copy(update={"id": sid}), _call("open", url="index.html"))
            state = (await client.get(f"/sessions/{sid}/browser")).json()
            assert state["running"] and state["tabs"] == [{"title": "Fake", "url": "index.html", "current": True}]
            profile = browsers.profile_of(sid)
            closed = (await client.post(f"/sessions/{sid}/browser/close")).json()
            assert closed["running"] is False and closed["steps"][-1]["said"] == "Closed by you."
            assert profile and not profile.exists()
            assert (await client.get("/sessions/nobody/browser")).status_code == 404


# ---------------------------------------------------------------------------------------- in a whole answer


@pytest.mark.parametrize("vision", [True, False])
async def test_a_model_drives_the_browser_in_an_answer(tmp_path: Path, fake_browser: Path, vision: bool) -> None:
    from harnass.engine.loop import AgentLoop
    from harnass.storage import SessionStore
    from harnass.tools import build_phase2_bundle
    from harnass.tools.registry import attach_phase2_tools
    from tests.test_code_accuracy_v064 import _ScriptedAdapter

    class Adapter(_ScriptedAdapter):
        async def list_models(self) -> list[LoadedModelInfo]:
            return [LoadedModelInfo(model_id="demo-model", provider=ProviderType.OPENAI_COMPAT, supports_vision=vision)]

    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "index.html").write_text("<h1>Hi</h1>")
    config = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / "cfg", browser_tool=True, page_check=False)
    layout = WorkspaceLayout(ws, config.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    bundle = build_phase2_bundle(config, layout, auto_allow_workspace_edits=True)
    await bundle.initialize()
    adapter = Adapter([
        {"tool_calls": [{"id": "b1", "name": "browser", "arguments": {"action": "open", "url": "index.html"}}]},
        {"tool_calls": [{"id": "b2", "name": "browser", "arguments": {"action": "screenshot"}}]},
    ])  # fmt: skip
    try:
        session = await store.create_session(workspace_root=ws, provider=ProviderType.OPENAI_COMPAT, active_model_id="demo-model")
        loop = AgentLoop(config=config, layout=layout, store=store, adapter=adapter)
        attach_phase2_tools(loop, lambda: session, bundle, store, cancel_event=asyncio.Event())
        events = [event async for event in loop.run_turn(session=session, user_text="Look at the page")]
        assert "browser" in [t["function"]["name"] for t in adapter.requests[0].tools]
        results = [e.data for e in events if e.type == "tool_result"]
        assert [r["ok"] for r in results] == [True, True], results
        last = adapter.requests[2].messages
        pictures = [m for m in last if isinstance(m["content"], list) and any(p.get("type") == "image_url" for p in m["content"])]
        assert len(pictures) == (1 if vision else 0)
        said = next(m["content"] for m in last if m["role"] == "tool" and m.get("tool_call_id") == "b2")
        assert ("attached" in said) is vision and ("In words" in said) is not vision
        assert bundle.browsers.is_open(session.id)
    finally:
        await bundle.close()
        await store.close()
    assert not bundle.browsers.is_open(session.id)
