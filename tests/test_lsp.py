"""The language servers that are already installed: found on PATH, started on the first question, ended when idle."""

import asyncio
import os
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from harnass.config import HarnessConfig
from harnass.engine import name_check, syntax_check
from harnass.tools import lsp
from harnass.tools.lsp import LspDiagnostic, LspLocation, LspManager, LspSymbol
from tests.fakes import fake_lsp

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


async def test_settings_question_during_the_greeting(project: Path) -> None:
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
    assert _log(project).count("textDocument/didChange") == 1
    assert await manager.diagnostics(["a.py"]) == found  # nothing new: no change is sent
    assert _log(project).count("textDocument/didChange") == 1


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


# ------------------------------------------------------------------------- the checks


async def test_edit_note_names_the_new_mistake_only(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lsp, "SERVERS", {"python": ((sys.executable, fake_lsp.__file__),)})
    lsp.forget_installed()
    config = HarnessConfig(workspace_root=project)
    old = "print(nothere)\n" + CODE
    new = old + "print(add(nothere))\n"
    (project / "a.py").write_text(new, encoding="utf-8")
    note = await syntax_check.lsp_note(project / "a.py", project, config, old, new)
    assert note.startswith(syntax_check.NOTE_START + 'line 8 has a mistake (fake: "nothere" is not defined)')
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
    assert lines == ['a.py line 3 has a mistake (Pyright: "x" is not defined)']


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
