"""The engine trial of benchmarks/browser: that it starts, asks, compares, writes down and cleans up as it should.

No browser is started here. `benchmarks/browser/stand_in.py` takes the place of all three engines, so these tests say nothing
about what an engine can do. That shows only the trial itself, on GitHub's machines.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import pytest

from benchmarks.browser import app_tool, compare, files, kit, questions, report, stand_in, start, system, trial, ways_out
from benchmarks.browser.book import BEGIN, END, Book, block, from_log
from benchmarks.browser.gate import Gate
from benchmarks.browser.server import Site
from benchmarks.browser.steps import PAGES, TOPICS, Step
from harnass.engine.tool_schemas import BROWSER_ACTIONS
from harnass.runtime.devtools import BrowserError

REPO = Path(__file__).parent.parent
HERE = REPO / "benchmarks" / "browser"
not_on_windows = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in is a script, which Windows does not start")


# ---------------------------------------------------------------------------------------- pages and steps


def test_twelve_pages_try_every_action_and_every_topic() -> None:
    steps = [step for page in PAGES.values() for step in page.steps]
    assert len(PAGES) == 12
    assert {step.action for step in steps} == set(BROWSER_ACTIONS)
    assert {step.about for step in steps if step.about} == set(TOPICS)


def test_every_page_begins_with_open_and_is_there() -> None:
    for name, page in PAGES.items():
        first = page.steps[0]
        assert first.action == "open", name
        opened = [step.args["url"].split("?")[0] for step in page.steps if step.args.get("url") and "{" not in step.args["url"].split("?")[0]]
        assert all((HERE / "pages" / url).is_file() for url in opened), name
    assert (HERE / "pages" / "app" / "plain.html").is_file()


def test_the_pages_ask_nobody_on_the_internet() -> None:
    places = [file for folder in ("pages", "probes") for file in (HERE / folder).rglob("*") if file.suffix in (".html", ".js")]
    found = {host for file in places for host in re.findall(r"(?:https?|wss?|stun|turn):(?://)?([\w.-]+)", file.read_text("utf-8"))}
    assert {host for host in found if not host.endswith(".invalid")} <= {"127.0.0.1", "localhost", ""}


# ---------------------------------------------------------------------------------------- the comparison


def _done(text: str, ok: bool = True, **more: Any) -> dict[str, Any]:
    return {"page": "text", "number": 0, "action": "open", "text": text, "ok": ok, **more}


@pytest.mark.parametrize(
    ("ours", "theirs", "word", "more"),
    [
        (_done('Page: "A" http://127.0.0.1:4711/x'), _done('Page: "A" http://127.0.0.1:815/x'), "same", {}),
        (_done("View 800x600, scrolled to 0,0 of 800x600. x"), _done("View 1280x720, scrolled to 0,0 of 1280x900. x"), "same", {"sizes_differ": True}),
        (_done("Clicked.", proof="FAILED: x"), _done("Clicked.", proof=True), "different", {"wrong_without_an_error": True}),
        (_done("It is not there.", ok=False), _done("Clicked."), "no", {}),
        (_done("Clicked."), _done("It is not there.", ok=False), "different", {"wrong_without_an_error": False}),
        (_done("one"), _done("two"), "different", {}),
    ],
)
def test_the_verdict_on_one_step(ours: dict[str, Any], theirs: dict[str, Any], word: str, more: dict[str, Any]) -> None:
    assert compare.verdict(ours, theirs) == {"verdict": word, **more}


def test_numbers_of_a_measurement_are_no_difference() -> None:
    def said(frames: int, kind: str = "software") -> str:
        return f"Rendering: {kind} (x)\nFrames over 1.0 s: {frames} frames, 60.0 fps on average\nWebGL: 1 context, no errors."

    assert compare.plain("measure", said(60), sizes=False) == compare.plain("measure", said(31), sizes=False)
    assert compare.plain("measure", said(60), sizes=False) != compare.plain("measure", said(2), sizes=False)
    assert compare.plain("measure", said(60), sizes=False) != compare.plain("measure", said(60, "unknown"), sizes=False)


def _good(step: Step) -> dict[str, Any]:
    """What a browser that does everything right would give back."""
    text = ("FAILED: x" if step.wrong else "PASSED: x") if step.action == "assert" else "fine"
    return {"action": step.action, "ok": step.action == "assert" or not step.wrong, "text": text, **({"proof": True} if step.proof else {})}


def _run(**changed: dict[str, Any]) -> list[dict[str, Any]]:
    steps = [{"page": name, "number": number, **_good(step)} for name, page in PAGES.items() for number, step in enumerate(page.steps)]
    return [step | changed.get(f"{step['page']}_{step['number']}", {}) for step in steps]


def test_lightpanda_goes_on_only_when_all_five_topics_are_the_same() -> None:
    judged = compare.judge(compare.compare({"full": _run(), "full again": _run(), "lightpanda": _run()}))
    assert judged["go_on"] is True and set(judged["topics"]) == set(TOPICS)
    one_off = compare.compare({"full": _run(), "lightpanda": _run(form_2={"proof": "FAILED: x"})})
    judged = compare.judge(one_off)
    assert judged["go_on"] is False and judged["why"] == "not the same: forms"
    assert judged["wrong_without_an_error"] == ["form 2 type"]
    assert one_off["actions"]["type"]["lightpanda"] == "different" and one_off["actions"]["open"]["lightpanda"] == "same"


def test_what_lightpanda_never_claimed_does_not_count() -> None:
    number = next(i for i, step in enumerate(PAGES["game"].steps) if step.action == "drag")
    compared = compare.compare({"full": _run(), "lightpanda": _run(**{f"game_{number}": {"ok": False, "text": "no"}})})
    assert compared["actions"]["drag"]["lightpanda"] == "no" and compare.judge(compared)["go_on"] is True


def test_where_chrome_itself_wavers_or_fails_nothing_is_decided() -> None:
    wavers = compare.compare({"full": _run(), "full again": _run(form_2={"text": "other"}), "lightpanda": _run()})
    assert wavers["unsteady"] == ["form 2 type"] and compare.judge(wavers)["go_on"] is None
    fails = compare.compare({"full": _run(form_2={"proof": "FAILED: x"}), "lightpanda": _run()})
    assert fails["yardstick_failed"] == ["form 2 type: FAILED: x"] and compare.judge(fails)["go_on"] is None
    assert compare.judge(compare.compare({"full": _run()}))["go_on"] is None
    assert "error" in compare.compare({"lightpanda": _run()})


def test_a_page_that_broke_off_counts_as_no() -> None:
    compared = compare.compare({"full": _run(), "lightpanda": [step for step in _run() if step["page"] != "app" or step["number"] < 2]})
    assert compare.judge(compared)["go_on"] is False
    assert any("app 2 dom: no" in line for line in compare.judge(compared)["topics"]["text"]["not_the_same"])
    left_out = compare.compare({"full": _run(), "lightpanda": [step for step in _run() if step["page"] != "app"]})
    assert compare.judge(left_out)["go_on"] is None and compare.judge(left_out)["why"] == "not tried: app"


# ---------------------------------------------------------------------------------------- the book


async def test_a_slow_or_broken_question_never_stops_the_others(tmp_path: Path) -> None:
    async def breaks() -> None:
        raise KeyError("lost")

    async def answers() -> dict[str, int]:
        return {"mb": 3}

    book = Book(tmp_path, minutes=5)
    await book.ask("b.full", breaks, 5)
    await book.ask("b.shell", lambda: asyncio.sleep(30), 0.05)
    assert await book.ask("b.lightpanda", answers, 5) == {"mb": 3}
    said = json.loads((tmp_path / "results.json").read_text())["answers"]["b"]
    assert said["full"]["error"].startswith("KeyError") and "breaks" in " ".join(said["full"]["where"])
    assert said["shell"]["error"].startswith("not finished after") and said["lightpanda"] == {"mb": 3}
    book.end = 0
    await book.ask("c", answers, 5)
    assert "time of the whole trial was up" in book.said["answers"]["c"]["error"] and len(book.said["trouble"]) == 3


def test_the_result_can_be_read_back_out_of_a_log(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    steps = [{"page": "text", "number": 0, "text": "the same words"}]
    said = {"answers": {"a": {"runs": {"full": {"steps": steps}, "shell": {"steps": [dict(steps[0])]}}}}, "note": "ü ::error::"}
    text = block(said)
    assert text.startswith("::stop-commands::") and text.count("the same words") == 1
    log = "\n".join(f"2027-01-01T08:00:00.0000000Z {line}" for line in ["before", *text.splitlines(), "after"])
    assert from_log(log) == said and BEGIN in log and END in log


def test_without_a_result_every_table_says_that_nothing_ran() -> None:
    text = trial.tables([])
    assert text.count("not run yet") > 100 and "no answer" not in text
    for action in BROWSER_ACTIONS:
        assert f"| {action} | not run yet |" in text


# ---------------------------------------------------------------------------------------- files


def test_every_system_has_its_file_and_windows_no_lightpanda() -> None:
    assert len(files.all_builds()) == 14
    assert files.build_of("lightpanda", "windows-x64") is None
    shell = files.build_of("shell", "windows-x64")
    assert shell is not None and shell.url.endswith("/win64/chrome-headless-shell-win64.zip")
    assert shell.program == "chrome-headless-shell-win64/chrome-headless-shell.exe"


def _zip(place: Path, name: str = "top/program", *, link: bool = True) -> Path:
    with zipfile.ZipFile(place, "w") as pack:
        program = zipfile.ZipInfo(name)
        program.external_attr = 0o100755 << 16
        pack.writestr(program, "run me")
        pack.writestr(zipfile.ZipInfo("top/notes.txt"), "read me")
        if link:
            pointer = zipfile.ZipInfo("top/current")
            pointer.external_attr = 0o120777 << 16
            pack.writestr(pointer, "program")
    return place


@pytest.mark.skipif(sys.platform == "win32", reason="links and the mark of programs are things of Linux and macOS")
def test_unpacking_keeps_links_and_the_mark_of_programs(tmp_path: Path) -> None:
    files.unpack(_zip(tmp_path / "a.zip"), tmp_path / "out")
    top = tmp_path / "out" / "top"
    assert (top / "program").stat().st_mode & 0o111 and not (top / "notes.txt").stat().st_mode & 0o111
    assert (top / "current").is_symlink() and (top / "current").read_text() == "run me"


@pytest.mark.parametrize("name", ["../out.txt", "/out.txt", "top/../../out.txt", "C:/out.txt", "top\\..\\out.txt"])
def test_nothing_is_unpacked_outside_its_folder(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="outside its folder"):
        files.unpack(_zip(tmp_path / "a.zip", name, link=False), tmp_path / "out")
    assert not (tmp_path / "out.txt").exists()


def test_checksums_come_in_the_shape_of_the_apps_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "web").mkdir()
    _zip(tmp_path / "web" / "shell.zip")
    monkeypatch.setattr(files, "_digests", dict)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with Site(tmp_path / "web") as site:
        good = files.Build("shell", "linux-x64", f"{site.address}/shell.zip", "top/program")
        monkeypatch.setattr(files.time, "sleep", lambda _: None)
        gone = files.Build("full", "linux-x64", f"{site.address}/gone.zip", "x")
        found = files.look_at_all([gone, good])
    facts = found["files"]["shell.zip"]
    assert facts["program_is_there"] and facts["zip"]["top"] == ["top"] and facts["zip"]["links"] == {"top/current": "program"}
    assert found["pins"]["chromium"]["builds"]["linux-x64"] == {key: facts[key] for key in ("url", "size", "sha256", "program")}
    assert len(found["errors"]) == 1 and "gone.zip" in found["errors"][0]
    assert facts["sha256"] in report.files_document(found)


# ---------------------------------------------------------------------------------------- the gate


def _ask(url: str, proxy: str = "") -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": f"http://{proxy}"} if proxy else {}))
    opener.open(url, timeout=5).read()


def test_a_visit_round_the_gate_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    saw = {"fetch": "ok: 200", "image": "ok: load", "websocket": "failed: the socket failed", "missing_name": "ok: 502"}
    with Site(HERE / "probes") as probes, ways_out._Servers(probes) as servers, Gate() as gate:
        _ask(servers.address("a"), gate.address)
        _ask(f"{servers.other.address}/seen/fetch", gate.address)
        assert ways_out.judge_ways({"fetch": "ok: 200"}, gate, servers)["nothing_went_round"] is True
        _ask(f"{servers.other.address}/seen/image")
        found = ways_out.judge_ways(saw, gate, servers)
    assert {way: facts["came"] for way, facts in found["ways"].items()} == {
        "page": "through the gate", "fetch": "through the gate", "image": "round the gate", "websocket": "nowhere", "missing_name": "nowhere",
    }  # fmt: skip
    assert found["nothing_went_round"] is False and found["strangers"] == {"other": 1}


def test_the_gate_leads_to_this_computer_only_and_can_ask_for_a_password() -> None:
    with Site() as site, Gate("a:b") as gate:
        for head in ("", "Proxy-Authorization: Basic YTpi\r\n"):
            with socket.create_connection(("127.0.0.1", gate.server_address[1]), 5) as visit:
                visit.sendall(f"CONNECT localhost:{site.port} HTTP/1.1\r\n{head}\r\n".encode())
                assert visit.recv(100).split(b" ")[1] == (b"200" if head else b"407")
        with socket.create_connection(("127.0.0.1", gate.server_address[1]), 5) as visit:
            visit.sendall(b"GET http://example.invalid/ HTTP/1.1\r\nProxy-Authorization: Basic YTpi\r\n\r\n")
            assert visit.recv(100).split(b" ")[1] == b"502"
    assert [entry["known"] for entry in gate.came] == [False, True, True]


# ---------------------------------------------------------------------------------------- starting, with the stand-in


@pytest.fixture
def program(tmp_path: Path) -> Path:
    return stand_in.write_program(tmp_path / "browsers" / "engine")


@not_on_windows
@pytest.mark.parametrize("way", ["port", *start.PIPE_WAYS])
async def test_two_pages_over_one_connection(way: str, program: Path) -> None:
    with Site(HERE / "pages") as pages:
        async with start.chromium(program, way=way) as engine:
            tabs = [await engine.tab(), await engine.tab(await engine.space())]
            assert await asyncio.gather(kit.show(tabs[0], f"{pages.address}/text.html"), kit.show(tabs[1], f"{pages.address}/form.html")) == [True, True]
            assert [await tab.evaluate("document.title") for tab in tabs] == ["Plain text", "Order tea"]
        with pytest.raises(BrowserError, match="closed the connection"):
            await tabs[0].send("Page.enable")
    assert engine.process.returncode is not None


@not_on_windows
async def test_threads_can_wait_for_the_pipe_as_well(program: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The second way for Windows, tried here with the pipe of this system."""

    async def by_threads(hear: Any, ask: Any) -> Any:
        with hear, ask:
            return start.connect_by_threads(os.dup(hear.fileno()), os.dup(ask.fileno()))

    monkeypatch.setattr(start, "_connect_pipe", by_threads)
    async with start.chromium(program) as engine:
        tab = await engine.tab()
        big = "x" * 300_000
        assert await tab.evaluate(f"'{big}'.repeat(4).length + '{big}'") == f"{4 * len(big)}{big}"
    assert engine.link.ended.is_set()


