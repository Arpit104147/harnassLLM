"""Halves of letters. An emoji is two of them in JSON, and an old file name can hold one. No file, database or service takes them."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Annotated, Any

from pydantic import AfterValidator

#: Shown in the place of a letter that nobody can read
UNKNOWN = "\ufffd"
_HALF = re.compile("[\ud800-\udfff]")
_WRITTEN_HALF = re.compile(rb"\\u[dD][89a-fA-F]")


def whole(text: str) -> str:
    """Join two halves that belong together, and put a sign in the place of one that is alone."""
    if text.isascii() or not _HALF.search(text):
        return text
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def whole_in(value: Any) -> Any:
    """Do the same for every text inside a value of JSON."""
    if isinstance(value, str):
        return whole(value)
    if isinstance(value, dict):
        return {whole_in(name): whole_in(item) for name, item in value.items()}
    if isinstance(value, list | tuple):
        return [whole_in(item) for item in value]
    return value


WholeText = Annotated[str, AfterValidator(whole)]


class Joiner:
    """Reads the pieces of an answer. A service can send the first half of a letter in one piece, and the second in the next."""

    def __init__(self) -> None:
        self._first: dict[tuple[str | int, ...], str] = {}

    def read(self, piece: str) -> Any:
        """Return what a piece of JSON says. Raises ValueError when it is none."""
        value = json.loads(piece)
        return self._joined(value, ()) if self._first or _HALF.search(piece) or _WRITTEN_HALF.search(piece.encode("utf-8", "replace")) else value

    def _joined(self, value: Any, place: tuple[str | int, ...]) -> Any:
        if isinstance(value, dict):
            return {name: self._joined(item, (*place, name)) for name, item in value.items()}
        if isinstance(value, list):
            return [self._joined(item, (*place, at)) for at, item in enumerate(value)]
        if not isinstance(value, str) or not value:
            return value
        text = self._first.pop(place, "") + value
        if "\ud800" <= text[-1] <= "\udbff":
            self._first[place], text = text[-1], text[:-1]
        return whole(text)


def cleaned_json(body: bytes) -> bytes:
    """Return the body of a request without halves. Anything that is no JSON stays as it is."""
    if not _WRITTEN_HALF.search(body):
        return body
    try:
        return json.dumps(whole_in(json.loads(body)), ensure_ascii=False).encode()
    except ValueError:
        return body


def real_path(folder: Path, shown: str) -> Path:
    """Return the place of a file in a folder. Where its name was shown with a sign, the only one that looks like this counts."""
    place = folder
    for name in Path(shown).parts:
        if UNKNOWN in name and not os.path.lexists(place / name):
            try:
                same = [other for other in os.listdir(place) if whole(other) == name]
            except OSError:
                same = []
            name = same[0] if len(same) == 1 else name
        place /= name
    return place
