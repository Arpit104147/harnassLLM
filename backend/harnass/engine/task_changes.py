"""What the model changed during one task of a job, so that exactly that can be taken back.

A save point holds the whole project, also what the user typed since. So the app notes for each
file what it held before the model touched it, and what the model left. A file that holds anything
else now was changed by somebody else, and is never written again. In doubt, a file stays.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from contextlib import suppress
from pathlib import Path
from typing import Any

from harnass.in_place import put_in_place
from harnass.permissions.protected import is_sensitive_path
from harnass.storage import WorkspaceLayout
from harnass.tools.save_points import MAX_FILE_BYTES, _write
from harnass.tools.snapshots import SnapshotManager

_EXECUTABLE, _PLAIN = "100755", "100644"


def digest(data: bytes | None) -> str:
    """What a file holds, short. Nothing for a file that is not there."""
    return "" if data is None else hashlib.sha256(data).hexdigest()


class TaskChanges:
    """Kept on disk, so that it is still right after Pause, or when the app was closed."""

    def __init__(self, layout: WorkspaceLayout, session_id: str) -> None:
        self.root = layout.workspace_root.resolve()
        self.folder = layout.sessions_dir / session_id / "task-changes"
        try:
            self.data: dict[str, Any] = json.loads((self.folder / "index.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {"key": "", "files": {}}

    @property
    def files(self) -> dict[str, dict[str, Any]]:
        return self.data["files"]

    def start(self, key: str) -> None:
        """Begin to note the changes of the task `key`. What is noted for it already stays."""
        if self.data["key"] != key:
            shutil.rmtree(self.folder, ignore_errors=True)
            self.data = {"key": key, "files": {}}
        self.data.pop("best", None)
        self.save()

    def save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        partial = self.folder / "index.part"
        partial.write_text(json.dumps(self.data), encoding="utf-8")
        put_in_place(partial, self.folder / "index.json")

    # ------------------------------------------------------------------ one file

    def name_of(self, path: Path) -> str | None:
        """The name a file is noted under. None for what is never taken back."""
        try:
            inside = path.relative_to(self.root)
            if path.resolve() != path or inside.parts[0] in (".git", ".harness"):
                return None
        except (OSError, ValueError, IndexError):
            return None
        return inside.as_posix()

    def read(self, name: str) -> bytes | None:
        """What the file holds now. Raises OSError for what cannot be read or written back."""
        path = self.root / name
        if self.name_of(path) is None or path.is_symlink() or path.is_dir():
            raise OSError(f"{name} is not a plain file")
        if not path.exists():
            return None
        if not path.is_file():
            raise OSError(f"{name} is not a plain file")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise OSError(f"{name} is too large")
        return path.read_bytes()

    def _keep(self, data: bytes | None) -> str | None:
        if data is None:
            return None
        blob = digest(data)
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / blob).write_bytes(data)
        return blob

    def content(self, blob: str | None) -> bytes | None:
        return None if blob is None else (self.folder / blob).read_bytes()

    def before(self, name: str, held: bytes | None = None, *, given: bool = False) -> None:
        """Note the file before the model changes it. `held` is what it held, if `given`."""
        try:
            now = held if given else self.read(name)
        except OSError:
            return
        entry = self.files.get(name)
        if entry is None:
            mode = _PLAIN
            with suppress(OSError):
                if (self.root / name).stat().st_mode & 0o100:
                    mode = _EXECUTABLE
            self.files[name] = {"orig": self._keep(now), "left": None, "mode": mode}
        elif entry["left"] != digest(now):
            if digest(now) == (entry["orig"] or ""):
                entry["left"] = None  # as before the task, so it starts over
            else:
                entry["foreign"] = True  # somebody else was here
        self.save()

    def after(self, name: str, wrote: str | None = None) -> None:
        """Note what the model left in the file."""
        if entry := self.files.get(name):
            try:
                entry["left"] = digest(self.read(name)) if wrote is None else wrote
            except OSError:
                entry["foreign"] = True
            self.save()

    def not_made(self, name: str) -> None:
        """The edit did not happen."""
        if (entry := self.files.get(name)) and entry["left"] is None:
            del self.files[name]
            self.save()

    # ------------------------------------------------------------------ all of them

    def _ours(self) -> list[tuple[str, dict[str, Any], bytes | None]]:
        """The files that still hold what the model left, with their content."""
        found = []
        for name, entry in self.files.items():
            if entry.get("foreign") or entry["left"] is None:
                continue
            try:
                now = self.read(name)
            except OSError:
                continue
            if digest(now) == entry["left"]:
                found.append((name, entry, now))
        return found

    def changed(self) -> list[tuple[str, bytes | None, bytes | None]]:
        """Each file that the model changed, with what it held before and holds now."""
        return [
            (name, self.content(e["orig"]), now)
            for name, e, now in self._ours()
            if digest(now) != (e["orig"] or "") and not is_sensitive_path(Path(name))
        ]

    def state(self) -> dict[str, str | None]:
        """Keep the content of the files as they are now, to come back to."""
        return {name: self._keep(now) for name, _, now in self._ours()}

    def take_back(self, snapshots: SnapshotManager, session_id: str) -> list[str]:
        """Bring the files back as before the task, and keep each one first like an edit of the model.

        So Undo in the Changes tab brings it back. Returns the names. Raises OSError if one cannot be kept, and then
        nothing was changed.
        """
        names = [name for name, entry, now in self._ours() if digest(now) != (entry["orig"] or "")]
        steps = snapshots.list_snapshots(session_id)
        first = steps[-1].step_id + 1 if steps else 1
        kept = [snapshots.save_before_write(session_id, first + n, self.root / name) for n, name in enumerate(names)]
        self.bring_back()
        for name, entry in zip(names, kept, strict=True):
            with suppress(OSError):
                snapshots.note_after(entry, self.read(name) or b"")
        return names

    def bring_back(self, state: dict[str, str | None] | None = None) -> None:
        """Write the files as they were in `state`, and where it says nothing, as before the task."""
        for name, entry, now in self._ours():
            blob = state[name] if state and name in state else entry["orig"]
            try:
                target = self.content(blob)
                if target == now:
                    continue
                path = self.root / name
                if target is None:
                    path.unlink()
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    _write(path, target, entry["mode"])
            except OSError:
                continue
            entry["left"] = digest(target)
            self.save()

    # ------------------------------------------------------------------ the best try

    def keep_if_best(self, attempt: int, failing: int, said: str, proof: int = 0) -> None:
        """Remember the state after a try, if no earlier one had fewer failing tests.

        `proof` is the last evidence for a requirement at that time.
        """
        best = self.data.get("best")
        if best is None or failing <= best["failing"]:
            self.data["best"] = {"try": attempt, "failing": failing, "said": said, "files": self.state(), "proof": proof}
            self.save()

    def back_to_best(self, failing: int) -> str:
        """Bring back an earlier try that had fewer failing tests, and say what was true then."""
        best = self.data.get("best")
        if best is None or best["failing"] >= failing:
            return ""
        self.bring_back(best["files"])
        return f"{best['said']} The files are as after try {best['try']}, which had fewer failing tests."