@not_on_windows
async def test_a_program_that_does_not_start_says_why(tmp_path: Path) -> None:
    bad = tmp_path / "bad"
    bad.write_text("#!/bin/sh\necho 'No usable sandbox!' >&2\nexit 133\n")
    bad.chmod(0o755)
    for way in ("port", *start.PIPE_WAYS):
        with pytest.raises(BrowserError, match="code 133.*No usable sandbox"):
            async with start.chromium(bad, way=way):
                pass


@not_on_windows
@pytest.mark.parametrize("run", ["shell", "shell over a pipe", "lightpanda"])
async def test_the_apps_tool_drives_each_engine(run: str, program: Path, tmp_path: Path) -> None:
    before = app_tool.app_browser.find_browser, app_tool.app_browser.hidden_browser
    steps: list[dict[str, Any]] = []
    await app_tool.one_page("menu", run, program, {"app": "http://127.0.0.1:9/", "sockets": 9}, tmp_path / "pictures", steps.append)
    assert [step["action"] for step in steps] == [step.action for step in PAGES["menu"].steps]
    assert steps[0]["ok"] and steps[0]["text"] == 'Page: "Hover menu" menu.html' and steps[0]["proof"] is True
    assert (app_tool.app_browser.find_browser, app_tool.app_browser.hidden_browser) == before


