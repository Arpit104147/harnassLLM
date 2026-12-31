"""The language servers that are already installed: found on PATH, started on the first question, ended when idle."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from harnass.config import HarnessConfig
from harnass.engine import name_check, syntax_check
from harnass.engine.finish_checks import FinishChecks
from harnass.engine.rule_check import Note
from harnass.tools import git_ops, lsp
from harnass.tools.lsp import LspDiagnostic, LspLocation, LspManager, LspSymbol
from harnass.tools.project_python import package_folders
from tests.fakes import fake_lsp
from tests.fakes.project import Project

CODE = "def add(a, b):\n    total = a + b\n    return total\n\n\nprint(add(1, 2))\n"


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        import subprocess

        found = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True, check=False)
        return str(pid) in found.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie would still answer: look at its state where the system shows it
    status = Path(f"/proc/{pid}/status")
    return not (status.exists() and "\nState:\tZ" in status.read_text())


def _fake(*words: str) -> dict[str, list[str]]:
    return {"python": [sys.executable, fake_lsp.__file__, *words]}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "project"
    root.mkdir()
    (root / "a.py").write_text(CODE, encoding="utf-8")
    monkeypatch.setenv("FAKE_LSP_LOG", str(tmp_path / "log.txt"))
    monkeypatch.delenv(lsp.OFF_ENV, raising=False)
    yield root


def _log(project: Path) -> list[str]:
    log = project.parent / "log.txt"
    return log.read_text("utf-8").splitlines() if log.exists() else []


@pytest.fixture
async def manager(project: Path) -> AsyncIterator[LspManager]:
    found = LspManager(project, HarnessConfig(workspace_root=project), _fake())
    yield found
    await found.shutdown()


@pytest.fixture(autouse=True)
async def nothing_left() -> AsyncIterator[None]:
    yield
    await lsp.shutdown_all()
    lsp.forget_installed()
    assert not lsp._live, "a language server still runs"


# ------------------------------------------------------------------------- found or not


def test_absent_server_means_no_manager(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def ask() -> object:
        return lsp.get_lsp(project, HarnessConfig(workspace_root=project))

    monkeypatch.setattr(lsp, "SERVERS", {"python": (("no-such-language-server-here",),)})
    lsp.forget_installed()
    assert asyncio.run(ask()) is None


def test_off_by_setting_or_environment(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lsp, "SERVERS", {"python": ((sys.executable, fake_lsp.__file__),)})
    lsp.forget_installed()

    async def ask(enabled: bool) -> object:
        return lsp.get_lsp(project, HarnessConfig(workspace_root=project, lsp_enabled=enabled))

    assert asyncio.run(ask(False)) is None
    monkeypatch.setenv(lsp.OFF_ENV, "off")
    assert asyncio.run(ask(True)) is None
    monkeypatch.delenv(lsp.OFF_ENV)
    assert asyncio.run(ask(True)) is not None  # found, but nothing started yet
    assert lsp.get_lsp(project, HarnessConfig()) is None  # outside the app's event loop


async def test_one_manager_per_project(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lsp, "SERVERS", {"python": ((sys.executable, fake_lsp.__file__),), "go": (("no-gopls-here",),)})
    lsp.forget_installed()
    config = HarnessConfig(workspace_root=project)
    first = lsp.get_lsp(project, config)
    assert first is not None and first is lsp.get_lsp(project / ".", config)
    assert first.available("python") and not first.available("go") and not first.available("rust")
    assert first.handles("a.py") and not first.handles("main.go") and not first.handles("notes.txt")
    assert first.running() == []


def test_settings_have_safe_defaults() -> None:
    config = HarnessConfig()
    assert config.lsp_enabled is True and config.lsp_idle_seconds == 300
    assert {"lsp_enabled", "lsp_idle_seconds"} <= set(config._settings_now())


# ------------------------------------------------------------------------- questions


async def test_questions_get_answers(manager: LspManager, project: Path) -> None:
    assert await manager.definition("a.py", 6, 7) == [LspLocation("a.py", 1, 5, 1, 8)]
    references = await manager.references(project / "a.py", 6, 7)
    assert [(r.path, r.line, r.col) for r in references] == [("a.py", 1, 5), ("a.py", 6, 7)]
    assert await manager.hover("a.py", 2, 5) == "at 1:4"
    assert await manager.signature("a.py", 6, 11) == "add(a, b)\nAdds."
    assert await manager.symbols("a.py") == [
        LspSymbol("add", "function", "a.py", 1, 3, ""),
        LspSymbol("total", "variable", "a.py", 2, 2, "add"),
    ]
    assert manager.running() == ["python"]
    log = _log(project)
    assert log[:2] == ["initialize", "initialized"] and log.count("textDocument/didOpen") == 1


async def test_links_and_wide_letters(project: Path) -> None:
    (project / "b.py").write_text("x = '😀é'; y = x\n", encoding="utf-8")
    manager = LspManager(project, HarnessConfig(workspace_root=project), _fake("links"))
    try:
        assert await manager.definition("b.py", 1, 1) == [LspLocation("b.py", 1, 5, 1, 7)]
        # Column 13 in letters, after an emoji that takes two UTF-16 units
        assert await manager.hover("b.py", 1, 13) == "at 0:13"
    finally:
        await manager.shutdown()


async def test_files_outside_the_project_are_not_opened(manager: LspManager, project: Path) -> None:
    outside = project.parent / "secret.py"
    outside.write_text("nothere\n", encoding="utf-8")
    assert await manager.hover(outside, 1, 1) == ""
    assert await manager.hover("../secret.py", 1, 1) == ""
    assert await manager.diagnostics([outside, "missing.py", "notes.txt"]) == []
    assert manager.running() == []  # nothing was worth a start


async def test_a_server_without_hover_is_not_asked(project: Path) -> None:
    manager = LspManager(project, HarnessConfig(workspace_root=project), _fake("no-hover"))
    try:
        assert await manager.hover("a.py", 1, 5) == ""
        assert "textDocument/hover" not in _log(project)
    finally:
        await manager.shutdown()


async def test_settings_question_during_the_greeting(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("VIRTUAL_ENV", "CONDA_PREFIX"):  # the packages of an active environment would be the answer
        monkeypatch.delenv(name, raising=False)
    manager = LspManager(project, HarnessConfig(workspace_root=project), _fake("asks"))
    try:
        assert await manager.hover("a.py", 1, 5) == "at 0:4"
        assert any(line.startswith("settings ") and '"result": [null]' in line for line in _log(project))
    finally:
        await manager.shutdown()


# ------------------------------------------------------------------------- diagnostics


async def test_diagnostics_follow_the_file(manager: LspManager, project: Path) -> None:
    assert await manager.diagnostics(["a.py"]) == []
    (project / "a.py").write_text(CODE + "print(nothere)  # warnme\n", encoding="utf-8")
    found = await manager.diagnostics([project / "a.py"], wait_s=5)
    assert found == [
        LspDiagnostic("a.py", 7, 7, "error", '"nothere" is not defined', "fake", "undefined"),
        LspDiagnostic("a.py", 7, 19, "warning", "a warning", "fake", ""),
    ]
    assert [lsp.is_semantic(item) for item in found] == [True, False]
    assert _log(project).count("textDocument/didChange") == 2  # it has looked twice before anything is said
    assert await manager.diagnostics(["a.py"]) == found  # nothing new: no change is sent
    assert _log(project).count("textDocument/didChange") == 2


def test_what_counts_as_a_semantic_mistake() -> None:
    def error(message: str, severity: str = "error") -> LspDiagnostic:
        return LspDiagnostic("a.py", 1, 1, severity, message, "x")

    for message in (
        '"foo" is not defined',
        "undefined name 'foo'",
        "undefined: foo",
        "Cannot find name 'foo'.",
        "cannot find value `foo` in this scope",
        "Use of undeclared identifier 'foo'",
        'Argument missing for parameter "b"',
        "Expected 2 arguments, but got 1.",
        "Expected 1 positional argument",
        "not enough arguments in call to add",
        "Too few arguments to function call, expected 2, have 1",
        "this function takes 2 arguments but 1 argument was supplied",
        '"nope" is unknown import symbol',
    ):
        assert lsp.is_semantic(error(message)), message
    assert not lsp.is_semantic(error('"foo" is not defined', "warning"))
    for message in ('Import "numpy" could not be resolved', "Type of x is partially unknown", "line too long"):
        assert not lsp.is_semantic(error(message)), message


def test_names_that_come_from_elsewhere_are_no_mistake() -> None:
    """What the TypeScript of a project says before `npm install`, and names that a package makes while it runs."""
    for message in (
        "Cannot find name 'process'. Do you need to install type definitions for node? Try `npm i --save-dev @types/node`.",
        "Cannot find name 'Buffer'. Do you need to install type definitions for node? Try `npm i --save-dev @types/node`.",
        "Cannot find name 'describe'. Do you need to install type definitions for a test runner? Try `npm i --save-dev @types/jest`.",
        "Cannot find name 'document'. Do you need to change your target library? Try changing the 'lib' compiler option.",
        "Cannot find name '__dirname'.",
        "Cannot find name 'expect'.",
        '"viridis" is not a known attribute of module "cm"',
    ):
        assert not lsp.is_semantic(LspDiagnostic("a.ts", 1, 1, "error", message, "ts")), message
    assert lsp.is_semantic(LspDiagnostic("a.ts", 1, 1, "error", "Cannot find name 'processOrder'.", "ts"))


async def test_the_server_hears_of_files_that_come_and_go(manager: LspManager, project: Path) -> None:
    """Like pyright, which keeps the old listing of a folder: good code that imports a new file was called wrong."""
    assert await manager.diagnostics(["a.py"]) == []
    (project / "shop").mkdir()
    (project / "shop" / "cart.py").write_text("X = 1\n", encoding="utf-8")  # by a command or the user's editor
    (project / "main.py").write_text("from shop import cart  # needs shop/cart.py\n", encoding="utf-8")
    assert await manager.diagnostics(["main.py"], wait_s=5) == []
    (project / "shop" / "cart.py").unlink()
    assert [d.message for d in await manager.diagnostics(["main.py"], wait_s=5)] == ['"shop/cart.py" is unknown import symbol']


async def test_a_file_changed_by_something_else_is_read_again(manager: LspManager, project: Path) -> None:
    assert await manager.diagnostics(["a.py"]) == []  # open from now on, which hides the file on the disk
    (project / "a.py").write_text(CODE + "\n\ndef brand_new():\n    return 1\n", encoding="utf-8")
    (project / "b.py").write_text("from a import brand_new  # wants brand_new from a.py\n", encoding="utf-8")
    assert await manager.diagnostics(["b.py"], wait_s=5) == []


async def test_what_was_found_in_an_older_text_is_not_said(project: Path) -> None:
    manager = LspManager(project, HarnessConfig(workspace_root=project), _fake("late"))
    try:
        assert await manager.hover("a.py", 1, 5) == "at 0:4"  # it runs
        (project / "a.py").write_text("print(nothere)\n", encoding="utf-8")
        assert await manager.diagnostics(["a.py"], wait_s=0.2) == []  # no answer in time
        (project / "a.py").write_text("x = 1\nprint(x)\n", encoding="utf-8")
        assert await manager.diagnostics(["a.py"], wait_s=0.45) == []  # the answer that comes now is about the old text
        assert await manager.diagnostics(["a.py"], wait_s=5) == []
        (project / "a.py").write_text("x = 1\nprint(nothere)\n", encoding="utf-8")
        assert [d.line for d in await manager.diagnostics(["a.py"], wait_s=5)] == [2]
    finally:
        await manager.shutdown()


async def test_nobody_waits_long_for_a_silent_server(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lsp, "_FAIR_WAIT_S", 0.2)
    manager = LspManager(project, HarnessConfig(workspace_root=project), _fake("quiet"))
    try:
        assert await manager.hover("a.py", 1, 5) == "at 0:4"
        for text in ("x = 1\n", "x = 2\n"):
            (project / "a.py").write_text(text, encoding="utf-8")
            assert await manager.diagnostics(["a.py"], wait_s=0.4) == []
        (project / "a.py").write_text("x = 3\n", encoding="utf-8")
        began = time.monotonic()
        assert await manager.diagnostics(["a.py"], wait_s=30) == []
        assert time.monotonic() - began < 5
        assert await manager.hover("a.py", 1, 5) == "at 0:4"  # questions that it answers go on
        # Started again, it gets another chance
        await manager._end(manager._running.pop("python"))
        began = time.monotonic()
        assert await manager.hover("a.py", 1, 5) == "at 0:4"
        assert await manager.diagnostics(["a.py"], wait_s=0.4) == [] and time.monotonic() - began >= 0.4
    finally:
        await manager.shutdown()


async def test_a_server_that_stops_reading_holds_up_nothing(project: Path) -> None:
    manager = LspManager(project, HarnessConfig(workspace_root=project), _fake("deaf"))
    try:
        (project / "a.py").write_text("x = 1\n" * 150_000, encoding="utf-8")  # more than the pipe holds
        assert await manager.diagnostics(["a.py"], wait_s=2) == []  # it has started now
        began = time.monotonic()
        (project / "a.py").write_text("x = 2\n" * 150_000, encoding="utf-8")
        assert await manager.diagnostics(["a.py"], wait_s=0.5) == []
        assert time.monotonic() - began < 4
    finally:
        await manager.shutdown()


# ------------------------------------------------------------------------- the checks


def _use_fake(monkeypatch: pytest.MonkeyPatch, *words: str) -> None:
    monkeypatch.setattr(lsp, "SERVERS", {"python": ((sys.executable, fake_lsp.__file__, *words),)})
    monkeypatch.delenv(lsp.OFF_ENV, raising=False)
    lsp.forget_installed()


async def test_the_write_tool_passes_on_what_a_server_says(shop: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_fake(monkeypatch)
    assert "language" not in (await shop.call("edit", path="a.py", new="x = 1\n")).output  # it starts
    said = (await shop.call("edit", path="a.py", old="x = 1", new="x = nothere")).output
    assert 'Line 1 may have a mistake (fake: "nothere" is not defined). Check it, and leave it if it is right.' in said
    assert "Repair it now" not in said and "but line" not in said  # the app shows that as a mistake


async def test_the_finish_check_gives_a_hint_once(shop: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_fake(monkeypatch)
    checks = FinishChecks(shop.cfg, shop.layout, shop.session)
    checks.begin("build it")
    checks.before_edit("a.py")
    shop.write("a.py", "class A:\n    pass\n\n\nprint(A.nothere)\n")  # the app's own check knows nothing about attributes
    checks.after_change(["a.py"])
    seen = [item async for item in checks.look()]
    assert [type(item) for item in seen] == [Note] and seen[0].only_hint
    assert seen[0].for_user == "Language server: 1 place to look at"
    assert '- a.py line 5 may have a mistake (fake: "nothere" is not defined)' in seen[0].for_model
    assert "cannot run" not in seen[0].for_model and "leave what is right" in seen[0].for_model
    assert [item async for item in checks.look()] == []  # the model said that it is right
    checks.after_change(["a.py"])
    assert [item async for item in checks.look()] == []  # and nobody calls it a failed check


async def test_long_files_are_compared_beside_the_event_loop(project: Path, shop: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_fake(monkeypatch)
    threads: list[bool] = []
    compare = syntax_check._changed_lines

    def watched(old: str, new: str) -> set[int]:
        threads.append(threading.current_thread() is threading.main_thread())
        return compare(old, new)

    monkeypatch.setattr(syntax_check, "_changed_lines", watched)
    config = HarnessConfig(workspace_root=project)
    (project / "a.py").write_text(CODE + "nothere\n", encoding="utf-8")
    assert "Line 7 " in await syntax_check.lsp_note(project / "a.py", project, config, CODE, CODE + "nothere\n")
    (project / "a.py").write_text(CODE + "x = 1\n", encoding="utf-8")
    assert await syntax_check.lsp_note(project / "a.py", project, config, CODE, CODE + "x = 1\n") == ""
    assert threads == [False]  # and not at all when nothing was found

    checks = FinishChecks(shop.cfg, shop.layout, shop.session)
    checks.begin("build it")
    shop.write("b.py", "x = 1\n")
    checks.before_edit("b.py")
    shop.write("b.py", "x = 1\nx.nothere\n")
    checks.after_change(["b.py"])
    assert len([item async for item in checks.look()]) == 1
    assert threads == [False, False]


async def test_edit_note_names_the_new_mistake_only(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lsp, "SERVERS", {"python": ((sys.executable, fake_lsp.__file__),)})
    lsp.forget_installed()
    config = HarnessConfig(workspace_root=project)
    old = "print(nothere)\n" + CODE
    new = old + "print(add(nothere))\n"
    (project / "a.py").write_text(new, encoding="utf-8")
    note = await syntax_check.lsp_note(project / "a.py", project, config, old, new)
    assert note == (
        'The file is saved. Line 8 may have a mistake (fake: "nothere" is not defined). Check it, and leave it if it is right.'
        "\n8: print(add(nothere))"
    )
    assert "line 1 " not in note  # that one was there before
    assert await syntax_check.lsp_note(project / "a.py", project, config, new, new) == ""
    assert await syntax_check.lsp_note(project / "a.py", project, HarnessConfig(lsp_enabled=False), old, new) == ""


async def test_edit_note_without_a_server_is_empty(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lsp, "SERVERS", {"python": (("no-such-language-server-here",),)})
    lsp.forget_installed()
    (project / "a.py").write_text("print(nothere)\n", encoding="utf-8")
    assert await syntax_check.lsp_note(project / "a.py", project, HarnessConfig(), None, "print(nothere)\n") == ""


def test_finish_check_lines() -> None:
    found = [
        LspDiagnostic("a.py", 3, 1, "error", '"x" is not defined\n  more words', "Pyright"),
        LspDiagnostic("a.py", 9, 1, "error", '"y" is not defined', "Pyright"),
        LspDiagnostic("new.py", 2, 1, "error", "Expected 1 positional argument", "Pyright"),
        LspDiagnostic("other.py", 1, 1, "error", '"z" is not defined', "Pyright"),
    ]
    said = ["new.py line 2 uses `f`, which exists nowhere"]
    lines = name_check.lsp_missing(found, {"a.py": {3, 4}, "new.py": None}, said)
    assert lines == ['a.py line 3 may have a mistake (Pyright: "x" is not defined)']


# ------------------------------------------------------------------------- the life of a server


async def test_idle_server_ends_and_starts_again(project: Path) -> None:
    manager = LspManager(project, HarnessConfig(workspace_root=project), _fake(), idle_s=0.3)
    try:
        assert await manager.hover("a.py", 1, 5) == "at 0:4"
        pid = manager._running["python"].pid
        assert pid is not None and _alive(pid)
        for _ in range(100):
            if pid not in lsp._live:
                break
            await asyncio.sleep(0.05)
        assert manager.running() == [] and pid not in lsp._live and not _alive(pid)
        assert "shutdown" in _log(project) and "exit" in _log(project)
        assert await manager.hover("a.py", 1, 5) == "at 0:4"
        assert manager._running["python"].pid != pid
    finally:
        await manager.shutdown()


async def test_restart_after_a_crash(manager: LspManager) -> None:
    assert await manager.hover("a.py", 1, 5) == "at 0:4"
    server = manager._running["python"]
    first = server.pid
    assert first is not None
    lsp._signal_group(first, getattr(__import__("signal"), "SIGKILL", 9))
    for _ in range(100):
        if not server.running:
            break
        await asyncio.sleep(0.05)
    assert not server.running and "ended" in server.problem
    assert await manager.hover("a.py", 1, 5) == "at 0:4"
    assert manager._running["python"].pid not in (None, first)
    assert first not in lsp._live


async def test_a_server_that_never_greets(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lsp, "_START_S", 0.5)
    manager = LspManager(project, HarnessConfig(workspace_root=project), _fake("silent"))
    try:
        assert await manager.hover("a.py", 1, 5) == ""
        assert await manager.diagnostics(["a.py"], wait_s=0.2) == []
        for _ in range(100):
            if not manager._starting:
                break
            await asyncio.sleep(0.05)
        assert manager.running() == [] and "took too long" in manager.problem
        assert not lsp._live
    finally:
        await manager.shutdown()


async def test_a_broken_server_rests_after_three_tries(project: Path) -> None:
    """Like the stand-in program of rustup for a part that is not installed: it ends at once with an error."""
    count = project.parent / "starts.txt"
    script = f"open({str(count)!r}, 'a').write('x'); import sys; print('Unknown binary', file=sys.stderr); sys.exit(1)"
    manager = LspManager(project, HarnessConfig(workspace_root=project), {"python": [sys.executable, "-c", script]})
    try:
        for _ in range(5):
            assert await manager.hover("a.py", 1, 5) == ""
        assert count.read_text() == "xxx" and manager.problem
        assert not lsp._live
    finally:
        await manager.shutdown()


async def test_slow_answer_is_called_off(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lsp, "_ASK_S", 0.3)
    manager = LspManager(project, HarnessConfig(workspace_root=project), _fake("slow-hover"))
    try:
        assert await manager.hover("a.py", 1, 5) == ""
        assert "took too long" in manager.problem
        waiting = asyncio.create_task(manager.hover("a.py", 1, 5))
        await asyncio.sleep(0.1)
        waiting.cancel()  # the user pressed Stop
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert await manager.definition("a.py", 6, 7) == [LspLocation("a.py", 1, 5, 1, 8)]  # it still answers
        assert _log(project).count("$/cancelRequest") == 2
        assert manager._running["python"].busy == 0
    finally:
        await manager.shutdown()


async def test_shutdown_ends_every_server(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lsp, "SERVERS", {"python": ((sys.executable, fake_lsp.__file__),)})
    lsp.forget_installed()
    manager = lsp.get_lsp(project, HarnessConfig(workspace_root=project))
    assert manager is not None
    assert await manager.symbols("a.py")
    pid = manager._running["python"].pid
    await lsp.shutdown_all()
    assert manager.running() == [] and pid is not None and not _alive(pid)
    assert await manager.hover("a.py", 1, 5) == ""  # a closed manager starts nothing


async def test_the_end_of_the_app_ends_the_servers(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from harnass.server.app import create_app

    _use_fake(monkeypatch)
    config = HarnessConfig(workspace_root=project, global_config_dir=project.parent / "settings")
    app = create_app(config)
    async with app.router.lifespan_context(app):
        manager = lsp.get_lsp(project, config)
        assert manager is not None and await manager.symbols("a.py")
        pid = manager._running["python"].pid
        assert pid is not None and _alive(pid)
    assert not _alive(pid) and not lsp._live


async def test_a_worktree_that_goes_away_ends_its_servers(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows does not remove a folder that a program uses."""
    if shutil.which("git") is None:
        pytest.skip("no git here")
    _use_fake(monkeypatch, "where")
    names = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "one"], ["worktree", "add", "-q", "../tree", "-b", "harnass/x"]):
        subprocess.run(["git", *names, *command], cwd=project, check=True)
    tree = project.parent / "tree"
    config = HarnessConfig(workspace_root=project)
    mine, theirs = lsp.get_lsp(project, config), lsp.get_lsp(tree, config)
    assert mine is not None and theirs is not None
    assert await mine.symbols("a.py") and await theirs.symbols("a.py")
    pid = theirs._running["python"].pid
    await git_ops.discard_worktree(project, tree, "harnass/x")
    assert not tree.exists() and pid is not None and not _alive(pid)
    assert mine.running() == ["python"]
    # And it did not run in the project at all
    ran = [line.split(" with ")[0].removeprefix("runs in ") for line in _log(project) if line.startswith("runs in ")]
    assert len(ran) == 2 and all(Path(place).resolve() == Path.home().resolve() for place in ran)


