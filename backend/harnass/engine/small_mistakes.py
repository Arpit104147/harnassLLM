"""Mutation testing for a whole chat: which of its files get small mistakes, and what the last run found.

The result is kept beside the messages of the chat, so that a run of some minutes is not lost when the window is
loaded again. It says so when the files have changed since.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path

from pydantic import BaseModel, Field

from harnass.engine import mutation
from harnass.in_place import put_in_place
from harnass.models import utc_now_iso
from harnass.permissions.protected import is_sensitive_path
from harnass.storage import WorkspaceLayout
from harnass.tools.snapshots import SnapshotEntry, SnapshotManager

NOTHING_CHANGED = "this chat has changed no Python, JavaScript or TypeScript code."


class Unnoticed(BaseModel):
    """A small mistake that no test noticed."""

    file: str
    line: int
    old: str
    new: str


class SmallMistakes(BaseModel):
    """What the last run in a chat found."""

    at: str  # when it ended
    ran: bool
    said: str  # in one sentence: how many were tried and noticed, or why it did not run
    unnoticed: list[Unnoticed] = Field(default_factory=list)
    outdated: bool = False  # the files hold something else by now


class _Kept(SmallMistakes):
    files: dict[str, str] = Field(default_factory=dict)  # what each file of the chat held then, as a hash


def path_of(layout: WorkspaceLayout, session_id: str) -> Path:
    return layout.sessions_dir / session_id / "small-mistakes.json"


def _first_edits(layout: WorkspaceLayout, session_id: str) -> dict[str, SnapshotEntry]:
    """Every file of the project that the chat has edited, the last one first, with its first edit."""
    entries = SnapshotManager(layout).list_snapshots(session_id)
    first = {entry.target_path: entry for entry in reversed(entries)}
    found = {}
    for place in dict.fromkeys(entry.target_path for entry in reversed(entries)):
        path = Path(place)
        if path.is_relative_to(layout.workspace_root) and not is_sensitive_path(path):
            found[path.relative_to(layout.workspace_root).as_posix()] = first[place]
    return found


def changed_in_chat(layout: WorkspaceLayout, session_id: str) -> dict[str, set[int] | None]:
    """The code files that differ from what they were before the chat, with their changed lines. Tests do not count."""
    changed: dict[str, set[int] | None] = {}
    for name, first in _first_edits(layout, session_id).items():
        if not mutation.can_mutate(name) or mutation.is_test(name):
            continue
        before = None
        with suppress(OSError):
            before = Path(first.backup_file).read_bytes() if first.backup_file else None
        with suppress(OSError):
            now = (layout.workspace_root / name).read_bytes()
            if now != before:
                changed[name] = mutation.changed_lines(before, now)
    return changed


def _hashes(root: Path, names: Iterable[str]) -> dict[str, str]:
    found = {}
    for name in names:
        found[name] = ""
        with suppress(OSError):
            found[name] = hashlib.sha256((root / name).read_bytes()).hexdigest()
    return found


def keep(layout: WorkspaceLayout, session_id: str, report: mutation.Report) -> None:
    """Keep a result with its chat. Without the chat's folder, such as after it was deleted, nothing is written."""
    target = path_of(layout, session_id)
    kept = _Kept(
        at=utc_now_iso(),
        ran=report.ran,
        said=report.for_user,
        unnoticed=[Unnoticed(file=m.file, line=m.line, old=mutation.short(m.old), new=mutation.short(m.new)) for m in report.survived],
        files=_hashes(layout.workspace_root, _first_edits(layout, session_id)),
    )
    with suppress(OSError):
        partial = target.with_suffix(".part")
        partial.write_text(json.dumps(kept.model_dump(exclude={"outdated"}), ensure_ascii=False), encoding="utf-8")
        put_in_place(partial, target)


def last(layout: WorkspaceLayout, session_id: str) -> SmallMistakes | None:
    """The result of the last run, or nothing."""
    try:
        kept = _Kept.model_validate_json(path_of(layout, session_id).read_bytes())
    except (OSError, ValueError):
        return None
    now = _hashes(layout.workspace_root, {*kept.files, *_first_edits(layout, session_id)})
    return SmallMistakes.model_validate(kept.model_dump(exclude={"files"}) | {"outdated": now != kept.files})
