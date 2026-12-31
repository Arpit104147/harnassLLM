"""Safe Git operations and isolated Git worktrees for Code mode."""

from __future__ import annotations

import asyncio
import contextlib
import os
import posixpath
import re
import shutil
import signal
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from harnass.end_program import end_with_children
from harnass.tools import lsp


_GIT_TIMEOUT_S = 30.0
_WITH_HOOKS_S = 300.0  # a project can run its tests before every commit
_SLUG_RE = re.compile(r"[^a-z0-9]+")


class GitError(Exception):
    """User-friendly Git operation error."""


class GitFileStatus(BaseModel):
    path: str
    renamed_from: str = ""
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
    # A name is only a name. Otherwise `app/[id]/page.tsx` would also mean `app/i/page.tsx`
    env["GIT_LITERAL_PATHSPECS"] = "1"
    return env


async def _end(proc: asyncio.subprocess.Process) -> None:
    """End Git with everything it has started, such as a hook. First politely, so that it takes its lock away."""
    if sys.platform == "win32":
        await asyncio.to_thread(end_with_children, proc.pid)
    for kind in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            if sys.platform == "win32":
                proc.kill()
            else:
                os.killpg(proc.pid, kind)
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(proc.wait(), 2)
            return


async def _run_git(
    cwd: Path, *args: str, check: bool = True, hooks: bool = False, env: dict[str, str] | None = None
) -> tuple[int, str, str]:
    if not shutil.which("git"):
        raise GitError("Git is not installed on this computer.")
    if not os.path.isdir(cwd):
        raise GitError(f"The folder {cwd} is not there any more.")
    proc = await asyncio.create_subprocess_exec(
        "git",
        "-c",
        "core.quotepath=off",
        *args,
        cwd=str(cwd),
        env=_git_env() | (env or {}),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=sys.platform != "win32",
    )
    limit = _WITH_HOOKS_S if hooks else _GIT_TIMEOUT_S
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=limit)
    except asyncio.TimeoutError:
        await _end(proc)
        raise GitError(
            f"Git was stopped after {limit:.0f} seconds. A hook of this project may take that long." if hooks else "Git took too long to respond."
        ) from None
    except asyncio.CancelledError:
        await _end(proc)
        raise
    out = out_b.decode("utf-8", "replace")
    err = err_b.decode("utf-8", "replace").strip()
    if check and proc.returncode != 0:
        raise GitError(err or f"git {' '.join(args)} failed (code {proc.returncode}).")
    return proc.returncode or 0, out, err


def _safe_rel_path(root: Path, rel: str) -> str:
    """Return a name in the repository as Git takes it. A link stays the link, and its target is not touched."""
    cleaned = rel.replace("\\", "/") if sys.platform == "win32" else rel
    if not cleaned.strip() or cleaned.startswith("/") or "\x00" in cleaned:
        raise GitError("Invalid file path.")
    name = posixpath.normpath(cleaned)
    if name in (".", "..") or name.startswith("../") or not (root / name).parent.resolve().is_relative_to(root.resolve()):
        raise GitError("Path escapes the repository root.")
    return name


async def repo_root(ws: Path) -> Path | None:
    rc, out, _ = await _run_git(ws, "rev-parse", "--show-toplevel", check=False)
    if rc != 0 or not out.strip():
        return None
    return Path(out.strip()).resolve()


def _changed_file(entry: str, before: str = "") -> GitFileStatus | None:
    """Read one line of `git status --porcelain=v2`. The number says how many fields stand before the name."""
    if entry.startswith("? "):
        return GitFileStatus(path=entry[2:], status="??", untracked=True)
    fields = {"1": 8, "2": 9, "u": 10}.get(entry[:1])
    if not fields or len(parts := entry.split(" ", fields)) <= fields:
        return None
    if entry[0] == "u":
        return GitFileStatus(path=parts[-1], status="U", unstaged=True)
    x, y = parts[1]
    return GitFileStatus(path=parts[-1], renamed_from=before, status=x if x != "." else y, staged=x != ".", unstaged=y != ".")