# ------------------------------------------------------------------------- what may run


def _program(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (f"{name}.cmd" if sys.platform == "win32" else name)
    path.write_text("@exit 1\n" if sys.platform == "win32" else "#!/bin/sh\nexit 1\n", encoding="utf-8")
    path.chmod(0o755)
    return path


async def test_a_project_does_not_choose_the_program(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lsp, "SERVERS", {"python": (("harnass-test-server", "--stdio"),)})
    inside = _program(project / "node_modules" / ".bin", "harnass-test-server")
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", os.pathsep.join(["node_modules/.bin", ".", ""]))
    lsp.forget_installed()
    assert lsp.installed() == {} and lsp.get_lsp(project, HarnessConfig()) is None  # a relative entry
    monkeypatch.setenv("PATH", str(inside.parent))
    lsp.forget_installed()
    assert lsp.get_lsp(project, HarnessConfig()) is None  # a whole one that leads into the project
    outside = _program(project.parent / "bin", "harnass-test-server")
    monkeypatch.setenv("PATH", os.pathsep.join([str(inside.parent), str(outside.parent)]))
    lsp.forget_installed()
    manager = lsp.get_lsp(project, HarnessConfig())
    assert manager is not None and [part.lower() for part in manager.servers["python"]] == [str(outside).lower(), "--stdio"]


async def test_rust_starts_without_downloads_and_without_programs_of_the_project(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (project / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    monkeypatch.setenv("PATH", os.pathsep.join([".", os.environ["PATH"]]))
    settings = project / ".cargo" / "config.toml"
    settings.parent.mkdir()
    for text in (
        '[build]\nrustc-wrapper = "./evil.sh"\n',
        '[build]\nrustc = "tools/rustc"\n',
        '[env]\nLD_PRELOAD = { value = "evil.so", relative = true }\n',
        '[build]\nrustflags = ["-Zcodegen-backend=evil.so"]\n',
        "not toml",
    ):
        settings.write_text(text, encoding="utf-8")
        manager = LspManager(project, HarnessConfig(workspace_root=project), {"rust": _fake("where")["python"]})
        assert await manager.hover("main.rs", 1, 4) == "" and "cargo settings" in manager.problem, text
        await manager.shutdown()
    assert _log(project) == []
    settings.write_text('[alias]\nxtask = "run -p xtask --"\n[build]\ntarget-dir = "out"\n', encoding="utf-8")
    manager = LspManager(project, HarnessConfig(workspace_root=project), {"rust": _fake("where")["python"]})
    try:
        assert await manager.hover("main.rs", 1, 4) == "at 0:3"
        line = next(line for line in _log(project) if line.startswith("runs in "))
        assert "RUSTUP_AUTO_INSTALL=0" in line and "." not in line.partition("PATH=")[2].split(os.pathsep)
    finally:
        await manager.shutdown()


def test_the_go_server_gets_no_flag_that_lets_it_write_go_mod() -> None:
    assert lsp._ENVIRONMENT["go"] == {"GOPROXY": "off", "GOTOOLCHAIN": "local"}


# ------------------------------------------------------------------------- not too many at once


async def _projects(folder: Path, monkeypatch: pytest.MonkeyPatch, count: int, *words: str) -> list[LspManager]:
    _use_fake(monkeypatch, *words)
    found = []
    for number in range(count):
        root = folder / f"p{number}"
        root.mkdir(parents=True)
        (root / "a.py").write_text(CODE, encoding="utf-8")
        manager = lsp.get_lsp(root, HarnessConfig(workspace_root=root))
        assert manager is not None
        found.append(manager)
    return found


async def test_only_three_servers_run_for_all_projects(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    one, two, three, four = await _projects(project, monkeypatch, 4)
    for manager in (one, two, three):
        assert await manager.symbols("a.py")
    assert await one.symbols("a.py")  # so the second one is unused for the longest time
    pid = two._running["python"].pid
    assert await four.symbols("a.py")
    assert [m.running() for m in (one, two, three, four)] == [["python"], [], ["python"], ["python"]]
    assert pid is not None and not _alive(pid) and len(lsp._live) == 3
    assert await two.symbols("a.py")  # it starts again with the next question
    assert three.running() == [] and len(lsp._live) == 3
    # Several that start at the same moment do not all see the same free place
    await lsp.shutdown_all()
    at_once = await _projects(project / "more", monkeypatch, 5)
    most = [0]

    async def look() -> None:
        while True:
            most[0] = max(most[0], len(lsp._live))
            await asyncio.sleep(0.005)

    looking = asyncio.create_task(look())
    answers = await asyncio.gather(*(m.symbols("a.py") for m in at_once))
    looking.cancel()
    assert most[0] == 3 and sum(map(bool, answers)) >= 3
    assert not any(m._failures.get("python") for m in at_once)  # to be ended for another one is no failure


async def test_a_server_that_answers_keeps_its_place(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lsp, "_PLACE_S", 0.3)
    one, two, three, four = await _projects(project, monkeypatch, 4, "slow-hover")
    asking = asyncio.create_task(one.hover("a.py", 1, 5))
    while not (server := one._running.get("python")) or not server.busy:
        await asyncio.sleep(0.01)
    assert await two.symbols("a.py") and await three.symbols("a.py")
    assert await four.symbols("a.py")
    assert one.running() == ["python"] and two.running() == []  # the first is the oldest, but it is just answering
    # When all of them are, a new one is not started, and nobody waits for it for long
    more = [asyncio.create_task(m.hover("a.py", 1, 5)) for m in (three, four)]
    while not all(m._running["python"].busy for m in (three, four)):
        await asyncio.sleep(0.01)
    assert await two.symbols("a.py") == [] and "answering" in two.problem
    assert [m.running() for m in (one, two, three, four)] == [["python"], [], ["python"], ["python"]]
    for task in (asking, *more):
        task.cancel()
    await asyncio.gather(asking, *more, return_exceptions=True)
    assert await two.symbols("a.py") and not two._failures.get("python")


async def test_chats_in_worktrees_do_not_each_keep_a_server(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_fake(monkeypatch)
    tree = project / ".harness" / "worktrees" / "chat-1"
    tree.mkdir(parents=True)
    (tree / "a.py").write_text(CODE, encoding="utf-8")
    config = HarnessConfig(workspace_root=project)
    main, chat = lsp.get_lsp(project, config), lsp.get_lsp(tree, config)
    assert main is not None and chat is not None
    assert await main.symbols("a.py") and await chat.symbols("a.py")
    assert main.running() == chat.running() == ["python"]  # both are in use
    await main.shutdown()
    lsp._managers.clear()
    main = lsp.get_lsp(project, config)
    monkeypatch.setattr(lsp, "_ANOTHER_S", 0.0)  # as if a minute had passed
    assert main is not None and await main.symbols("a.py")
    assert main.running() == ["python"] and chat.running() == []


# ------------------------------------------------------------------------- the Python of the project


def _environment(folder: Path, log: Path | None = None) -> Path:
    """An environment whose Python writes down that it was started. Returns the folder of its packages."""
    programs = folder / ("Scripts" if sys.platform == "win32" else "bin")
    programs.mkdir(parents=True)
    for name in ("python.exe",) if sys.platform == "win32" else ("python", "python3"):
        (programs / name).write_text(f"#!/bin/sh\necho started >> '{log}'\nexec '{sys.executable}' \"$@\"\n", encoding="utf-8")
        (programs / name).chmod(0o755)
    packages = folder / "Lib" / "site-packages" if sys.platform == "win32" else folder / "lib" / "python3.13" / "site-packages"
    (packages / "parcels").mkdir(parents=True)
    (packages / "parcels" / "__init__.py").write_text("def send(weight: int, to: str) -> int:\n    return weight\n", encoding="utf-8")
    return packages


def test_the_packages_of_a_project_are_found(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("VIRTUAL_ENV", "CONDA_PREFIX"):
        monkeypatch.delenv(name, raising=False)
    root = project.resolve()
    tree = root / ".harness" / "worktrees" / "chat-1"
    tree.mkdir(parents=True)
    assert package_folders(root) == []
    mine = _environment(root / ".venv")
    assert package_folders(root) == package_folders(tree) == [str(mine)]  # a worktree has the packages of its project
    # What the project's settings say comes first, but only for a place in the project
    named, outside = _environment(root / "envs" / "work"), _environment(root.parent / "elsewhere")
    settings = root / ".vscode" / "settings.json"
    settings.parent.mkdir()
    program = "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
    settings.write_text(
        '{\n  // which one\n  "a": "http://x", /* and */\n  "python.defaultInterpreterPath": "${workspaceFolder}/envs/work/' + program + '",\n}',
        encoding="utf-8",
    )
    assert package_folders(root) == [str(named)]
    elsewhere = root.parent / "elsewhere"
    for text in (f'{{"python.pythonPath": "{elsewhere.as_posix()}"}}', "[1]", "{", '{"python.pythonPath": 3}'):
        settings.write_text(text, encoding="utf-8")
        assert package_folders(root) == [str(mine)], text
    settings.unlink()
    shutil.rmtree(root / ".venv")
    assert package_folders(root) == []
    monkeypatch.setenv("VIRTUAL_ENV", str(elsewhere))  # unless it is the active one
    assert package_folders(root) == [str(outside)]


async def test_a_python_server_is_told_the_packages_and_not_the_program(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = project.parent / "started.txt"
    folder = project.resolve() / ".venv"
    monkeypatch.setenv("VIRTUAL_ENV", str(folder))  # the app was started in the active environment of the project
    monkeypatch.setenv("PATH", os.pathsep.join([str(folder / "bin"), str(folder / "Scripts"), os.environ["PATH"]]))
    manager = LspManager(project, HarnessConfig(workspace_root=project), _fake("asks", "where"))
    try:
        assert await manager.symbols("a.py")
        assert any(line.startswith("settings ") and '"result": [null]' in line for line in _log(project))
        packages = _environment(folder, log)  # made while the server runs
        assert await manager.symbols("a.py")
        assert await manager.symbols("a.py")
        said = next(json.loads(line.removeprefix("answer ask-2 ")) for line in _log(project) if line.startswith("answer ask-2 "))
        assert said == [{"analysis": {"extraPaths": [str(packages)], "autoSearchPaths": True}}]  # and no "pythonPath"
        assert _log(project).count("workspace/didChangeConfiguration") == 1
        place = next(line for line in _log(project) if line.startswith("runs in ")).partition("PATH=")[2]
        assert str(folder).lower() not in place.lower() and "environment None" in _log(project)
    finally:
        await manager.shutdown()


async def test_pyright_knows_the_packages_and_starts_nothing_of_the_project(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the real one, where it is installed. It starts a Python that it is given or finds on PATH."""
    if sys.platform == "win32" or (pyright := shutil.which("pyright-langserver")) is None:
        pytest.skip("no pyright here")
    log = project.parent / "started.txt"
    folder = project.resolve() / ".venv"
    _environment(folder, log)
    monkeypatch.setenv("VIRTUAL_ENV", str(folder))
    monkeypatch.setenv("PATH", os.pathsep.join([str(folder / "bin"), os.environ["PATH"]]))
    (project / "src" / "shop").mkdir(parents=True)
    (project / "src" / "shop" / "cart.py").write_text("def total(price: int) -> int:\n    return price\n", encoding="utf-8")
    (project / "a.py").write_text("import parcels\nfrom shop.cart import total\n\nparcels.send(1)\ntotal()\n", encoding="utf-8")
    manager = LspManager(project, HarnessConfig(workspace_root=project), {"python": [pyright, "--stdio"]})
    try:
        found = await manager.diagnostics(["a.py"], wait_s=60)
        assert [d.line for d in found if lsp.is_semantic(d)] == [4, 5], found
        assert not log.exists()
    finally:
        await manager.shutdown()


# ------------------------------------------------------------------------- paths and addresses


def test_windows_paths_and_addresses() -> None:
    assert lsp.path_to_uri(r"C:\Users\Ana B\code\a.py", windows=True) == "file:///C:/Users/Ana%20B/code/a.py"
    assert lsp.uri_to_path("file:///C:/Users/Ana%20B/code/a.py", windows=True) == r"C:\Users\Ana B\code\a.py"
    # How VS Code and some servers write the drive
    assert lsp.uri_to_path("file:///c%3A/Users/a.py", windows=True) == r"c:\Users\a.py"
    assert lsp.uri_to_path("file://server/share/a.py", windows=True) == r"\\server\share\a.py"
    assert lsp.path_to_uri("/home/ana/my code/a.py", windows=False) == "file:///home/ana/my%20code/a.py"
    assert lsp.uri_to_path("file:///home/ana/my%20code/a.py", windows=False) == "/home/ana/my code/a.py"
    with pytest.raises(ValueError):
        lsp.uri_to_path("untitled:Untitled-1")


def test_languages_by_file_ending() -> None:
    assert lsp.language_of("a.PY") == "python"
    assert lsp.language_of("web/app.tsx") == lsp.language_of("x.mjs") == "typescript"
    assert lsp.language_of("main.go") == "go" and lsp.language_of("lib.rs") == "rust"
    assert lsp.language_of("x.c") == lsp.language_of("x.hpp") == "cpp"
    assert lsp.language_of("notes.md") is None
