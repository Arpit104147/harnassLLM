"""The Git tab with names, states and hooks that are a little unusual. Each of these once did something wrong."""

import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from harnass.tools import git_ops

Repo = Callable[..., Path]
no_windows = pytest.mark.skipif(sys.platform == "win32", reason="these names or links do not exist there")


def git(cwd: Path, *words: str) -> str:
    return subprocess.run(["git", *words], cwd=cwd, capture_output=True, text=True, check=True, encoding="utf-8").stdout


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    def make(**files: str) -> Path:
        root = tmp_path / "r"
        root.mkdir()
        git(root, "init", "-q", "-b", "main")
        for name, value in (("user.email", "a@example.org"), ("user.name", "a"), ("core.autocrlf", "false")):
            git(root, "config", name, value)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        if files:
            git(root, "add", "-A")
            git(root, "commit", "-qm", "first")
        return root

    return make


async def _files(root: Path) -> dict[str, str]:
    return {f.path: f.status for f in (await git_ops.get_status(root)).files}


async def test_a_name_is_no_pattern(repo: Repo) -> None:
    """`app/[id]/page.tsx` is a usual name in web projects. Discarding it also reverted `app/i/page.tsx`."""
    root = repo(**{"app/[id]/page.tsx": "v1\n", "app/i/page.tsx": "v1\n", "data1.csv": "v1\n"})
    for name in ("app/[id]/page.tsx", "app/i/page.tsx", "data1.csv", "data[1].csv"):
        (root / name).write_text("my work\n")
    await git_ops.discard_paths(root, ["app/[id]/page.tsx"])
    await git_ops.discard_paths(root, ["data[1].csv"])
    assert (root / "app/[id]/page.tsx").read_text() == "v1\n" and not (root / "data[1].csv").exists()
    assert (root / "app/i/page.tsx").read_text() == (root / "data1.csv").read_text() == "my work\n"
    await git_ops.stage_paths(root, ["app/i/page.tsx"])
    assert [f.path for f in (await git_ops.get_status(root)).files if f.staged] == ["app/i/page.tsx"]


@no_windows
async def test_a_link_is_discarded_and_not_what_it_leads_to(repo: Repo) -> None:
    root = repo(**{"real.txt": "v1\n"})
    (root / "real.txt").write_text("my work\n")
    (root / "results.csv").write_text("the only copy\n")
    for name, target in (("latest.csv", "results.csv"), ("link.txt", "real.txt")):
        os.symlink(target, root / name)
        await git_ops.discard_paths(root, [name])
        assert not os.path.lexists(root / name)
    assert (root / "results.csv").read_text() == "the only copy\n" and (root / "real.txt").read_text() == "my work\n"


@no_windows
async def test_every_name_is_shown_and_can_be_used(repo: Repo) -> None:
    names = ["फ़ाइल.txt", 'q"u.txt', "two\nlines.txt", " space at both ends ", "a -> b.txt", "back\\slash.txt"]
    root = repo(**{names[0]: "a\n"})
    for name in names:
        (root / name).write_text("b\n")
    assert await _files(root) == {names[0]: "M", **dict.fromkeys(names[1:], "??")}
    assert "+b" in await git_ops.get_diff(root, path=names[0])
    await git_ops.stage_paths(root, names[1:3])
    await git_ops.unstage_paths(root, names[1:3])
    await git_ops.discard_paths(root, names)
    assert await _files(root) == {}


async def test_a_new_folder_can_be_discarded(repo: Repo) -> None:
    root = repo(**{"a": "v1\n", ".gitignore": "*.log\n"})
    (root / "new/deep").mkdir(parents=True)
    (root / "new/deep/x.py").write_text("1\n")
    [folder] = await _files(root)
    await git_ops.discard_paths(root, [folder])
    assert not (root / "new").exists()
    (root / "new").mkdir()
    (root / "new/x.py").write_text("1\n")
    (root / "new/keep.log").write_text("ignored, so it is not listed, and nobody was asked about it\n")
    with pytest.raises(git_ops.GitError, match="holds ignored files"):
        await git_ops.discard_paths(root, ["new/"])
    assert [p.name for p in (root / "new").iterdir()] == ["keep.log"]