async def get_status(ws: Path) -> GitStatusResponse:
    root = await repo_root(ws)
    if root is None:
        return GitStatusResponse(is_repo=False)
    # With -z, names come as they are, without quotes and octal numbers
    _, out, _ = await _run_git(root, "status", "--porcelain=v2", "--branch", "-z")
    found = GitStatusResponse(is_repo=True, root=str(root))
    commit = ""
    entries = iter(out.split("\0"))
    for entry in entries:
        if entry.startswith("# branch."):
            what, _, value = entry[len("# branch.") :].partition(" ")
            if what == "oid":
                commit = value
            elif what == "head":
                found.branch = value
            elif what == "upstream":
                found.upstream = value
            elif what == "ab" and (counts := re.fullmatch(r"\+(\d+) -(\d+)", value)):
                found.ahead, found.behind = int(counts[1]), int(counts[2])
        elif file := _changed_file(entry, next(entries, "") if entry.startswith("2 ") else ""):
            found.files.append(file)
    if found.branch == "(detached)":
        found.branch = f"no branch, at {commit[:7]}"
    return found


async def get_diff(ws: Path, *, path: str = "", staged: bool = False) -> str:
    root = await repo_root(ws)
    if root is None:
        raise GitError("This folder is not a Git repository.")
    args = ["diff", "--no-ext-diff", "--no-color"]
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
        await _run_git(root, "reset", "-q")  # without HEAD, this also works before the first commit
        return
    rels = [_safe_rel_path(root, p) for p in paths]
    # Of a renamed file, the old name is staged as well
    rels += [f.renamed_from for f in (await get_status(root)).files if f.renamed_from and f.path in rels]
    await _run_git(root, "reset", "-q", "--", *rels)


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
            await _run_git(root, "checkout", "--", rel, hooks=True)
        else:  # a new file, link or folder. What is ignored in the folder stays, and also a repository inside
            await _run_git(root, "clean", "-f", "-d", "-q", "--", rel)
            if os.path.lexists(root / rel):
                raise GitError(f"`{rel}` was not removed as a whole. It holds ignored files or a repository of its own.")


async def commit(ws: Path, message: str) -> str:
    root = await repo_root(ws)
    if root is None:
        raise GitError("This folder is not a Git repository.")
    msg = message.strip()
    if not msg:
        raise GitError("Commit message cannot be empty.")
    _, out, _ = await _run_git(root, "commit", "-m", msg, hooks=True)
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
        if len(parts) == 3 and not parts[1].startswith("("):  # without a branch, Git lists "(HEAD detached at ...)"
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
        await _run_git(root, "checkout", "-b", name, hooks=True)
    else:
        await _run_git(root, "checkout", name, "--", hooks=True)  # a file can have the same name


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


async def create_worktree(base_ws: Path, *, session_id: str, title: str = "session", start_at: str = "HEAD") -> WorktreeInfo:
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
    await _run_git(root, "worktree", "add", "-b", branch, str(wt_root), start_at, hooks=True)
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
    _, listed, _ = await _run_git(root, "worktree", "list", "--porcelain", "-z")
    folder = next((e.split("\0")[0].removeprefix("worktree ") for e in listed.split("\0\0") if f"branch refs/heads/{branch}" in e.split("\0")), "")
    if not folder or not Path(folder).is_dir():
        return (await _run_git(root, "diff", "--no-ext-diff", "--no-color", f"HEAD...{branch}", check=False))[1]
    # What is not committed yet counts, too, also new files. An index of its own leaves the one of the worktree alone
    _, base, _ = await _run_git(root, "merge-base", "HEAD", branch)
    with tempfile.TemporaryDirectory() as own:
        index = {"GIT_INDEX_FILE": str(Path(own) / "index")}
        await _run_git(Path(folder), "read-tree", "HEAD", env=index)
        await _run_git(Path(folder), "add", "-A", env=index)
        return (await _run_git(Path(folder), "diff", "--cached", "--no-ext-diff", "--no-color", base.strip(), env=index))[1]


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
        await _run_git(worktree_path, "commit", "-m", f"Worktree changes from {branch}", hooks=True)
    rc, out, err = await _run_git(root, "merge", "--squash", branch, check=False, hooks=True)
    if rc != 0:
        raise GitError(err or out or "Merge reported conflicts. Resolve them or keep the worktree.")
    if (await _run_git(root, "diff", "--cached", "--quiet", check=False))[0] == 0:
        return {"merged": True, "output": "There was nothing to merge."}
    rc, commit_out, err = await _run_git(root, "commit", "-m", f"Merge {branch}", check=False, hooks=True)
    if rc != 0:
        raise GitError(f"The changes are staged in your project, but not committed. Git says: {(err or commit_out).strip()[:600]}")
    return {"merged": True, "output": (out + "\n" + commit_out).strip()}


