"""Finds the code files that a command wrote, and names the mistakes in them.

The edit tool looks at a file before it saves it. But a model can also write one with
`cat > game.js`, and then nobody had looked.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path

from harnass.engine import code_craft, syntax_check
from harnass.tools.fs import check_syntax

#: More than this come from a checkout or a tool that formats, and not from the model
MAX_FILES = 12
_MAX_BYTES = 400_000
_MAX_ENTRIES = 20_000
_SLACK_NS = 20_000_000  # the clock of the disk is a little behind
SKIPPED_FOLDERS = frozenset(
    "node_modules bower_components vendor venv env __pycache__ site-packages target dist build out coverage "
    "graphify-out".split()
)
CODE_SUFFIXES = frozenset({".py", ".html", ".htm", ".css", ".json", ".toml", ".yaml", ".yml", *syntax_check._TREE})


class FileWatch:
    """Remembers when a command began, to know afterwards which files it wrote."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.began = time.time_ns() - _SLACK_NS

    def written(self) -> list[Path]:
        """Return the code files that were written since then, or nothing when there are too many."""
        found: list[Path] = []
        for entry in walk(self.root):
            try:
                facts = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if facts.st_mtime_ns < self.began or not 0 < facts.st_size <= _MAX_BYTES:
                continue
            if Path(entry.name).suffix.lower() in CODE_SUFFIXES and ".min." not in entry.name:
                found.append(Path(entry.path))
                if len(found) > MAX_FILES:
                    return []
        return sorted(found)


def walk(root: Path, limit: int = _MAX_ENTRIES) -> Iterator[os.DirEntry[str]]:
    """Go through the files of a project, without those that others have made."""
    folders = [str(root)]
    seen = 0
    while folders:
        try:
            with os.scandir(folders.pop()) as entries:
                for entry in entries:
                    seen += 1
                    if seen > limit:
                        return
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in SKIPPED_FOLDERS and not entry.name.startswith("."):
                            folders.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        yield entry
        except OSError:
            continue


def note_for(paths: list[Path], root: Path) -> str:
    """Return what to tell the model about these files. Often nothing."""
    notes = []
    for path in paths:
        try:
            text = path.read_text("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if path.suffix == ".json" and path.name.startswith(("tsconfig", "jsconfig")):
            continue  # comments are allowed there
        name = path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
        if mistake := check_syntax(path, text) or syntax_check.first_mistake(path, text):
            notes.append(f"`{name}` is saved, but it cannot run: {mistake}. Repair it now.")
        elif craft := code_craft.long_lines(path, None, text):
            notes.append(f"`{name}`: {craft}")
    if not notes:
        return ""
    return "\n".join([*notes[:4], "Write files with `edit`: it finds such mistakes before it saves, and can be undone."])
