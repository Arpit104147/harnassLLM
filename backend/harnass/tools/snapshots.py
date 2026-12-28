"""Per-step shadow undo snapshots (<5 ms, zero LLM tokens)."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from pydantic import BaseModel, Field

from harnass.in_place import write_whole
from harnass.models import utc_now_iso
from harnass.storage import WorkspaceLayout


class SnapshotEntry(BaseModel):
    """Metadata describing a reversible file edit snapshot."""

    step_id: int
    session_id: str
    target_path: str
    created_new: bool
    sha256_before: str | None = None
    sha256_after: str | None = None  # what the edit made of it
    kept_copy: str | None = None  # by an undo: what was changed after the edit
    backup_file: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class SnapshotManager:
    """Saves pre-edit file bytes and restores them on user revert/undo."""

    def __init__(self, layout: WorkspaceLayout) -> None:
        self.layout = layout

    def save_before_write(
        self, session_id: str, step_id: int, target_path: Path
    ) -> SnapshotEntry:
        """Persist pre-edit bytes (or created-new marker) before modifying `target_path`."""
        resolved = target_path.expanduser().resolve()
        paths = self.layout.session_paths(session_id)
        snap_dir = paths.snapshots_dir / f"step_{step_id}"
        snap_dir.mkdir(parents=True, exist_ok=True)

        if resolved.exists():
            raw = resolved.read_bytes()
            sha = hashlib.sha256(raw).hexdigest()
            backup_path = snap_dir / "orig.bin"
            backup_path.write_bytes(raw)
            entry = SnapshotEntry(
                step_id=step_id,
                session_id=session_id,
                target_path=str(resolved),
                created_new=False,
                sha256_before=sha,
                backup_file=str(backup_path),
            )
        else:
            entry = SnapshotEntry(
                step_id=step_id,
                session_id=session_id,
                target_path=str(resolved),
                created_new=True,
            )

        self._write(entry)
        return entry

    def _write(self, entry: SnapshotEntry) -> None:
        folder = self.layout.session_paths(entry.session_id).snapshots_dir / f"step_{entry.step_id}"
        (folder / "meta.json").write_text(entry.model_dump_json(indent=2), encoding="utf-8")

    def note_after(self, entry: SnapshotEntry, written: bytes) -> None:
        """Remember what the edit made of the file. Everything else in it was changed later."""
        entry.sha256_after = hashlib.sha256(written).hexdigest()
        self._write(entry)

    def list_snapshots(self, session_id: str) -> list[SnapshotEntry]:
        """List saved snapshots for a session ordered by step_id."""
        paths = self.layout.session_paths(session_id, create=False)
        entries: list[SnapshotEntry] = []
        if not paths.snapshots_dir.exists():
            return entries
        for meta_file in paths.snapshots_dir.glob("step_*/meta.json"):
            try:
                entries.append(
                    SnapshotEntry.model_validate_json(meta_file.read_text(encoding="utf-8"))
                )
            except (OSError, ValueError):
                continue
        return sorted(entries, key=lambda e: e.step_id)

    def restore_snapshot(self, session_id: str, step_id: int) -> SnapshotEntry:
        """Revert `target_path` to its exact pre-step state. What was changed after the step is kept as a copy.

        Raises OSError when the file cannot be written, and then it is as it was before.
        """
        paths = self.layout.session_paths(session_id, create=False)
        meta_path = paths.snapshots_dir / f"step_{step_id}" / "meta.json"
        if not meta_path.exists():
            raise FileNotFoundError(f"Snapshot for step {step_id} not found.")

        entry = SnapshotEntry.model_validate_json(meta_path.read_text(encoding="utf-8"))
        target = Path(entry.target_path)
        raw = b""
        if not entry.created_new:
            if not entry.backup_file or not Path(entry.backup_file).exists():
                raise FileNotFoundError(f"Backup bytes missing for step {step_id}.")
            raw = Path(entry.backup_file).read_bytes()

        now = target.read_bytes() if target.is_file() else None
        if now is not None and hashlib.sha256(now).hexdigest() not in (entry.sha256_before, entry.sha256_after):
            copy = meta_path.parent / f"kept-{time.strftime('%Y%m%d-%H%M%S')}-{target.name[-100:]}"
            copy.write_bytes(now)
            entry.kept_copy = str(copy)
        if entry.created_new:
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            write_whole(target, raw)
        return entry