async def discard_worktree(base_root: Path, worktree_path: Path, branch: str) -> None:
    root = await repo_root(base_root)
    if root is None:
        raise GitError("Base repository not found.")
    from harnass.engine.retrieval import close_indexes  # here, because it loads the tools itself

    await lsp.close(worktree_path)  # Windows does not remove a folder that a program still uses
    await asyncio.to_thread(close_indexes, worktree_path)
    if worktree_path.exists():
        await _run_git(root, "worktree", "remove", "--force", str(worktree_path), check=False)
    if worktree_path.exists():
        shutil.rmtree(worktree_path, ignore_errors=True)
    if branch.startswith("harnass/"):
        await _run_git(root, "branch", "-D", branch, check=False)


# ---------------------------------------------------------------- the worktrees of Multi-Agent Mode (0.9.4 phase 11)

_APP_FOLDER = ".harness"  # the app's own notes of a session, never part of an agent's work


async def head_commit(folder: Path) -> str:
    """The commit that a folder of a repository is at."""
    return (await _run_git(folder, "rev-parse", "HEAD"))[1].strip()


async def _signed_by(folder: Path) -> list[str]:
    """What Git needs to make a commit where the user never told it a name: one for this command only."""
    known = (await _run_git(folder, "var", "GIT_COMMITTER_IDENT", check=False))[0] == 0
    return [] if known else ["-c", "user.name=harnassLLM agent", "-c", "user.email=agent@harnassllm.invalid"]


async def has_commit(folder: Path) -> bool:
    return (await _run_git(folder, "rev-parse", "-q", "--verify", "HEAD", check=False))[0] == 0


async def current_branch(folder: Path) -> str:
    """The name of the branch that is checked out, or of the commit where there is none."""
    name = (await _run_git(folder, "rev-parse", "--abbrev-ref", "HEAD"))[1].strip()
    return name if name != "HEAD" else await head_commit(folder)


async def commit_agent_work(worktree_path: Path, message: str, start: str) -> list[str]:
    """Commit what an agent changed in its worktree, and return the names changed since the commit `start`."""
    await _run_git(worktree_path, "add", "-A")
    _, staged, _ = await _run_git(worktree_path, "diff", "--cached", "--name-only", "--no-renames", "-z")
    if own := {f"{name.partition(f'{_APP_FOLDER}/')[0]}{_APP_FOLDER}" for name in staged.split("\0") if _is_the_apps(name)}:
        await _run_git(worktree_path, "reset", "-q", "--", *sorted(own), check=False)
    if (await _run_git(worktree_path, "diff", "--cached", "--quiet", check=False))[0] != 0:
        await _run_git(worktree_path, *await _signed_by(worktree_path), "commit", "-q", "--no-verify", "--no-gpg-sign", "-m", message)
    # A file that was moved counts as two: the one that is gone, and the new one
    _, names, _ = await _run_git(worktree_path, "diff", "--name-only", "--no-renames", "-z", start, "HEAD")
    return sorted(name for name in names.split("\0") if name and not _is_the_apps(name))


def _is_the_apps(name: str) -> bool:
    return _APP_FOLDER in name.split("/")[:-1]


async def bring_in(worktree_path: Path, branch: str) -> list[str]:
    """Merge the work of another agent into a worktree, before its own agent begins. Returns the names that conflict."""
    signed = await _signed_by(worktree_path)
    rc, _, err = await _run_git(worktree_path, *signed, "merge", "-q", "--no-verify", "--no-gpg-sign", "--no-edit", branch, check=False)
    if rc == 0:
        return []
    _, names, _ = await _run_git(worktree_path, "diff", "--name-only", "--diff-filter=U", "-z", check=False)
    await _run_git(worktree_path, "merge", "--abort", check=False)
    if clash := [name for name in names.split("\0") if name]:
        return clash
    raise GitError(err or f"The branch {branch} could not be merged.")


