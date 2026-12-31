"""The browser as a step of the checks of finished work, and what its measurements are worth."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from harnass.config import USER_SETTINGS, HarnessConfig, ProviderType
from harnass.engine import page_check, verification
from harnass.engine.finish_checks import NO_BROWSER, FinishChecks, _Found
from harnass.engine.page_check import PageReport
from harnass.engine.rule_check import Rule, RuleBook
from harnass.models import SessionInfo, StreamEvent, ToolCall
from harnass.runtime import devtools
from harnass.storage import WorkspaceLayout
from harnass.tools.browser import SOFTWARE_NOTE, BrowserTools, Findings, rendering_note
from tests.test_browser_tool import fake_browser, project  # noqa: F401  fixtures

SWIFTSHADER = "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero) (0x0000C0DE)), SwiftShader driver)"
IRIS = "ANGLE (Intel, Intel(R) Iris(R) Xe Graphics (0x000046A8) Direct3D11 vs_5_0 ps_5_0, D3D11)"


def _session(root: Path) -> SessionInfo:
    return SessionInfo(id="s1", workspace_root=str(root), title="t", provider=ProviderType.LLAMA_CPP, active_model_id="m")


def _call(action: str, **arguments: Any) -> ToolCall:
    return ToolCall(id=f"c-{action}", name="browser", arguments={"action": action, **arguments})


# ---------------------------------------------------------------------------------------- what drew the frames


@pytest.mark.parametrize("renderer", [SWIFTSHADER, "llvmpipe (LLVM 15.0.7, 256 bits)", "Microsoft Basic Render Driver"])
def test_software_drawing_is_called_an_estimate(renderer: str) -> None:
    said = rendering_note({"renderer": renderer})
    assert said.startswith(SOFTWARE_NOTE) and "headless estimate" in said and "not a real graphics card" in said
    assert "was asked for" not in said
    assert "fell back" not in said and "drew in software" in rendering_note({"renderer": renderer, "gpu_asked": True})


def test_a_graphics_card_is_named() -> None:
    said = rendering_note({"renderer": IRIS})
    assert said.startswith("Rendering: graphics card (ANGLE (Intel, Intel(R) Iris(R) Xe Graphics") and "real GPU" in said
    assert len(said) < 260  # a long renderer name is cut


def test_without_webgl_nobody_knows() -> None:
    assert rendering_note({}).startswith("Rendering: unknown")
    assert rendering_note({"gpu": "Intel(R) Iris(R) Xe Graphics"}).endswith("This computer has Intel(R) Iris(R) Xe Graphics.")


async def test_the_browser_draws_in_software_unless_the_graphics_card_is_wanted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[tuple[str, ...]] = []

    async def start(*args: str, **_: Any) -> None:
        started.append(args)
        raise OSError("not really")

    monkeypatch.setattr(devtools.asyncio, "create_subprocess_exec", start)
    for gpu in (False, True):
        with pytest.raises(OSError):
            async with devtools.hidden_browser("chrome", gpu=gpu):
                pass
    software, card = started
    assert set(devtools.SOFTWARE_FLAGS) <= set(software) and not set(devtools.GPU_FLAGS) & set(software)
    assert set(devtools.GPU_FLAGS) <= set(card) and not set(devtools.SOFTWARE_FLAGS) & set(card)
    assert "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1" in card  # still no internet


async def test_measure_names_the_drawing_and_takes_the_heap_from_the_browser(project: Path, fake_browser: Path) -> None:
    tools = BrowserTools(gpu=lambda: True)
    session = _session(project)
    try:
        await tools.run(session, _call("open", url="game/index.html"))
        measured = await tools.run(session, _call("measure", ms=500))
        lines = measured.output.splitlines()
        assert lines[0].startswith(SOFTWARE_NOTE) and "The graphics card was asked for" in lines[0]
        assert "JS heap: 3.0 MB used of 4.0 MB." in lines
        assert any(line.startswith("Main thread: 1 long tasks") and "40 ms of blocking time" in line for line in lines)
        assert tools.findings("s1").gl == ["WebGL: 1 context, errors: INVALID_OPERATION x3."]
        asked = fake_browser.read_text()
        assert "Performance.getMetrics" in asked and "SystemInfo.getInfo" in asked
        assert not measured.attachments  # a measurement is words, also for a model that sees
    finally:
        await tools.close_all()


# ---------------------------------------------------------------------------------------- what the browser found


async def test_findings_are_about_the_page_loaded_last(project: Path, fake_browser: Path) -> None:
    (project / "lost.html").write_text("<script src='gone.js'></script>")
    tools = BrowserTools()
    session = _session(project)
    try:
        await tools.run(session, _call("open", url="broken.html"))
        await tools.run(session, _call("assert", code="window.ready === true"))
        found = tools.findings("s1")
        assert found.used and found.console == ["exception: ReferenceError: missing is not defined (broken.html line 3)"]
        assert found.problems == [found.console[0], "assert failed: window.ready === true"]
        await tools.run(session, _call("open", url="lost.html"))
        found = tools.findings("s1")
        assert found.console == [] and found.network == ["failed gone.js: net::ERR_FILE_NOT_FOUND"]
        assert "request failed gone.js: net::ERR_FILE_NOT_FOUND" in found.problems
        await tools.run(session, _call("assert", code="1 + 1 === 2"))
        assert found.asserts == {"window.ready === true": False, "1 + 1 === 2": True} and found.passed == 1
        state = tools.state("s1", available=True, enabled=True)
        assert state.network == ["failed gone.js: net::ERR_FILE_NOT_FOUND"]
        tools.clear_findings("s1")
        assert tools.findings("s1") == Findings()  # a new message begins
        assert tools.state("s1", available=True, enabled=True).network  # the panel keeps it
    finally:
        await tools.close_all()


def test_a_request_the_app_blocked_is_no_mistake_of_the_page() -> None:
    found = Findings(network=["blocked https://cdn.example/x.js: only the project and allowed local servers can be reached"])
    assert found.problems == []


# ---------------------------------------------------------------------------------------- in the checks of finished work


def _checks(project: Path, tmp_path: Path, tools: BrowserTools | None, **settings: Any) -> FinishChecks:
    config = HarnessConfig(workspace_root=project, global_config_dir=tmp_path / "g", **{"page_check": False, **settings})
    layout = WorkspaceLayout(project, config.global_config_dir)
    layout.ensure_initialized()
    return FinishChecks(config, layout, _session(project), browser=tools)


async def _look(checks: FinishChecks, message: str = "Make the page") -> list[Any]:
    checks.begin(message)
    checks.after_change(["index.html"])
    return [seen async for seen in checks.look()]


def _tests(seen: list[Any]) -> list[dict[str, Any]]:
    return [e.data for e in seen if isinstance(e, StreamEvent) and e.type == "test_check"]


async def test_at_deep_what_the_browser_found_goes_back_to_the_model(project: Path, fake_browser: Path, tmp_path: Path) -> None:
    tools = BrowserTools()
    checks = _checks(project, tmp_path, tools, browser_tool=True, browser_evidence=True)
    try:
        checks.begin("Make the page")
        await tools.run(_session(project), _call("open", url="broken.html"))
        checks.after_change(["index.html"])
        seen = [one async for one in checks.look()]
        notes = [one for one in seen if not isinstance(one, StreamEvent)]
        assert len(notes) == 1 and notes[0].for_user == "Checked in the browser: 1 problem"
        assert "- exception: ReferenceError: missing is not defined (broken.html line 3)" in notes[0].for_model
        assert "seen before your last change" in notes[0].for_model  # the file changed after the look
        assert tools.state("s1", available=True, enabled=True).verdict.startswith("Checked in the browser: 1 problem")
    finally:
        await tools.close_all()


async def test_at_deep_a_clean_look_is_a_passed_check(project: Path, fake_browser: Path, tmp_path: Path) -> None:
    tools = BrowserTools()
    checks = _checks(project, tmp_path, tools, browser_tool=True, browser_evidence=True)
    try:
        checks.begin("Make the page")
        checks.after_change(["index.html"])
        await tools.run(_session(project), _call("open", url="index.html"))
        await tools.run(_session(project), _call("assert", code="1 + 1 === 2"))
        await tools.run(_session(project), _call("measure", ms=500))
        seen = [one async for one in checks.look()]
        assert _tests(seen), seen
        assert _tests(seen)[-1]["for_user"] == "Checked in the browser: 1 assert passed, no console errors and no failed requests, measured"
        assert _tests(seen)[-1]["detail"].startswith(SOFTWARE_NOTE)
        assert not [one for one in seen if not isinstance(one, StreamEvent)]
    finally:
        await tools.close_all()


async def test_below_deep_the_browser_is_no_check(project: Path, fake_browser: Path, tmp_path: Path) -> None:
    tools = BrowserTools()
    checks = _checks(project, tmp_path, tools, browser_tool=True, browser_evidence=False)
    try:
        checks.begin("Make the page")
        await tools.run(_session(project), _call("open", url="broken.html"))
        checks.after_change(["index.html"])
        assert [one async for one in checks.look()] == []
    finally:
        await tools.close_all()


async def test_without_a_browser_the_step_is_skipped_and_said_so(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HARNASS_BROWSER", "off")
    checks = _checks(project, tmp_path, BrowserTools(), browser_tool=True, browser_evidence=True)
    seen = await _look(checks)
    assert _tests(seen) == [{"good": True, "outcome": "not_checked", "for_user": NO_BROWSER}]
    assert _tests(await _look(checks)) == [{"good": True, "outcome": "not_checked", "for_user": NO_BROWSER}]  # each message


async def test_a_project_without_a_page_or_a_server_has_no_browser_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HARNASS_BROWSER", "off")
    root = tmp_path / "lib"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n")
    checks = _checks(root, tmp_path, BrowserTools(), browser_tool=True, browser_evidence=True)
    checks.begin("go")
    checks.after_change(["a.py"])
    assert _tests([one async for one in checks.look()]) == []


async def test_the_app_opens_the_dev_server_when_the_model_did_not_look(project: Path, fake_browser: Path, tmp_path: Path) -> None:
    tools = BrowserTools(lambda session_id: {5173})
    checks = _checks(project, tmp_path, tools, browser_tool=True, browser_evidence=True)
    try:
        seen = await _look(checks)
        labels = [e.data["label"] for e in seen if isinstance(e, StreamEvent) and e.type == "status"]
        assert labels == ["Opening the dev server at port 5173 in the browser"]
        assert "Page.navigate http://127.0.0.1:5173/" in fake_browser.read_text()
        assert _tests(seen)[-1]["for_user"] == "Checked in the browser: no console errors and no failed requests"
        assert tools.state("s1", available=True, enabled=True).steps[-1].action == "open"  # the panel shows it
    finally:
        await tools.close_all()


async def test_with_the_browser_switched_off_the_app_does_not_drive_it(
    project: Path, fake_browser: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def good(root: Path, page: str, program: str | None = None) -> PageReport:
        return PageReport(page, [])

    monkeypatch.setattr(page_check, "look", good)
    tools = BrowserTools(lambda session_id: {5173}, enabled=lambda: False)
    for settings in ({"browser_tool": False, "page_check": False}, {"browser_tool": False, "page_check": True}):
        checks = _checks(project, tmp_path, tools, browser_evidence=True, **settings)
        seen = await _look(checks)
        assert [e["for_user"] for e in _tests(seen)] == (["Opened index.html: it runs without a mistake"] if settings["page_check"] else [])
    assert not tools.is_open("s1") and not fake_browser.exists()  # the page check alone looked


async def test_stop_ends_the_browser_step(project: Path, fake_browser: Path, tmp_path: Path) -> None:
    tools = BrowserTools(lambda session_id: {5173})
    (project / "broken.html").unlink()
    checks = _checks(project, tmp_path, tools, browser_tool=True, browser_evidence=True)
    checks.begin("go")
    checks.after_change(["index.html"])
    checks.cancel.set()
    assert [one async for one in checks.look()] == []
    assert not tools.is_open("s1")


def test_a_note_from_the_browser_is_told_once() -> None:
    found = _Found("Checked in the browser: 1 problem", "x", ("error: boom",), False)
    assert found.sure is False  # the model may know better, for example when it tests an error on purpose


# ---------------------------------------------------------------------------------------- the levels and requirements


def test_deep_and_extreme_count_the_browser_and_fast_does_not() -> None:
    config = HarnessConfig(browser_evidence=False)
    assert verification.applied(config, verification.Level.DEEP).browser_evidence is True
    assert verification.applied(config, verification.Level.EXTREME).browser_evidence is True
    assert verification.applied(config, verification.Level.BALANCED) is config
    assert verification.applied(config.model_copy(update={"browser_evidence": True}), verification.Level.FAST).browser_evidence is False


def test_the_graphics_card_is_a_setting_and_the_step_is_not() -> None:
    from harnass.server.routes_settings import RuntimeSettingsResponse

    assert "browser_gpu" in USER_SETTINGS and "browser_evidence" not in USER_SETTINGS
    assert "browser_gpu" in RuntimeSettingsResponse.model_fields
    assert HarnessConfig().browser_gpu is False and HarnessConfig().browser_evidence is False


def test_an_assert_is_evidence_for_the_requirement_it_names(tmp_path: Path) -> None:
    book = RuleBook(tmp_path / "rules.json")
    book.rules = [Rule("The score shows in the top bar", id="R1"), Rule("Pressing space pauses the game", id="R2"), Rule("Saves to disk", id="R3")]
    changed = book.attach_browser({
        "document.querySelector('#hud').textContent.length > 0 /* R1 */": True,
        "window.game.paused === true && lastKey === 'space' && pressing": False,
        "document.querySelector('#save').textContent === 'x'": True,
    })  # fmt: skip
    assert changed == ["R1", "R2"]
    r1, r2, r3 = book.rules
    assert r1.own_status == "verified" and r1.evidence[-1].method == "browser"
    assert r2.own_status == "failed" and r2.evidence[-1].text.startswith("Browser assert failed: window.game.paused")
    assert r3.evidence == []  # words of the page's code alone are not enough


async def test_a_cancelled_dev_server_look_closes_the_browser(project: Path, fake_browser: Path) -> None:
    tools = BrowserTools(lambda session_id: {5173})
    task = asyncio.ensure_future(tools.run(_session(project), _call("open", url="http://127.0.0.1:5173/")))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(100):
        if not tools.is_open("s1"):
            break
        await asyncio.sleep(0.05)
    assert not tools.is_open("s1")
