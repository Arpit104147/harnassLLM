"""Look up what was said earlier in a chat, after the app has put those messages away."""

from __future__ import annotations

import re
from pathlib import Path

from harnass.models import FtsHit, SessionInfo, ToolCall, ToolExecutionResult
from harnass.storage import SessionStore


_MAX_PASSAGES = 5
# A line such as "My address is:" says little without the lines after it
_ENOUGH_CHARS = 300
_NEXT_MESSAGE_RE = re.compile(r"#{2,3} (?:Turn \d|User|Assistant|Tool|System)\b")
_SPEAKERS = {"user": "The user", "assistant": "You"}


def _passage(hit: FtsHit, lines: list[str]) -> tuple[str, range]:
    """Return the found text with the lines after it, and which lines of the file that is."""
    text, end = hit.snippet, hit.line_no
    while end < len(lines) and len(text) + len(lines[end]) < _ENOUGH_CHARS:
        if _NEXT_MESSAGE_RE.match(lines[end]):
            break
        text += f"\n{lines[end]}"
        end += 1
    return text.strip(), range(hit.line_no, end + 1)


async def recall(store: SessionStore, session: SessionInfo, tc: ToolCall) -> ToolExecutionResult:
    """Find the passages of this chat that fit a few words, and return them in their order."""
    query = str(tc.argument("query", "pattern") or "").strip()
    files: dict[str, list[str]] = {}
    shown: set[tuple[str, int]] = set()
    passages: list[tuple[int, int, str]] = []
    for hit in await store.search_archive_fts(session.id, query, limit=40):
        # The heading of a file only repeats what is in its messages
        if hit.role == "meta" or (hit.file_path, hit.line_no) in shown:
            continue
        if hit.file_path not in files:
            try:
                files[hit.file_path] = Path(hit.file_path).read_text(encoding="utf-8").splitlines()
            except OSError:
                files[hit.file_path] = []
        text, part = _passage(hit, files[hit.file_path])
        shown |= {(hit.file_path, n) for n in part}
        speaker = _SPEAKERS.get(hit.role, "A tool")
        passages.append((hit.turn_index, hit.line_no, f"[{speaker}, message {hit.turn_index}] {text}"))
        if len(passages) == _MAX_PASSAGES:
            break
    found = "\n\n".join(text for _, _, text in sorted(passages))
    return ToolExecutionResult(
        tool_call_id=tc.id,
        tool_name=tc.name,
        ok=True,
        output=found or "(Nothing found. Try other words, or say that you cannot find it.)",
    )