async def merged_tree(base_root: Path, onto: str, start: str, branch: str) -> tuple[str, list[str]]:
    """What `onto` would hold with the changes from `start` to `branch`, and the names that conflict.

    Nothing in the project changes. `onto` is a commit or a tree. Needs Git 2.38 or newer.
    """
    signed = await _signed_by(base_root)

    async def commit_of(what: str, *parent: str) -> str:
        """A commit that no branch holds. With one parent for both sides, only the changes since `start` count."""
        tree = (await _run_git(base_root, "rev-parse", "--verify", f"{what}^{{tree}}"))[1].strip()
        return (await _run_git(base_root, *signed, "commit-tree", tree, *parent, "-m", "agents"))[1].strip()

    base = await commit_of(start)
    sides = [await commit_of(what, "-p", base) for what in (onto, branch)]
    rc, out, err = await _run_git(base_root, "merge-tree", "--write-tree", "--name-only", "-z", *sides, check=False)
    if rc not in (0, 1):
        raise GitError(err or "Git cannot check this merge. Git 2.38 or newer is needed.")
    tree, *names = out.split("\0\0")[0].split("\0")
    return tree.strip(), sorted({name for name in names if name}) if rc else []


async def why_tree_does_not_fit(base_root: Path, tree: str) -> str:
    """Whether the files of the project stand in the way of a merged tree, such as a new one with the same name."""
    await _run_git(base_root, "update-index", "-q", "--refresh", check=False)
    rc, out, err = await _run_git(base_root, "read-tree", "-n", "-m", "-u", "HEAD", tree, check=False)
    return (err or out or "Git cannot write these files.").strip()[:300] if rc else ""


async def commit_tree_as(base_root: Path, tree: str, message: str) -> None:
    """Bring a merged tree into the project as one commit."""
    await _run_git(base_root, "update-index", "-q", "--refresh", check=False)
    await _run_git(base_root, "read-tree", "-m", "-u", "HEAD", tree)
    if (await _run_git(base_root, "diff", "--cached", "--quiet", check=False))[0] == 0:
        return
    rc, out, err = await _run_git(base_root, *await _signed_by(base_root), "commit", "-q", "-m", message, check=False, hooks=True)
    if rc != 0:
        raise GitError(f"The changes are staged in your project, but not committed. Git says: {(err or out).strip()[:600]}")


async def worktree_of(base_root: Path, branch: str) -> Path | None:
    """The folder in which a branch is checked out, if there is one."""
    _, listed, _ = await _run_git(base_root, "worktree", "list", "--porcelain", "-z", check=False)
    for entry in listed.split("\0\0"):
        lines = entry.split("\0")
        if f"branch refs/heads/{branch}" in lines:
            return Path(lines[0].removeprefix("worktree "))
    return None


async def holds_work(base_root: Path, branch: str) -> bool:
    """Whether the branch of an agent, or the folder it is checked out in, holds anything that no other branch has.

    Those of other agents do not count, since they can go, too.
    """
    rc, only_here, _ = await _run_git(
        base_root, "rev-list", "-n", "1", branch, "--not", "--exclude=harnass/agent-*", "--branches", "--", check=False
    )
    if rc != 0:
        return False  # the branch is gone
    if only_here.strip():
        return True
    folder = await worktree_of(base_root, branch)
    if folder is None or not folder.is_dir():
        return False
    # Every new file by its own name, since a new folder can hold only what the app put there
    _, new, _ = await _run_git(folder, "status", "--porcelain", "--untracked-files=all", "-z")
    return any(entry and not _is_the_apps(entry[3:]) for entry in new.split("\0"))


async def discard_branch(base_root: Path, branch: str) -> None:
    """Throw the work of an agent away: its branch, and the folder it is checked out in."""
    folder = await worktree_of(base_root, branch)
    if folder is None or not folder.exists():
        await _run_git(base_root, "worktree", "prune", check=False)
    await discard_worktree(base_root, folder or base_root / _APP_FOLDER / "worktrees" / "gone", branch)


async def keep_branch(base_root: Path, branch: str) -> None:
    """Take the folder of an agent away and leave its branch, with everything the agent wrote."""
    folder = await worktree_of(base_root, branch)
    if folder is None or not folder.is_dir():
        await _run_git(base_root, "worktree", "prune", check=False)
        return
    await commit_agent_work(folder, "The work of an agent that did not finish", "HEAD")
    await discard_worktree(base_root, folder, "")  # only the folder: no branch is named
