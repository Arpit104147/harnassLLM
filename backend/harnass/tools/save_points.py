"""Save points of a long job: the whole project as it was, to go back to.

They live in a Git folder of their own (`.harness/save-points.git`) with the project as work
tree, so the user's own Git stays as it is. Going back must never destroy anything that the
job did not make: what the present state could not save is not overwritten, and only files
that are new since the save point are deleted.

What the user's Git ignores counts as ignored, also by rules from outside the project (a
parent folder's `.gitignore`, `.git/info/exclude`, the global ignore file). The user's own
repository is only asked, never written.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from harnass.in_place import delete_folder, put_in_place
from harnass.models import utc_now_iso
from harnass.storage import WorkspaceLayout
from harnass.tools.snapshots import SnapshotEntry, SnapshotManager

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_FILES = 30_000
MAX_TOTAL_BYTES = 1024**3
GIT_TIMEOUT_S = 600
#: Never saved, whatever `.gitignore` says
ALWAYS_LEFT_OUT = (".harness", "graphify-out", "node_modules", ".venv", "venv", "__pycache__")

_SESSION_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
_LINK, _EXECUTABLE = "120000", "100755"
_locks: dict[Path, threading.Lock] = {}


class SavePointError(RuntimeError):
    """Saving or going back did not work. The message is written for the user."""


class SavePoint(BaseModel):
    """One state of the project that the user can go back to."""

    id: str
    label: str
    created_at: str
    kind: Literal["git", "edits"]
    step_id: int  # last edit snapshot of the session at that time


class WentBack(BaseModel):
    """What going back did."""

    restored: list[str]
    deleted: list[str]
    undo: SavePoint  # go back to this to have the state from before again
    note: str  # plain words, what could not be brought back


class GoBackPreview(BaseModel):
    """What going back would do right now."""

    restores: list[str]
    deletes: list[str]
    note: str


@dataclass
class _Plan:
    """What going back to a Git point does; the preview and the real thing share it."""

    tree: str  # the present state
    then: dict[str, tuple[str, str]]
    meta: dict[str, Any]  # of the present state
    restores: list[str]
    deletes: list[str]
    note: str


@dataclass
class _Present:
    """What the project holds now."""

    wanted: list[str] = field(default_factory=list)  # to be saved
    cached: set[str] = field(default_factory=set)  # already in our index
    big: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)
    nested: list[str] = field(default_factory=list)  # folders with a Git of their own
    outside: list[str] = field(default_factory=list)  # ignored by rules from outside
    too_large: bool = False


class SavePoints:
    """Save points of one session in one project."""

    def __init__(self, layout: WorkspaceLayout, session_id: str) -> None:
        if not _SESSION_ID.fullmatch(session_id):
            raise ValueError(f"Not a session id: {session_id!r}")
        self.layout = layout
        self.session_id = session_id
        self.root = layout.workspace_root
        self.git_dir = layout.harness_dir / "save-points.git"
        self.meta_dir = self.git_dir / "points" / session_id
        self.snapshots = SnapshotManager(layout)
        # Set by `_read_rules` before each look at the project
        self._excludes = os.devnull  # the user's global ignore file
        self._prefix: str | None = None  # the project's place in the user's repository
        self._rules_unreadable = False

    async def make(self, label: str) -> SavePoint:
        """Save the state of the project."""
        return await asyncio.to_thread(self._locked, self._make, label)

    async def go_back(self, point: SavePoint) -> WentBack:
        """Bring the project back to `point`. The present state is saved first."""
        return await asyncio.to_thread(self._locked, self._go_back, point)

    async def preview(self, point: SavePoint) -> GoBackPreview:
        """Say what `go_back` would do now. Nothing in the project changes."""
        return await asyncio.to_thread(self._locked, self._preview, point)

    async def changed_since(self, point: SavePoint) -> dict[str, bytes | None]:
        """Each file that differs from `point`, with what it held then. None means it was not there.

        Only what Git saved can be told. Nothing in the project changes.
        """
        return await asyncio.to_thread(self._locked, self._changed_since, point)

    async def forget(self) -> None:
        """Drop the save points of this session."""
        if self.meta_dir.is_dir():  # otherwise there are none
            await asyncio.to_thread(self._locked, self._forget)

    # ------------------------------------------------------------------ one at a time

    def _locked(self, work: Any, *args: Any) -> Any:
        try:
            with _locks.setdefault(self.root, threading.Lock()), self._file_lock():
                # Left behind when the app was closed in the middle. We hold the lock.
                (self.git_dir / "index.lock").unlink(missing_ok=True)
                return work(*args)
        except OSError as exc:
            raise SavePointError(f"The save point did not work: {exc}") from exc

    @contextmanager
    def _file_lock(self) -> Iterator[None]:
        """Also shut out a second program that works in the same project."""
        if not self.root.is_dir():
            raise SavePointError(f"The project folder {self.root} is not there.")
        self.layout.ensure_initialized()
        with open(self.layout.harness_dir / "save-points.lock", "a+b") as handle:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX)
                yield  # closing the file frees the lock

    # ------------------------------------------------------------------ git

    @staticmethod
    def _env() -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM="1")
        for role in ("AUTHOR", "COMMITTER"):
            env[f"GIT_{role}_NAME"] = "harnassLLM"
            env[f"GIT_{role}_EMAIL"] = "app@localhost"
        return env

    def _command(self, args: tuple[str, ...], git_dir: Path | None = None) -> list[str]:
        settings = (
            f"core.hooksPath={os.devnull}",
            f"core.excludesFile={self._excludes}",
            f"core.attributesFile={os.devnull}",
            "core.fsmonitor=false",
            "core.untrackedCache=false",
            "core.autocrlf=false",
            "core.safecrlf=false",
            "core.longpaths=true",
            "gc.auto=0",
        )
        command = ["git"]
        for setting in settings:
            command += ["-c", setting]
        return [*command, f"--git-dir={git_dir or self.git_dir}", f"--work-tree={self.root}", *args]

    def _run(
        self,
        command: list[str],
        env: dict[str, str],
        *,
        paths: list[str] | None = None,
        ok: tuple[int, ...] = (0,),
        cwd: Path | None = None,
    ) -> bytes:
        """Run Git. `paths` go to its input, separated by NUL."""
        data = b"".join(os.fsencode(p) + b"\0" for p in paths) if paths is not None else b""
        try:
            done = subprocess.run(
                command,
                input=data,
                capture_output=True,
                cwd=cwd or self.root,
                env=env,
                timeout=GIT_TIMEOUT_S,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise SavePointError("Git took too long, so the save point did not work.") from exc
        if done.returncode not in ok:
            lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
            raise SavePointError(f"Git could not do this: {lines[-1] if lines else command[-1]}")
        return done.stdout

    def _git(self, *args: str, **kwargs: Any) -> bytes:
        """Run Git on our own folder."""
        return self._run(self._command(args), self._env(), **kwargs)

    def _ask(self, *args: str, **kwargs: Any) -> bytes:
        """Ask the user's repository, with the user's settings, and change nothing.

        A repository can name programs for Git to start, so those settings are switched off.
        """
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env["GIT_OPTIONAL_LOCKS"] = "0"
        command = ["git"]
        for setting in (
            "core.fsmonitor=false",
            f"core.hooksPath={os.devnull}",
            "core.untrackedCache=false",
        ):
            command += ["-c", setting]
        return self._run([*command, *args], env, **kwargs)

    def _names(self, *args: str, user: bool = False, **kwargs: Any) -> list[str]:
        output = (self._ask if user else self._git)(*args, **kwargs)
        return [os.fsdecode(n) for n in output.split(b"\0") if n]

    def _read_rules(self) -> None:
        """Find the user's repository around the project and the global ignore file."""
        self._prefix, self._rules_unreadable = None, False
        output = self._ask("rev-parse", "--show-toplevel", "--show-prefix", ok=(0, 128))
        top = self.root
        if output:
            first, _, rest = os.fsdecode(output).partition("\n")
            top, prefix = Path(first), rest.removesuffix("\n")
            # A repository that ignores the whole project folder says nothing about it
            if not prefix or not self._ask(
                "check-ignore", "--no-index", "-z", "--stdin",
                paths=[f"./{prefix}"], ok=(0, 1), cwd=top,
            ):
                self._prefix = prefix
        else:
            # There is a repository, but Git will not read it: then its rules are unknown
            self._rules_unreadable = any(
                (folder / ".git").is_file() or (folder / ".git" / "HEAD").is_file()
                for folder in (self.root, *self.root.parents)
            )
        named = self._ask("config", "--path", "--get", "core.excludesFile", ok=(0, 1, 128))
        if named.strip():
            self._excludes = str(top / os.fsdecode(named.rstrip(b"\r\n")))
        else:
            config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
            self._excludes = str(Path(config) / "git" / "ignore")

    def _prepare(self) -> None:
        """Create our Git folder and write its rules."""
        if not (self.git_dir / "HEAD").is_file():
            self.git_dir.mkdir(parents=True, exist_ok=True)
            self._git("init", "-q", "--template=")
            self._git("config", "core.bare", "false")
        info = self.git_dir / "info"
        info.mkdir(exist_ok=True)
        rules = "".join(f"{name}/\n" for name in ALWAYS_LEFT_OUT)
        (info / "exclude").write_bytes(rules.encode())
        (info / "attributes").write_bytes(b"* -text -filter -ident -working-tree-encoding\n")
        self._read_rules()

    # ------------------------------------------------------------------ looking at the project

    def _parent_problem(self, path: str, seen: dict[str, str]) -> str:
        """Why nothing may be done under the folders of `path`: "link", "file", "repo" or ""."""
        parent = path.rpartition("/")[0]
        if not parent:
            return ""
        if parent not in seen:
            problem = self._parent_problem(parent, seen)
            if not problem:
                folder = self.root / parent
                try:
                    mode = folder.lstat().st_mode
                except OSError:
                    mode = None
                if mode is not None:
                    if stat.S_ISLNK(mode) or folder.is_junction():
                        problem = "link"
                    elif not stat.S_ISDIR(mode):
                        problem = "file"
                    elif os.path.lexists(folder / ".git"):
                        problem = "repo"
            seen[parent] = problem
        return seen[parent]

    @staticmethod
    def _left_out_always(path: str) -> bool:
        folders = path.split("/")[:-1]
        return any(part in ALWAYS_LEFT_OUT for part in folders)

    def _outside_rules(self, paths: list[str]) -> set[str]:
        """Which of `paths` are ignored by a rule that is not a `.gitignore` of the project.

        The job's own rules may hide a file that it then changes, and that file comes back.
        What the user ignores from outside is never written.
        """
        user = self._prefix is not None
        fields = self._names(
            "check-ignore", "--no-index", "-v", "-z", "--stdin",
            user=user, paths=[f"./{p}" for p in paths], ok=(0, 1),
        ) if paths else []
        found: set[str] = set()
        for source, _line, pattern, path in zip(*[iter(fields)] * 4, strict=False):
            inside = (
                not os.path.isabs(source)
                and source.rsplit("/", 1)[-1] == ".gitignore"
                and source.startswith(self._prefix or "")
            )
            if not inside and not pattern.startswith("!"):
                found.add(path.removeprefix("./"))
        return found

    def _ignored_among(self, names: list[str]) -> set[str]:
        """Which of these files and folders (ending in "/") are ignored, by our rules or theirs."""
        asked = [f"./{n}" for n in names]
        args = ("check-ignore", "--no-index", "-z", "--stdin")
        found = self._names(*args, paths=asked, ok=(0, 1))
        if self._prefix is not None:
            found += self._names(*args, user=True, paths=asked, ok=(0, 1))
        return {n.removeprefix("./") for n in found}

    def _too_large(self) -> bool:
        """Count level by level and stop at the limit, so a huge folder is not read to the end.

        Git itself would list everything before it says anything.
        """
        files = total = 0
        level = [""]
        while level:
            below: list[str] = []
            found: dict[str, int] = {}  # name to size; folders end with "/"
            for number, folder in enumerate(level, 1):
                try:
                    with os.scandir(self.root / folder) as entries:
                        for entry in entries:
                            if entry.is_dir(follow_symlinks=False) and not entry.is_junction():
                                if entry.name in (".git", *ALWAYS_LEFT_OUT):
                                    continue
                                if not os.path.lexists(os.path.join(entry.path, ".git")):
                                    found[f"{folder}{entry.name}/"] = 0
                            else:
                                size = entry.stat(follow_symlinks=False).st_size
                                found[folder + entry.name] = size
                except OSError:
                    pass
                if found and (len(found) >= 5000 or number == len(level)):
                    ignored = self._ignored_among(list(found))
                    for name, size in found.items():
                        if name in ignored:
                            continue
                        if name.endswith("/"):
                            below.append(name)
                        elif size <= MAX_FILE_BYTES:
                            files += 1
                            total += size
                    found = {}
                    if files > MAX_FILES or total > MAX_TOTAL_BYTES:
                        return True
            level = below
        return False

    def _look(self, also: set[str]) -> _Present:
        """List what a save point has to hold. `also`: save these even if they are ignored."""
        present = _Present()
        present.cached = set(self._names("ls-files", "-z", "--cached"))
        ignored = set(self._names("ls-files", "-z", "-c", "-i", "--exclude-standard"))
        others = self._names("ls-files", "-z", "--others", "--exclude-standard")
        nested = {n.rstrip("/") for n in others if n.endswith("/")}
        candidates = (present.cached - ignored) | {n for n in others if not n.endswith("/")}
        tracked: set[str] = set()  # by the user's own Git: never counts as ignored
        if self._prefix is not None:
            tracked = set(self._names("ls-files", "-z", "--cached", user=True))
        candidates |= also | tracked

        seen: dict[str, str] = {}
        total = 0
        for path in sorted(candidates):
            if self._left_out_always(path):
                continue
            problem = self._parent_problem(path, seen)
            if problem:
                if problem == "repo":
                    parts = path.split("/")
                    nested.add(next(
                        "/".join(parts[:i])
                        for i in range(1, len(parts))
                        if os.path.lexists(self.root.joinpath(*parts[:i], ".git"))
                    ))
                continue
            try:
                info = (self.root / path).lstat()
            except OSError:
                continue  # gone
            if stat.S_ISREG(info.st_mode):
                if info.st_size > MAX_FILE_BYTES:
                    present.big.append(path)
                    continue
                if not os.access(self.root / path, os.R_OK):
                    present.unreadable.append(path)
                    continue
            elif not stat.S_ISLNK(info.st_mode):
                continue
            total += info.st_size
            present.wanted.append(path)
        hidden = self._outside_rules([p for p in present.wanted if p not in tracked])
        present.wanted = [p for p in present.wanted if p not in hidden]
        present.outside = sorted(hidden)
        present.nested = sorted(nested)
        present.too_large = len(present.wanted) > MAX_FILES or total > MAX_TOTAL_BYTES
        return present

    def _ignored_paths(self, *, user: bool = False) -> list[str]:
        """Ignored files and folders that exist now. Folders end with "/"."""
        args = ("ls-files", "-z", "--others", "--ignored", "--exclude-standard")
        listed = self._names(*args, "--directory", user=user)
        folders = [n for n in listed if n.endswith("/")]
        if not folders:
            return listed
        # Git also names a folder whose files are all ignored, though the folder itself is not.
        # Then only those files count, so that new files next to them can still be removed.
        asked = [f"./{n}" for n in folders]  # a name that begins with ":" stays a name
        answer = self._names(
            "check-ignore", "-z", "--stdin", user=user, paths=asked, ok=(0, 1)
        )
        matched = {n.removeprefix("./") for n in answer}
        result = [n for n in listed if not n.endswith("/") or n in matched]
        for folder in folders:
            if folder not in matched:
                result += self._names(*args, "--", f":(literal){folder}", user=user) or [folder]
        return result

    def _save_tree(self, present: _Present) -> str:
        wanted = set(present.wanted)
        if gone := sorted(present.cached - wanted):
            self._git("update-index", "--force-remove", "-z", "--stdin", paths=gone)
        if present.wanted:
            self._git(
                "update-index", "--add", "--remove", "--replace", "-z", "--stdin",
                paths=present.wanted,
            )
        return self._git("write-tree").decode().strip()

    # ------------------------------------------------------------------ saving

    def _last_step(self) -> int:
        steps = self.snapshots.list_snapshots(self.session_id)
        return steps[-1].step_id if steps else 0

    def _meta(self, present: _Present) -> dict[str, Any]:
        """What has to be remembered beside the tree."""
        ignored = self._ignored_paths()
        if self._prefix is not None:
            ignored += self._ignored_paths(user=True)
        return {
            "kept": ignored + present.outside + present.big + present.unreadable
            + [f"{n}/" for n in present.nested],
            "big": present.big + present.unreadable,
            "nested": present.nested,
        }

    def _make(self, label: str) -> SavePoint:
        if shutil.which("git"):
            self._prepare()
            if not self._rules_unreadable and not self._too_large():
                present = self._look(set())
                if not present.too_large:
                    tree = self._save_tree(present)
                    return self._record_git(label, tree, self._meta(present))
        return self._record(label, "edits", self._last_step())

    def _record_git(self, label: str, tree: str, meta: dict[str, Any]) -> SavePoint:
        commit = self._git("commit-tree", tree, "-m", "save point").decode().strip()
        return self._record(label, "git", self._last_step(), commit=commit, meta=meta)

    def _record(
        self,
        label: str,
        kind: Literal["git", "edits"],
        step_id: int,
        *,
        commit: str = "",
        meta: dict[str, Any] | None = None,
    ) -> SavePoint:
        """Give the point a number and write it down."""
        self.meta_dir.mkdir(parents=True, exist_ok=True)
        numbers = [int(f.stem) for f in self.meta_dir.glob("*.json") if f.stem.isdigit()]
        point = SavePoint(
            id=str(max(numbers, default=0) + 1),
            label=label,
            created_at=utc_now_iso(),
            kind=kind,
            step_id=step_id,
        )
        if commit:
            self._git("update-ref", self._ref(point.id), commit)
        target = self.meta_dir / f"{point.id}.json"
        partial = target.with_suffix(".part")
        text = json.dumps({"point": point.model_dump(), **(meta or {})})
        partial.write_text(text, encoding="utf-8")
        put_in_place(partial, target)
        return point

    def _ref(self, point_id: str) -> str:
        return f"refs/points/{self.session_id}/{point_id}"

    # ------------------------------------------------------------------ going back

    def _load(self, point: SavePoint) -> tuple[SavePoint, dict[str, Any]]:
        gone = SavePointError("This save point is not there any more.")
        if not point.id.isdigit():
            raise gone
        try:
            meta = json.loads((self.meta_dir / f"{point.id}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise gone from exc
        return SavePoint.model_validate(meta["point"]), meta

    def _plan(self, saved: SavePoint, meta: dict[str, Any]) -> _Plan:
        """Decide what going back to a Git point does. Changes nothing in the project."""
        if not shutil.which("git"):
            raise SavePointError("Git is needed to go back to this save point, and it was not found.")
        self._prepare()
        if self._rules_unreadable:
            raise SavePointError(
                "Git cannot read your repository, so its ignore rules are unknown. "
                "Nothing was changed."
            )
        then = self._files(self._ref(saved.id))
        present = self._look(set(then))
        tree = self._save_tree(present)
        now = self._files(tree)
        now_meta = self._meta(present)

        seen: dict[str, str] = {}
        deletes = self._new_files(then, now, meta["kept"], seen)
        restores, stays = self._to_restore(then, now, set(deletes), seen)

        notes = []
        if nested := sorted({*meta["nested"], *now_meta["nested"]}):
            notes.append(
                f"Folders with their own Git are not saved and are not touched: {_some(nested)}."
            )
        if big := sorted({*meta["big"], *now_meta["big"]}):
            notes.append(f"Files that are over 50 MB or cannot be read are not saved: {_some(big)}.")
        if stays:
            notes.append(
                "Not brought back, because something is in the way that was not saved: "
                f"{_some(stays)}."
            )
        return _Plan(tree, then, now_meta, restores, deletes, " ".join(notes))

    def _preview(self, point: SavePoint) -> GoBackPreview:
        saved, meta = self._load(point)
        if saved.kind == "edits":
            _, restores, deletes, stays = self._plan_edits(saved)
            return GoBackPreview(
                restores=[_shown(p) for p in restores],
                deletes=[_shown(p) for p in deletes],
                note=_edits_note(stays),
            )
        plan = self._plan(saved, meta)
        return GoBackPreview(
            restores=[_shown(p) for p in plan.restores],
            deletes=[_shown(p) for p in plan.deletes],
            note=plan.note,
        )

    def _changed_since(self, point: SavePoint) -> dict[str, bytes | None]:
        saved, meta = self._load(point)
        if saved.kind == "edits":
            return {}
        plan = self._plan(saved, meta)
        changed: dict[str, bytes | None] = dict.fromkeys(plan.deletes)
        for path in plan.restores:
            mode, sha = plan.then[path]
            if mode != _LINK:
                changed[path] = self._git("cat-file", "blob", sha)
        return changed

    def _go_back(self, point: SavePoint) -> WentBack:
        saved, meta = self._load(point)
        if saved.kind == "edits":
            return self._undo_edits(saved)
        plan = self._plan(saved, meta)
        undo = self._record_git(f"Before going back to: {saved.label}", plan.tree, plan.meta)
        failed: list[str] = []
        deleted = self._delete(plan.deletes, failed)
        restored = self._restore(plan.then, plan.restores, failed)
        note = plan.note
        if failed:
            note = f"{note} These could not be changed: {_some(failed)}.".lstrip()
        return WentBack(
            restored=[_shown(p) for p in restored],
            deleted=[_shown(p) for p in deleted],
            undo=undo,
            note=note,
        )

    def _files(self, ref: str) -> dict[str, tuple[str, str]]:
        """Path to (mode, content id) of everything in a save point."""
        files: dict[str, tuple[str, str]] = {}
        for entry in self._git("ls-tree", "-r", "-z", "--full-tree", ref).split(b"\0"):
            if entry:
                head, _, name = entry.partition(b"\t")
                mode, _, sha = head.decode().split()
                files[os.fsdecode(name)] = (mode, sha)
        return files

    def _new_files(
        self,
        then: dict[str, tuple[str, str]],
        now: dict[str, tuple[str, str]],
        kept: list[str],
        seen: dict[str, str],
    ) -> list[str]:
        """What is new since the save point, without what was there then, saved or not."""
        # Without regard to capitals: on some computers both spellings are the same file
        names = {k.rstrip("/").casefold() for k in kept}
        new: list[str] = []
        for path in sorted(now.keys() - then.keys()):
            parts = path.casefold().split("/")
            if any("/".join(parts[:i]) in names for i in range(1, len(parts) + 1)):
                continue
            if not self._parent_problem(path, seen):
                new.append(path)
        return new

    def _to_restore(
        self,
        then: dict[str, tuple[str, str]],
        now: dict[str, tuple[str, str]],
        deletes: set[str],
        seen: dict[str, str],
    ) -> tuple[list[str], list[str]]:
        """Which changed or missing files can be written, and which have to stay as they are."""
        restores: list[str] = []
        stays: list[str] = []
        for path in sorted(p for p, entry in then.items() if now.get(p) != entry):
            parts = path.split("/")
            above = ("/".join(parts[:i]) for i in range(1, len(parts)))
            # A link or file that is deleted first is not in the way
            replaced = any(folder in deletes for folder in above)
            target = self.root / path
            if self._left_out_always(path):
                stays.append(path)
            elif replaced:
                restores.append(path)
            elif self._parent_problem(path, seen):
                stays.append(path)
            elif target.is_dir() and not target.is_symlink():
                (restores if self._will_be_empty(path, deletes) else stays).append(path)
            # What is there now and could not be saved would be lost for good
            elif os.path.lexists(target) and path not in now:
                stays.append(path)
            else:
                restores.append(path)
        return restores, stays

    def _will_be_empty(self, folder: str, deletes: set[str]) -> bool:
        """Whether deleting `deletes` leaves nothing in `folder`."""
        if (self.root / folder).is_junction():
            return False
        for entry in os.scandir(self.root / folder):
            path = f"{folder}/{entry.name}"
            if entry.is_dir(follow_symlinks=False):
                # Only folders that become empty through this are removed
                if not any(d.startswith(f"{path}/") for d in deletes):
                    return False
                if not self._will_be_empty(path, deletes):
                    return False
            elif path not in deletes:
                return False
        return True

    def _delete(self, paths: list[str], failed: list[str]) -> list[str]:
        deleted: list[str] = []
        folders: set[str] = set()
        seen: dict[str, str] = {}
        for path in paths:
            if self._parent_problem(path, seen):
                continue
            try:
                (self.root / path).unlink()
            except FileNotFoundError:
                continue
            except OSError:
                failed.append(path)
                continue
            deleted.append(path)
            pieces = path.split("/")
            folders.update("/".join(pieces[:i]) for i in range(1, len(pieces)))
        for folder in sorted(folders, key=lambda f: f.count("/"), reverse=True):
            try:
                (self.root / folder).rmdir()  # only works when it is empty
            except OSError:
                pass
        return deleted

    def _restore(
        self, then: dict[str, tuple[str, str]], paths: list[str], failed: list[str]
    ) -> list[str]:
        """Write the planned files."""
        if not paths:
            return []
        restored: list[str] = []
        seen: dict[str, str] = {}  # new, because folders were removed just now
        with subprocess.Popen(
            self._command(("cat-file", "--batch")),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=self.root,
            env=self._env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as git:
            assert git.stdin and git.stdout
            for path in paths:
                target = self.root / path
                mode, sha = then[path]
                git.stdin.write(f"{sha}\n".encode())
                git.stdin.flush()
                head = git.stdout.readline().split()
                if len(head) != 3:
                    failed.append(path)
                    continue
                data = git.stdout.read(int(head[2]) + 1)[:-1]
                # Looked at again: never through a link, whatever happened since the plan
                if self._parent_problem(path, seen):
                    failed.append(path)
                    continue
                try:
                    if target.is_dir() and not target.is_symlink():
                        target.rmdir()  # only works when it is empty
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _write(target, data, mode)
                except OSError:
                    failed.append(path)
                    continue
                restored.append(path)
        return restored

    def _plan_edits(
        self, point: SavePoint
    ) -> tuple[list[tuple[str, SnapshotEntry]], list[str], list[str], set[str]]:
        """The edits to take back (newest first), and what that restores, deletes and leaves."""
        entries: list[tuple[str, SnapshotEntry]] = []
        outcome: dict[str, bool] = {}  # path to "was made by the job", told by its oldest edit
        stays: set[str] = set()
        for entry in reversed(self.snapshots.list_snapshots(self.session_id)):
            if entry.step_id <= point.step_id:
                continue
            target = Path(entry.target_path)
            try:
                path = target.relative_to(self.root).as_posix()
                # A link on the way would lead the write somewhere else
                safe = target.resolve() == target and ".git" not in target.parts
            except (OSError, ValueError):
                path, safe = str(target), False
            backed_up = entry.created_new or bool(
                entry.backup_file and Path(entry.backup_file).is_file()
            )
            if not safe or target.is_dir() or not backed_up:
                stays.add(path)
                continue
            entries.append((path, entry))
            outcome[path] = entry.created_new
        restores = sorted(p for p, made in outcome.items() if not made)
        deletes = sorted(p for p, made in outcome.items() if made and (self.root / p).exists())
        return entries, restores, deletes, stays

    def _undo_edits(self, point: SavePoint) -> WentBack:
        """Without a Git save point: take back the single edits, newest first."""
        entries, restores, deletes, stays = self._plan_edits(point)
        step = self._last_step()
        undo = self._record(f"Before going back to: {point.label}", "edits", step)
        saved: set[str] = set()
        failed: set[str] = set()
        for path, entry in entries:
            try:
                if path not in saved:  # so that going back can be undone too
                    step += 1
                    self.snapshots.save_before_write(
                        self.session_id, step, Path(entry.target_path)
                    )
                    saved.add(path)
                self.snapshots.restore_snapshot(self.session_id, entry.step_id)
            except OSError:
                failed.add(path)
        return WentBack(
            restored=[_shown(p) for p in restores if p not in failed],
            deleted=[_shown(p) for p in deletes if p not in failed],
            undo=undo,
            note=_edits_note(stays | failed),
        )

    # ------------------------------------------------------------------ forgetting

    def _forget(self) -> None:
        if not self.git_dir.is_dir():
            return
        is_git = (self.git_dir / "HEAD").is_file() and shutil.which("git")
        if is_git:
            for ref in self._git(
                "for-each-ref", "--format=%(refname)", f"refs/points/{self.session_id}/"
            ).decode().split():
                self._git("update-ref", "-d", ref)
        if self.meta_dir.exists():
            delete_folder(self.meta_dir)
        if not any(self.git_dir.glob("points/*/*.json")):
            delete_folder(self.git_dir)
        elif is_git:
            (self.git_dir / "index").unlink(missing_ok=True)  # it would hold on to old content
            self._git("prune", "--expire=now")


def _write(target: Path, data: bytes, mode: str) -> None:
    """Put a saved file in place. Replaces what is there, never writes through a link."""
    partial = target.parent / f".harness-restore-{uuid.uuid4().hex}"
    try:
        if mode == _LINK:
            os.symlink(os.fsdecode(data), partial)
        else:
            executable = mode == _EXECUTABLE
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            with os.fdopen(os.open(partial, flags, 0o777 if executable else 0o666), "wb") as out:
                out.write(data)
            if target.is_file() and not target.is_symlink():  # keep who may read it
                keep = stat.S_IMODE(target.stat().st_mode)
                keep = keep | ((keep & 0o444) >> 2) if executable else keep & ~0o111
                partial.chmod(keep)
        put_in_place(partial, target)
    finally:
        if os.path.lexists(partial):
            partial.unlink()


def _edits_note(stays: set[str]) -> str:
    note = "Only file edits can be taken back here. Changes made by commands stay."
    if stays:
        note += f" These cannot be brought back: {_some(sorted(stays))}."
    return note


def _shown(path: str) -> str:
    """A file name as text that can be sent on, also when it is not valid UTF-8."""
    return os.fsencode(path).decode("utf-8", "replace")


def _some(paths: list[str], most: int = 5) -> str:
    shown = ", ".join(_shown(p) for p in paths[:most])
    return f"{shown} and {len(paths) - most} more" if len(paths) > most else shown