async def test_a_renamed_file_is_unstaged_as_a_whole(repo: Repo) -> None:
    root = repo(**{"old.py": "x = 1\n" * 5})
    git(root, "mv", "old.py", "new.py")
    [file] = (await git_ops.get_status(root)).files
    assert (file.path, file.renamed_from, file.status) == ("new.py", "old.py", "R")
    await git_ops.unstage_paths(root, ["new.py"])
    assert not any(f.staged for f in (await git_ops.get_status(root)).files)


async def test_before_the_first_commit_and_without_a_branch(repo: Repo) -> None:
    root = repo()
    (root / "a").write_text("1\n")
    git(root, "add", "a")
    assert (await git_ops.get_status(root)).branch == "main"
    await git_ops.unstage_paths(root, ["a"])
    await git_ops.unstage_paths(root, [])
    assert await _files(root) == {"a": "??"}
    git(root, "add", "a")
    git(root, "commit", "-qm", "first")
    git(root, "checkout", "-q", "--detach")
    assert (await git_ops.get_status(root)).branch == f"no branch, at {git(root, 'rev-parse', 'HEAD')[:7]}"


async def test_a_branch_with_the_name_of_a_file(repo: Repo) -> None:
    root = repo(**{"docs": "v1\n"})
    git(root, "branch", "docs")
    (root / "docs").write_text("my work\n")
    await git_ops.checkout_branch(root, "docs")
    assert (await git_ops.get_status(root)).branch == "docs" and (root / "docs").read_text() == "my work\n"


async def test_a_conflict_is_shown_as_one(repo: Repo) -> None:
    root = repo(**{"a": "v1\n"})
    git(root, "checkout", "-qb", "other")
    for branch, text in (("other", "theirs\n"), ("main", "ours\n")):
        git(root, "checkout", "-q", branch)
        (root / "a").write_text(text)
        git(root, "commit", "-qam", branch)
    subprocess.run(["git", "merge", "-q", "other"], cwd=root, capture_output=True, check=False)
    assert await _files(root) == {"a": "U"}


async def test_the_changes_of_a_worktree_are_all_shown(repo: Repo) -> None:
    root = repo(**{"a.py": "v1\n"})
    made = await git_ops.create_worktree(root, session_id="s1")
    folder = Path(made.worktree_path)
    (folder / "a.py").write_text("changed by the model\n")
    (folder / "new.py").write_text("made by the model\n")
    shown = await git_ops.diff_worktree(root, made.branch)
    assert "+changed by the model" in shown and "+made by the model" in shown
    assert git(folder, "status", "--porcelain") == " M a.py\n?? new.py\n"  # looking at them changes nothing
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "x")
    assert await git_ops.diff_worktree(root, made.branch) == shown


@no_windows
async def test_a_merge_that_could_not_be_committed_is_no_success(repo: Repo) -> None:
    root = repo(**{"a.py": "v1\n"})
    made = await git_ops.create_worktree(root, session_id="s1")
    _hook(root, '[ "$(git symbolic-ref --short HEAD)" = main ] && echo "no tests, no commit" && exit 1; exit 0')
    Path(made.worktree_path, "a.py").write_text("model\n")
    with pytest.raises(git_ops.GitError, match="not committed. Git says: no tests, no commit"):
        await git_ops.merge_worktree(root, Path(made.worktree_path), made.branch)


@no_windows
async def test_a_hook_that_takes_too_long_is_ended(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    root = repo()
    (root / "a").write_text("1\n")
    git(root, "add", "a")
    _hook(root, "sleep 30")
    monkeypatch.setattr(git_ops, "_WITH_HOOKS_S", 0.5)
    began = time.monotonic()
    with pytest.raises(git_ops.GitError, match="A hook of this project"):
        await git_ops.commit(root, "m")
    assert time.monotonic() - began < 5
    _hook(root, "exit 0")
    await git_ops.commit(root, "m")  # Git took its lock away


def _hook(root: Path, script: str) -> None:
    hook = root / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{script}\n")
    hook.chmod(0o755)