@not_on_windows
async def test_the_pipe_opens_no_port_and_the_port_is_seen(program: Path) -> None:
    with Site(HERE / "pages") as pages, Site() as probes:
        kit_here = kit.Kit(program.parent, {"shell": program}, pages, probes)
        found = await questions.pipe(kit_here, "shell")
    assert found["works"] and {way: facts["open_ports"] for way, facts in found["ways"].items()} == dict.fromkeys(start.PIPE_WAYS, [])
    assert kit_here.pipe_way == start.PIPE_WAYS[0]
    if sys.platform.startswith("linux"):
        assert len(found["open_ports_when_a_port_is_asked_for"]) == 1


# ---------------------------------------------------------------------------------------- the person's computer


def test_on_a_persons_computer_it_asks_first(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    monkeypatch.setattr(trial, "FOLDER", tmp_path / "browsers")
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert trial.main(["laptop", "--out", str(tmp_path / "out")]) == 0
    said = capsys.readouterr().out
    assert "1.1 GB on the disk" in said and "about 430 MB" in said and "deletes the browsers" in said
    assert list(tmp_path.iterdir()) == []


def test_too_little_room_ends_it_before_the_question(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(trial.shutil, "disk_usage", lambda _: type("Disk", (), {"free": 900 * 10**6})())
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("it asked although there is no room"))
    assert trial.main(["laptop", "--out", str(tmp_path / "out")]) == 0
    assert list(tmp_path.iterdir()) == []


def test_a_folder_of_somebody_else_is_never_touched(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(trial, "FOLDER", tmp_path)
    (tmp_path / "letter.txt").write_text("mine")
    with pytest.raises(SystemExit, match="not from this trial"):
        trial.take_folder()
    trial.leave_folder()
    assert (tmp_path / "letter.txt").read_text() == "mine"


@not_on_windows
def test_the_whole_command_runs_and_leaves_nothing_behind(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def get(build: files.Build, folder: Path) -> tuple[Path, dict[str, Any]]:
        return stand_in.write_program(folder / build.engine / "engine"), {"url": build.url}

    monkeypatch.setattr(files, "get", get)
    monkeypatch.setattr(files, "this_platform", lambda: "linux-x64")
    monkeypatch.setattr(system, "rule_is_on", lambda: None)
    monkeypatch.setattr(trial, "FOLDER", tmp_path / "browsers")
    assert trial.main(["run", "--out", str(tmp_path / "out"), "--questions", "a", "--pages", "menu,dialogs", "--minutes", "2"]) == 0
    said = json.loads((tmp_path / "out" / "results.json").read_text())
    assert said["trouble"] == [] and not (tmp_path / "browsers").exists()
    assert set(said["answers"]["a"]["runs"]) == set(app_tool.RUNS)
    assert said["answers"]["a"]["compared"]["actions"]["open"]["lightpanda"] == "same"
    assert said["answers"]["judgement"]["go_on"] is None and "not tried: app" in said["answers"]["judgement"]["why"]


# ---------------------------------------------------------------------------------------- the system


def test_the_profile_names_only_the_folder_of_the_trial() -> None:
    folder = Path.home() / "harnass-engine-trial"
    one, every = (system.profile_text(folder, every_home=every_home) for every_home in (False, True))
    assert f'"{folder}/**/chrome{{,-headless-shell}}" flags=(unconfined)' in one and "userns," in one
    assert '"@{HOME}/harnass-engine-trial/**/chrome{,-headless-shell}"' in every


def test_ubuntus_rule_is_never_switched_off_and_the_walls_never_left_out() -> None:
    texts = [file.read_text("utf-8") for file in (*HERE.glob("*.py"), REPO / ".github" / "workflows" / "engine-trial.yml")]
    assert not any("apparmor_restrict_unprivileged_userns=0" in text or "aa-disable" in text for text in texts)
    assert "--no-sandbox" not in " ".join(start.app_flags())


def test_the_job_starts_only_by_hand_and_may_only_read() -> None:
    import yaml

    job = yaml.safe_load((REPO / ".github" / "workflows" / "engine-trial.yml").read_text("utf-8"))
    assert list(job[True]) == ["workflow_dispatch"] and job["permissions"] == {"contents": "read"}
    asked = job[True]["workflow_dispatch"]["inputs"]
    assert json.loads(asked["systems"]["default"]) == list(report.SYSTEMS)
    assert all(part["timeout-minutes"] for part in job["jobs"].values()) and job["jobs"]["trial"]["strategy"]["fail-fast"] is False
    pinned = {step["uses"] for part in job["jobs"].values() for step in part["steps"] if "uses" in step}
    known = (REPO / ".github" / "workflows" / "ci.yml").read_text("utf-8") + (REPO / ".github" / "workflows" / "release.yml").read_text("utf-8")
    assert all(name in known for name in pinned)
