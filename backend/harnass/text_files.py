"""Reading small text files that a person or a crash may have left in an unusual state. Their letters never make it fail."""

from __future__ import annotations

from pathlib import Path


def read_text(path: Path) -> str:
    """Read a file that people write by hand. Raises OSError only."""
    return text_of(path.read_bytes())


def text_of(raw: bytes) -> str:
    """Return a text in UTF-8, or as the editors of Windows save it."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        cut = error.start >= len(raw) - 3  # in the middle of the last letter
        text = raw.decode("utf-8-sig" if cut else "cp1252", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_own(path: Path) -> str:
    """Read a file that the app writes itself. It is always UTF-8, but a crash can cut it off in the middle of a letter."""
    return path.read_text(encoding="utf-8", errors="replace")
