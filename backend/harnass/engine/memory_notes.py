"""What the chat says about the app's memory: what it kept, with Undo, and which pinned note may be out of date.

These lines stand below the message they belong to (`ChatMessage.memory_notes`). The model never reads them.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from harnass.engine import memory as mem
from harnass.models import MemoryNote, SessionInfo, StreamEvent

if TYPE_CHECKING:
    from harnass.storage import SessionStore

MemoryDeed = Literal["undo", "still_true", "remove"]

_MOST_PINS = 50  # how many pinned memories of a project are looked at for each message
_NAMED_FILES = 2
# When none of them is different, the user said what was remembered already
_SAME = ("scope", "kind", "content_key", "author", "stale", "files_json")
# With another of these, it is not the memory any more that the line speaks of
_SEALED = ("scope", "kind", "content_key", "author", "pinned")

GONE = "This is not remembered any more."
CHANGED_SINCE = "This was changed since then, so it stays. You find it in Settings, under Memory."


class MemoryAnswer(BaseModel):
    """What came of the button on a line about a memory."""

    done: bool
    text: str  # one sentence for the user, in place of the line


def _seal(row: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps([row.get(name) for name in _SEALED]).encode()).hexdigest()[:16]


async def kept_notes(store: SessionStore, session_id: str, rows: list[dict[str, Any]]) -> list[MemoryNote]:
    """The lines for memories that were just kept. `rows` are as the store returned them, with what they replaced."""
    notes: list[MemoryNote] = []
    for row in rows:
        if any(note.memory_id == row["id"] for note in notes):
            continue  # said twice in the same message
        old = row.get("replaced")
        if old and all(old.get(name) == row.get(name) for name in _SAME):
            # Known already. But when a message is sent again, its line went with the first one
            if row.get("source_session_id") != session_id or await store.says_memory(session_id, int(row["id"])):
                continue
            old = None
        before = [*([old] if old else []), *(row.get("dropped") or [])]
        project = str(row["scope"]).startswith("project:")
        notes.append(
            MemoryNote(memory_id=int(row["id"]), project=project, text=str(row["content"]), before=before, seal=_seal(row))
        )
    return notes


def _files(names: list[str], what: str) -> str:
    more = len(names) - _NAMED_FILES
    said = names if more <= 0 else [*names[: _NAMED_FILES - 1], f"{more + 1} more files"]
    return f"{' and '.join(said)} {what}"


def _why(files: dict[str, str]) -> str:
    changed, gone = [f for f, now in files.items() if now], [f for f, now in files.items() if not now]
    parts = [_files(changed, "changed")] if changed else []
    if gone:
        parts.append(_files(gone, "is gone" if len(gone) == 1 else "are gone"))
    return " and ".join(parts)


async def changed_pins(store: SessionStore, scopes: list[str], files_root: Path) -> list[MemoryNote]:
    """The pinned memories about code whose code changed, each only once for the same change.

    They are still given to the model, because the user pinned them. `files_root` is where the chat works. One in a
    worktree says nothing: its files and those of the project differ until they are merged.
    """
    notes: list[MemoryNote] = []
    told: dict[int, str] = {}
    for scope in scopes:
        root = mem.project_root_of(scope)
        if root is None or root != files_root or not root.is_dir():
            continue
        rows = await store.list_memories(scopes=[scope], pinned_only=True, linked_only=True, limit=_MOST_PINS)
        pins = [(row, entry) for row in rows if (entry := mem.entry_from_row(row)).category in mem.CODE_CATEGORIES]

        def look(root: Path = root, pins: list[Any] = pins) -> list[dict[str, str]]:
            return [mem.changed_files(root, entry) for _, entry in pins]

        for (row, entry), files in zip(pins, await asyncio.to_thread(look) if pins else [], strict=True):
            state = json.dumps(files, sort_keys=True) if files else ""
            if state == str(row.get("told") or ""):
                continue
            told[entry.id] = state
            if files:
                notes.append(
                    MemoryNote(
                        memory_id=entry.id, kind="changed", project=True, text=entry.content, why=_why(files), seal=_seal(row)
                    )
                )
    if told:
        await store.note_memories_told(told)
    return notes


def memory_event(message_id: int, notes: list[MemoryNote], *, of: Literal["question", "answer"]) -> StreamEvent:
    """Tell the screen the lines below a message: the question of the user, or the answer of the model."""
    return StreamEvent(type="memory", data={"message_id": message_id, "of": of, "notes": [n.model_dump() for n in notes]})


async def keep_fixes(store: SessionStore, session: SessionInfo, fixes: list[tuple[str, str]]) -> StreamEvent | None:
    """Keep proven repairs for the project of a chat, and say so below its last answer."""
    project = mem.project_of(session.workspace_root, session.worktree_base_root)
    rows: list[dict[str, Any]] = []
    await mem.remember_fixes(
        store, project, fixes, session_id=session.id, files_root=Path(session.workspace_root), rows=rows
    )
    notes = await kept_notes(store, session.id, rows)
    message_id = await store.add_memory_notes(session.id, notes) if notes else 0
    return memory_event(message_id, notes, of="answer") if message_id else None


async def answer(store: SessionStore, message_id: int, memory_id: int, deed: MemoryDeed) -> MemoryAnswer:
    """Do what the user chose on a line about a memory, as long as that memory is still the one the line speaks of."""
    note, row = await store.memory_note(message_id, memory_id), await store.get_memory(memory_id)
    await store.drop_memory_note(message_id, memory_id)  # each line is answered once
    if row is None:
        return MemoryAnswer(done=False, text=GONE)
    if note is None or note.seal != _seal(row):
        return MemoryAnswer(done=False, text=CHANGED_SINCE)
    if deed == "undo":
        await store.put_memories_back(memory_id, note.before)
        text = "It is again as it was before." if any(old["id"] == memory_id for old in note.before) else GONE
    elif deed == "remove":
        await store.delete_memory(memory_id)
        text = GONE
    else:
        entry = mem.entry_from_row(row)
        root = mem.project_root_of(entry.scope)
        links: dict[str, Any] = {}
        if root is not None and root.is_dir():
            links = await asyncio.to_thread(mem.links_of, root, "", files=entry.files, symbols=entry.symbols)
        await store.update_memory(memory_id, **links, stale=False)
        text = "It stays as it is."
    return MemoryAnswer(done=True, text=text)


# ------------------------------------------------------------------ in the terminal

_DEEDS: dict[str, tuple[MemoryDeed, str]] = {
    "undo": ("undo", "kept"), "true": ("still_true", "changed"), "remove": ("remove", "changed")
}  # fmt: skip


def spoken(told: dict[str, Any], *, can_type: bool = True) -> list[str]:
    """The same lines for the terminal, from the data of a `memory_event`, with the commands that stand for the buttons."""
    notes = [MemoryNote.model_validate(n) for n in told["notes"]]
    numbered = [(f"{n}. " if len(notes) > 1 else "", note) for n, note in enumerate(notes, start=1)]
    number = " <number>" if len(notes) > 1 else ""
    undo, still = f"To undo it, type /memory undo{number}", f"Type /memory true{number} or /memory remove{number}"
    if not can_type:
        undo = still = "You can change it in the app: Settings, Memory"
    lines, places = [], []
    for project, where in ((True, "this project"), (False, "all projects")):
        if kept := [f"{no}{n.text}" for no, n in numbered if n.kind == "kept" and n.project == project]:
            places.append(f"for {where}: {'; '.join(kept)}")
    if places:
        lines.append(f"Remembered {', and '.join(places)}. {undo}")
    changed = [(no, n) for no, n in numbered if n.kind == "changed"]
    return lines + [f"A pinned note may be out of date, because {n.why}: {no}{n.text}. {still}" for no, n in changed]


async def typed(store: SessionStore, words: str, told: dict[str, Any]) -> str:
    """Do what `/memory undo`, `/memory true` or `/memory remove` says about the last line, and say what came of it."""
    command, _, which = words.strip().partition(" ")
    if command not in _DEEDS:
        return "Type /memory undo, /memory true or /memory remove, with the number of the note when there are several."
    deed, kind = _DEEDS[command]
    notes = [(str(n), note) for n, note in enumerate(told.get("notes") or [], start=1) if note["kind"] == kind]
    chosen = [note for number, note in notes if which.strip() in ("", number)]
    if not chosen:
        return "There is no such note about the memory in this chat."
    if len(chosen) > 1:
        return f"Say which one, such as /memory {command} {notes[0][0]}."
    return (await answer(store, told["message_id"], chosen[0]["memory_id"], deed)).text
