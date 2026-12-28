"""The text of attached files: what a message says about one, and its passages."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from harnass.models import Attachment


PASSAGE_TOKENS = 250
HEADING_CHARS = 600


def rough_tokens(text: str) -> int:
    """Estimate the tokens. Letters such as Hindi's take a model far more of them than Latin ones."""
    other = sum(1 for c in text if c > "ɏ")
    return max(1, round((len(text) - other) / 3.7 + other / 1.6))


def content(item: Attachment) -> dict[str, Any]:
    """Return `{"unit", "pages", "headings", "blocks"}` of an attached file."""
    if item.kind == "document":
        return json.loads(Path(f"{item.path}.doc.json").read_text(encoding="utf-8"))
    body = Path(item.path).read_text(encoding="utf-8", errors="replace")
    headings = re.findall(r"^#{1,4}[ \t]+(.+?)[ \t#]*$", body, re.MULTILINE)
    return {"unit": "lines", "pages": 0, "headings": [h[:80] for h in headings[:60]], "blocks": [["", body]]}


def size(doc: dict[str, Any]) -> int:
    return sum(rough_tokens(text) for _, text in doc["blocks"])


def _cut(line: str, limit: int) -> list[str]:
    """Cut a line that is longer than a passage, after a sentence if one ends late enough."""
    pieces = []
    while len(line) > limit:
        at = max(line.rfind(mark, limit // 2, limit) for mark in (". ", "। ", "? ", "! "))
        at = at + 1 if at > 0 else line.rfind(" ", limit // 2, limit)
        at = at if at > 0 else limit
        pieces.append(line[:at].rstrip())
        line = line[at:].lstrip()
    return [*pieces, line]


def passages(doc: dict[str, Any]) -> list[tuple[str, str]]:
    """Cut a file into `(place, text)` of about 250 tokens that know where they are from."""
    by_lines = doc["unit"] == "lines"
    return [passage for place, body in doc["blocks"] for passage in _cut_block(place, body, by_lines=by_lines)]


def _cut_block(place: str, body: str, *, by_lines: bool) -> list[tuple[str, str]]:
    """Cut one page or section. A few lines left over at its end go to the passage before them."""
    found: list[tuple[str, str]] = []
    held: list[str] = []
    first = last = held_tokens = previous_first = 0

    def _keep(*, at_end: bool = False) -> None:
        nonlocal previous_first
        if not (text := "\n".join(held).strip()):
            return
        start = first
        # A few lines left over would be a passage that says nothing alone
        if at_end and found and held_tokens < PASSAGE_TOKENS // 4:
            text = f"{found.pop()[1]}\n{text}"
            start = previous_first
        previous_first = start
        found.append((f"{start}–{last}" if by_lines else place, text))

    for number, line in enumerate(body.split("\n"), 1):
        # A Latin letter is about a quarter of a token, a Hindi one more than half
        per_token = max(1.0, len(line) / rough_tokens(line))
        for piece in _cut(line, int(PASSAGE_TOKENS * per_token)):
            tokens = rough_tokens(piece)
            if held and held_tokens + tokens > PASSAGE_TOKENS:
                _keep()
                held, held_tokens = [], 0
            if not held:
                first = number
            last = number
            held.append(piece)
            held_tokens += tokens
    _keep(at_end=True)
    return found


def title(item: Attachment) -> str:
    return f"{item.name}, {item.pages:,} page{'s' if item.pages != 1 else ''}" if item.pages else item.name


def in_message(item: Attachment) -> str:
    """Return what the message with the file says about it. It has to stay the same every time."""
    try:
        doc = content(item)
    except (OSError, ValueError):
        return f"[File {item.name} is no longer available]"
    if item.use == "parts":
        headings = "; ".join(doc["headings"])
        if len(headings) > HEADING_CHARS:
            headings = f"{headings[:HEADING_CHARS].rsplit(';', 1)[0]}; …"
        note = "It is long. The passages that fit each question are given with the question."
        return f"[File: {title(item)}. {note}]" + (f"\nHeadings: {headings}" if headings else "")
    return f"[File: {title(item)}]\n{whole_text(doc)}"


def whole_text(doc: dict[str, Any]) -> str:
    if doc["unit"] == "page":
        return "\n\n".join(f"[Page {place}]\n{text}" for place, text in doc["blocks"] if text)
    return "\n\n".join(text for _, text in doc["blocks"])
