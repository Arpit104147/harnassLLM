"""Commands of the model never wait for a key, never fill the memory, and use the project's own Python."""

import subprocess
import time

import pytest

from harnass.config import TerminalMode
from harnass.models import ToolCall
from harnass.permissions.policy import uses_only_system_programs
from harnass.tools import pty_runner
from tests.fakes.project import Project


@pytest.fixture
async def open_shop(shop: Project) -> Project:
    """A project in which every command runs without a question."""
    await shop.store.update_session_settings(shop.session.id, terminal_mode=TerminalMode.BYPASS)
    return shop


async def test_long_git_output_does_not_wait_for_a_key(shop: Project) -> None:
    def git(*args: str) -> None:
        who = ("-c", "user.name=A", "-c", "user.email=a@example.com")
        subprocess.run(["git", *who, *args], cwd=shop.root, check=True, capture_output=True)

    shop.write("list.txt", "\n".join(f"line {i}" for i in range(200)))
    git("init")
    git("add", "list.txt")
    git("commit", "-m", "a long list")
    shop.write("list.txt", "\n".join(f"row {i}" for i in range(200)))
    for command in ("git diff", "git show HEAD", "git log -p"):
        result = await shop.call("run", command=command, timeout=15)
        assert result.ok and "199" in result.output, (command, result.error)
    assert not shop.asked


@pytest.mark.parametrize("command", ["cat", "python3", "python3 -c 'input()'", "read answer"])
async def test_a_command_that_wants_an_answer_ends_at_once(open_shop: Project, command: str) -> None:
    start = time.monotonic()
    result = await open_shop.call("run", command=command, timeout=30)
    assert time.monotonic() - start < 15 and "timed out" not in (result.error or "")


async def test_a_program_that_prints_forever_is_stopped(
    open_shop: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pty_runner, "_MAX_OUTPUT_BYTES", 2_000_000)
    monkeypatch.setattr(pty_runner, "_MAX_LIVE_BYTES", 50_000)
    shown: list[str] = []

    async def _show(text: str) -> None:
        shown.append(text)

    result = await open_shop.bundle.for_workspace(open_shop.root).pty_runner.exec_cmd(
        open_shop.session.model_copy(update={"terminal_mode": TerminalMode.BYPASS}),
        ToolCall(id="c", name="run", arguments={"command": "yes again", "timeout": 60}),
        on_output=_show,
    )
    assert not result.ok and "printed more than 2 MB" in (result.error or "")
    assert "again" in result.output and len(result.output) < 5_000
    assert "there is more" in shown[-1] and len("".join(shown)) < 1_000_000


async def test_the_projects_own_python_is_used(shop: Project) -> None:
    for name in ("python", "pytest", "git"):
        shop.write(f".venv/bin/{name}", f'#!/bin/sh\necho "own {name} $*"\n').chmod(0o755)
    assert (await shop.call("run", command="python -m pytest -q")).output == "own python -m pytest -q"
    assert (await shop.call("run", command="pytest tests")).output == "own pytest tests"
    # `git status` runs without a question, so it must be the real one
    status = await shop.call("run", command="git status")
    assert "own git" not in status.output + (status.error or "")
    assert not shop.asked


@pytest.mark.parametrize(
    ("command", "only_system"),
    [
        ("ls -la", True),
        ("cd src && git status", True),
        ("PAGER=cat /usr/bin/git log", True),
        ("cat a.txt | sort | uniq -c", True),
        ("sed -n 1,5p a.txt | cut -c1-9 | tr a b", True),
        ("pytest -q", False),
        ("ls; python x.py", False),
        ("grep x a.txt | python x.py", False),
        ("echo $(python x.py)", False),
    ],
)
def test_reading_commands_never_start_programs_of_the_project(command: str, only_system: bool) -> None:
    assert uses_only_system_programs(command) == only_system
