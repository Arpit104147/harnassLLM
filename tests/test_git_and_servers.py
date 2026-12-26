"""Tests for Phase 5 (Git panel & worktrees) and Phase 6 (dev servers & localhost inspect)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harnass.config import HarnessConfig, ProviderType, TerminalMode
from harnass.models import SessionInfo
from harnass.permissions.broker import PermissionManager
from harnass.runtime.dev_servers import DevServerManager
from harnass.tools import git_ops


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
        ext = await mgr.inspect_page("https://example.com/")
        assert not ext.ok and "localhost" in ext.error.lower()

        unmanaged = await mgr.inspect_page("http://127.0.0.1:59999/")
        assert not unmanaged.ok and "active managed dev server" in unmanaged.error.lower()

        # Managed localhost server inspect succeeds via httpx fallback
        insp = await mgr.inspect_page(info.url)
        assert insp.status_code == 200
        assert insp.title == "Local Demo"

        stopped = await mgr.stop(info.id)
        assert not stopped.running
    finally:
        await mgr.close_all()
        await perms.close()
