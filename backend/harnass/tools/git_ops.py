"""Safe Git operations and isolated Git worktrees for Code mode."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


_GIT_TIMEOUT_S = 30.0
_SLUG_RE = re.compile(r"[^a-z0-9]+")


class GitError(Exception):
    """User-friendly Git operation error."""


class GitFileStatus(BaseModel):
    path: str
    status: str  # e.g. M, A, D, R, ??
    staged: bool = False
    unstaged: bool = False
    untracked: bool = False


class GitStatusResponse(BaseModel):
    is_repo: bool
    root: str = ""
    branch: str = ""
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    files: list[GitFileStatus] = Field(default_factory=list)


class GitBranchInfo(BaseModel):
    name: str
    current: bool = False
    commit: str = ""


class GitLogEntry(BaseModel):
    hash: str
    short_hash: str
    author: str
    date: str
    subject: str


class WorktreeInfo(BaseModel):
    worktree_path: str
    branch: str
    base_root: str
    base_branch: str


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_PAGER"] = "cat"
    env["LC_ALL"] = "C"
    return env


async def _run_git(cwd: Path, *args: str, check: bool = True) -> tuple[int, str, str]:
    if not shutil.which("git"):
        raise GitError("Git is not installed on this computer.")
    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(cwd),
        env=_git_env(),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=_GIT_TIMEOUT_S)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.communicate()
        raise GitError("Git took too long to respond.") from None
    out = out_b.decode("utf-8", "replace")
    err = err_b.decode("utf-8", "replace").strip()
    if check and proc.returncode != 0:
        raise GitError(err or f"git {' '.join(args)} failed (code {proc.returncode}).")
    return proc.returncode or 0, out, err


def _safe_rel_path(root: Path, rel: str) -> str:
    cleaned = rel.strip().replace("\\", "/")
    if not cleaned or cleaned.startswith("/") or "\x00" in cleaned:
        raise GitError("Invalid file path.")
    candidate = (root / cleaned).resolve()
    if not candidate.is_relative_to(root.resolve()):
        raise GitError("Path escapes the repository root.")
    return candidate.relative_to(root.resolve()).as_posix()


async def repo_root(ws: Path) -> Path | None:
    rc, out, _ = await _run_git(ws, "rev-parse", "--show-toplevel", check=False)
    if rc != 0 or not out.strip():
        return None
    return Path(out.strip()).resolve()


async def get_status(ws: Path) -> GitStatusResponse:
    root = await repo_root(ws)
    if root is None:
        return GitStatusResponse(is_repo=False)
    _, out, _ = await _run_git(root, "status", "--porcelain=v1", "--branch")
    branch = ""
    upstream = ""
    ahead = behind = 0
    files: list[GitFileStatus] = []
    for line in out.splitlines():
        if line.startswith("## "):
            head = line[3:].strip()
            if "..." in head:
                branch, rest = head.split("...", 1)
                if " [" in rest:
                    upstream, bracket = rest.split(" [", 1)
                    if m := re.search(r"ahead (\d+)", bracket):
                        ahead = int(m.group(1))
                    if m := re.search(r"behind (\d+)", bracket):
                        behind = int(m.group(1))
                else:
                    upstream = rest
            else:
                branch = head.split(" ", 1)[0]
            continue
        if len(line) < 4:
            continue
        x, y = line[0], line[1]
        raw_path = line[3:]
        if " -> " in raw_path:
            raw_path = raw_path.split(" -> ", 1)[1]
        raw_path = raw_path.strip('"')
        if x == "?" and y == "?":
            files.append(GitFileStatus(path=raw_path, status="??", untracked=True))
        else:
            files.append(
                GitFileStatus(
                    path=raw_path,
                    status=(x if x != " " else y).strip() or "M",
                    staged=x != " ",
                    unstaged=y != " ",
                )
            )
    return GitStatusResponse(
        is_repo=True,
        root=str(root),
        branch=branch,
        upstream=upstream,
        ahead=ahead,
        behind=behind,
        files=files,
    )


async def get_diff(ws: Path, *, path: str = "", staged: bool = False) -> str:
    root = await repo_root(ws)
    if root is None:
        raise GitError("This folder is not a Git repository.")
    args = ["diff"]
    if staged:
        args.append("--cached")
    if path.strip():
        rel = _safe_rel_path(root, path)
        args.extend(["--", rel])
    _, out, _ = await _run_git(root, *args, check=False)
    if not out.strip() and path.strip() and not staged:
        # Handle untracked file preview safely
        rel = _safe_rel_path(root, path)
        target = root / rel
        if target.is_file() and target.stat().st_size < 200_000:
            try:
                content = target.read_text(encoding="utf-8")
                lines = [f"+{ln}" for ln in content.splitlines()]
                return f"--- /dev/null\n+++ b/{rel}\n@@ -0,0 +1,{len(lines)} @@\n" + "\n".join(lines)
            except UnicodeDecodeError:
                return "(binary untracked file)"
    return out


async def stage_paths(ws: Path, paths: list[str]) -> None:
    root = await repo_root(ws)
    if root is None:
        raise GitError("This folder is not a Git repository.")
    if not paths:
        await _run_git(root, "add", "-A")
        return
    rels = [_safe_rel_path(root, p) for p in paths]
    await _run_git(root, "add", "--", *rels)


async def unstage_paths(ws: Path, paths: list[str]) -> None:
    root = await repo_root(ws)
    if root is None:
        raise GitError("This folder is not a Git repository.")
    if not paths:
        await _run_git(root, "reset", "HEAD")
        return
    rels = [_safe_rel_path(root, p) for p in paths]
    await _run_git(root, "reset", "HEAD", "--", *rels)


async def discard_paths(ws: Path, paths: list[str]) -> None:
    root = await repo_root(ws)
    if root is None:
        raise GitError("This folder is not a Git repository.")
    if not paths:
        raise GitError("Specify which files to discard.")
    for raw in paths:
        rel = _safe_rel_path(root, raw)
        rc, _, _ = await _run_git(root, "ls-files", "--error-unmatch", "--", rel, check=False)
        if rc == 0:
            await _run_git(root, "checkout", "--", rel)
        else:
            target = (root / rel).resolve()
            if target.is_file() and target.is_relative_to(root):
                target.unlink(missing_ok=True)


async def commit(ws: Path, message: str) -> str:
    root = await repo_root(ws)
    if root is None:
        raise GitError("This folder is not a Git repository.")
    msg = message.strip()
    if not msg:
        raise GitError("Commit message cannot be empty.")
    _, out, _ = await _run_git(root, "commit", "-m", msg)
    return out.strip()


async def list_branches(ws: Path) -> list[GitBranchInfo]:
    root = await repo_root(ws)
    if root is None:
        return []
    _, out, _ = await _run_git(
        root, "branch", "--format=%(HEAD)|%(refname:short)|%(objectname:short)", check=False
    )
    items: list[GitBranchInfo] = []
    for line in out.splitlines():
        parts = line.split("|", 2)
        if len(parts) == 3:
            items.append(GitBranchInfo(current=parts[0].strip() == "*", name=parts[1], commit=parts[2]))
    return items


async def checkout_branch(ws: Path, branch: str, *, create: bool = False) -> None:
    root = await repo_root(ws)
    if root is None:
        raise GitError("This folder is not a Git repository.")
    name = branch.strip()
    if not name or name.startswith("-"):
        raise GitError("Invalid branch name.")
    if create:
        await _run_git(root, "checkout", "-b", name)
    else:
        await _run_git(root, "checkout", name)


async def get_log(ws: Path, *, limit: int = 20) -> list[GitLogEntry]:
    root = await repo_root(ws)
    if root is None:
        return []
    _, out, _ = await _run_git(
        root,
        "log",
        f"-n{max(1, min(100, int(limit)))}",
        "--format=%H%x1f%h%x1f%an%x1f%cs%x1f%s",
        check=False,
    )
    entries: list[GitLogEntry] = []
    for line in out.splitlines():
        parts = line.split("\x1f", 4)
        if len(parts) == 5:
            entries.append(
                GitLogEntry(hash=parts[0], short_hash=parts[1], author=parts[2], date=parts[3], subject=parts[4])
            )
    return entries


# ---------------------------------------------------------------- worktrees


def _safe_slug(name: str) -> str:
    return (_SLUG_RE.sub("-", (name or "session").lower()).strip("-") or "session")[:24]


async def create_worktree(base_ws: Path, *, session_id: str, title: str = "session") -> WorktreeInfo:
    root = await repo_root(base_ws)
    if root is None:
        raise GitError("This project is not a Git repository yet. Run `git init` and make one commit first.")
    rc_head, base_branch, _ = await _run_git(root, "rev-parse", "--abbrev-ref", "HEAD", check=False)
    if rc_head != 0:
        raise GitError("Make at least one commit before creating an isolated worktree.")
    base_branch = base_branch.strip() or "HEAD"
    short_id = uuid.uuid4().hex[:6]
    branch = f"harnass/{_safe_slug(title)}-{short_id}"
    wt_root = (root / ".harness" / "worktrees" / session_id).resolve()
    if not wt_root.is_relative_to(root):
        raise GitError("Invalid worktree path.")
    wt_root.parent.mkdir(parents=True, exist_ok=True)
    await _run_git(root, "worktree", "add", "-b", branch, str(wt_root), "HEAD")
    return WorktreeInfo(
        worktree_path=str(wt_root),
        branch=branch,
        base_root=str(root),
        base_branch=base_branch,
    )


async def diff_worktree(base_root: Path, branch: str) -> str:
    root = await repo_root(base_root)
    if root is None:
        raise GitError("Base repository not found.")
    if not branch or branch.startswith("-"):
        raise GitError("Invalid worktree branch.")
    _, out, _ = await _run_git(root, "diff", f"HEAD...{branch}", check=False)
    return out


async def merge_worktree(base_root: Path, worktree_path: Path, branch: str) -> dict[str, Any]:
    root = await repo_root(base_root)
    if root is None:
        raise GitError("Base repository not found.")
    if not branch.startswith("harnass/"):
        raise GitError("Refusing to merge non-harnass worktree branch.")
    # Ensure base working tree has no tracked uncommitted modifications
    status = await get_status(root)
    dirty = [f for f in status.files if not f.untracked]
    if dirty:
        raise GitError("Commit or stash uncommitted changes in the main repo before merging this worktree.")
    # Auto-commit any uncommitted edits inside the worktree first
    wt_status = await get_status(worktree_path)
    if wt_status.files:
        await _run_git(worktree_path, "add", "-A")
        await _run_git(worktree_path, "commit", "-m", f"Worktree changes from {branch}")
    rc, out, err = await _run_git(root, "merge", "--squash", branch, check=False)
    if rc != 0:
        raise GitError(err or out or "Merge reported conflicts. Resolve them or keep the worktree.")
    _, commit_out, _ = await _run_git(root, "commit", "-m", f"Merge {branch}", check=False)
    return {"merged": True, "output": (out + "\n" + commit_out).strip()}


async def discard_worktree(base_root: Path, worktree_path: Path, branch: str) -> None:
    root = await repo_root(base_root)
    if root is None:
        raise GitError("Base repository not found.")
    if worktree_path.exists():
        await _run_git(root, "worktree", "remove", "--force", str(worktree_path), check=False)
    if worktree_path.exists():
        shutil.rmtree(worktree_path, ignore_errors=True)
    if branch.startswith("harnass/"):
        await _run_git(root, "branch", "-D", branch, check=False)
