"""Per-step shadow undo snapshots (<5 ms, zero LLM tokens)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from pydantic import BaseModel, Field

from harnass.models import utc_now_iso
from harnass.storage import WorkspaceLayout


class SnapshotEntry(BaseModel):
    """Metadata describing a reversible file edit snapshot."""

    step_id: int
    session_id: str
    target_path: str
    created_new: bool
    sha256_before: str | None = None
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

        (snap_dir / "meta.json").write_text(
            entry.model_dump_json(indent=2), encoding="utf-8"
        )
        return entry

    def list_snapshots(self, session_id: str) -> list[SnapshotEntry]:
        """List saved snapshots for a session ordered by step_id."""
        paths = self.layout.session_paths(session_id)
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
        """Revert `target_path` to its exact pre-step state."""
        paths = self.layout.session_paths(session_id)
        meta_path = paths.snapshots_dir / f"step_{step_id}" / "meta.json"
        if not meta_path.exists():
            raise FileNotFoundError(f"Snapshot for step {step_id} not found.")

        entry = SnapshotEntry.model_validate_json(meta_path.read_text(encoding="utf-8"))
        target = Path(entry.target_path)

        if entry.created_new:
            if target.exists():
                target.unlink()
            return entry

        if not entry.backup_file or not Path(entry.backup_file).exists():
            raise FileNotFoundError(f"Backup bytes missing for step {step_id}.")

        raw = Path(entry.backup_file).read_bytes()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        return entry
