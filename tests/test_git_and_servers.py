"""Tests for Phase 5 (Git panel & worktrees) and Phase 6 (dev servers & localhost inspect)."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from harnass.config import HarnessConfig, ProviderType, TerminalMode
from harnass.engine.loop import AgentLoop
from harnass.models import SessionInfo
from harnass.permissions.broker import PermissionManager
from harnass.runtime import dev_servers
from harnass.runtime.dev_servers import DevServerManager
from harnass.tools import git_ops
from tests.test_code_accuracy_v064 import _make_env, _ScriptedAdapter


def _init_repo(repo: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    (repo / "hello.txt").write_text("hello v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "hello.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=repo, check=True, capture_output=True)


@pytest.mark.skipif(not shutil.which("git"), reason="git not installed")
@pytest.mark.asyncio
async def test_git_status_stage_commit_and_worktree_lifecycle(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)

    (repo / "hello.txt").write_text("hello v2\n", encoding="utf-8")
    st = await git_ops.get_status(repo)
    assert st.is_repo and st.branch == "main"
    assert any(f.path == "hello.txt" and f.unstaged for f in st.files)

    diff = await git_ops.get_diff(repo, path="hello.txt")
    assert "+hello v2" in diff

    await git_ops.stage_paths(repo, ["hello.txt"])
    await git_ops.commit(repo, "update hello")
    log = await git_ops.get_log(repo, limit=5)
    assert log[0].subject == "update hello"

    # Worktree isolate -> edit -> diff -> merge -> discard
    wt = await git_ops.create_worktree(repo, session_id="s_wt1", title="feature demo")
    wt_path = Path(wt.worktree_path)
    assert wt_path.is_dir()
    (wt_path / "feature.txt").write_text("isolated work\n", encoding="utf-8")
    subprocess.run(["git", "add", "feature.txt"], cwd=wt_path, check=True)
    subprocess.run(["git", "commit", "-m", "add feature"], cwd=wt_path, check=True, capture_output=True)

    wt_diff = await git_ops.diff_worktree(repo, wt.branch)
    assert "isolated work" in wt_diff

    merged = await git_ops.merge_worktree(repo, wt_path, wt.branch)
    assert merged["merged"] is True
    assert (repo / "feature.txt").read_text(encoding="utf-8") == "isolated work\n"

    await git_ops.discard_worktree(repo, wt_path, wt.branch)
    assert not wt_path.exists()


@pytest.mark.asyncio
async def test_dev_servers_and_localhost_only_inspect(tmp_path: Path) -> None:
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "cfg")
    perms = PermissionManager(tmp_path / "cfg" / "permissions.db")
    await perms.initialize()
    mgr = DevServerManager(cfg, perms)
    sess = SessionInfo(
        id="s_srv",
        workspace_root=str(tmp_path),
        title="srv",
        provider=ProviderType.LLAMA_CPP,
        active_model_id="m",
        terminal_mode=TerminalMode.BYPASS,
    )
    try:
        (tmp_path / "index.html").write_text("<html><title>Local Demo</title><body><h1>Hello</h1></body></html>", encoding="utf-8")
        cmd = f"{sys.executable} -u -c \"import http.server, socketserver; s=socketserver.TCPServer(('127.0.0.1', 0), http.server.SimpleHTTPRequestHandler); print(f'http://127.0.0.1:{{s.server_address[1]}}', flush=True); s.serve_forever()\""
        info, logs = await mgr.start(sess, cmd, wait_s=4.0, typed_by_user=True)
        assert info.running
        assert info.url.startswith("http://127.0.0.1:"), logs

        # External URLs & unmanaged ports MUST be rejected
        ext = await mgr.inspect_page(sess, "https://example.com/")
        assert not ext.ok and "localhost" in ext.error.lower()

        unmanaged = await mgr.inspect_page(sess, "http://127.0.0.1:59999/")
        assert not unmanaged.ok and "not a dev server of this session" in unmanaged.error

        # Managed localhost server inspect succeeds via httpx fallback
        insp = await mgr.inspect_page(sess, info.url)
        assert insp.status_code == 200
        assert insp.title == "Local Demo"

        stopped = await mgr.stop(info.id)
        assert not stopped.running
    finally:
        await mgr.close_all()
        await perms.close()


def _runs(pid: int) -> bool:
    if sys.platform == "win32":
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=False)
        return str(pid) in listed.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_a_server_is_ended_with_what_it_has_started() -> None:
    """`npm run dev` is a shell with the server below it. On Windows only the shell was ended."""
    below = "import time; time.sleep(60)"
    program = f"import subprocess, sys, time; print(subprocess.Popen([sys.executable, '-c', {below!r}]).pid, flush=True); time.sleep(60)"
    own_group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" else {"start_new_session": True}
    server = await asyncio.create_subprocess_exec(sys.executable, "-c", program, stdout=asyncio.subprocess.PIPE, **own_group)
    assert server.stdout is not None
    started = int(await asyncio.wait_for(server.stdout.readline(), 20))
    assert _runs(started)
    await dev_servers._kill_process_group(server)
    assert server.returncode is not None
    for _ in range(100):
        if not _runs(started):
            return
        await asyncio.sleep(0.1)
    raise AssertionError("what the server had started goes on running")


async def test_on_windows_a_server_that_does_not_stop_is_no_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """There, a name was missing at this place, so the server went on and the app showed an error (0.6.0 to 0.8.8)."""
    ended: list[int] = []

    class Stubborn:
        pid, returncode, asked = 4711, None, 0

        def terminate(self) -> None:
            self.asked += 1

        async def wait(self) -> None:
            await asyncio.sleep(60)

    monkeypatch.setattr(dev_servers, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(dev_servers, "end_with_children", ended.append)
    server = Stubborn()
    await dev_servers._kill_process_group(server, grace_s=0.05)  # type: ignore[arg-type]
    assert ended == [4711] and server.asked == 1


@pytest.mark.parametrize(
    ("asked", "wanted"),
    [
        (["start the dev server and look at the page"], True),
        (["can you run the app for me"], True),
        (["npm run dev does not show my change"], True),
        (["open the website and tell me what is wrong"], True),
        (["fix the total in cart.py"], False),
        (["run the tests"], False),
        (["start with the login form"], False),
        # Later messages need not say it again
        (["launch the web app", "now make the button blue"], True),
    ],
)
async def test_the_server_tools_come_when_a_running_app_is_wanted(
    tmp_path: Path, asked: list[str], wanted: bool
) -> None:
    ws, cfg, layout, store, perms, _, session = await _make_env(tmp_path)
    try:
        adapter = _ScriptedAdapter([{"content": "Done."}] * len(asked))
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)
        loop.register_tool("server_start", AsyncMock())
        for text in asked:
            async for _ in loop.run_turn(session=session, user_text=text):
                pass
        names = {t["function"]["name"] for t in adapter.requests[-1].tools}
        assert ({"server_start", "server_logs", "server_stop", "inspect_page"} <= names) is wanted

        loop.has_server = lambda session_id: session_id == session.id  # started by hand, in the Servers tab
        async for _ in loop.run_turn(session=session, user_text="what does the log say"):
            pass
        assert "server_logs" in {t["function"]["name"] for t in adapter.requests[-1].tools}
    finally:
        await perms.close()
        await store.close()
