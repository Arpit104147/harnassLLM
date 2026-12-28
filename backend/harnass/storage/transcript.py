"""Lossless secret-scrubbed JSONL transcript logger and FTS5 query sanitizer."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from harnass.models import ChatMessage, utc_now_iso
from harnass.scrubber import SecretScrubber
from harnass.text_files import read_own


# Words of any language: everything between spaces and punctuation marks
_FTS_TOKEN_RE = re.compile(r"[^\s!-/:-@\[-^`{-~]+")


def _scrub_value(val: Any) -> Any:
    if isinstance(val, str):
        return SecretScrubber.scrub(val)
    if isinstance(val, dict):
        return {k: _scrub_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_scrub_value(item) for item in val]
    return val


def words_of(text: str) -> list[str]:
    """Return the words of a text in any language, without the marks between them."""
    return [t for t in _FTS_TOKEN_RE.findall(text) if any(c.isalnum() for c in t)]


def build_fts_queries(raw_query: str) -> list[str]:
    """Convert arbitrary user/agent search text into safe FTS5 MATCH expressions.

    Returns `[strict_and_query]` followed by `[relaxed_or_query]` when multiple terms exist.
    """
    tokens = words_of(raw_query)
    if not tokens:
        return []
    # Deduplicate preserving order cleanly
    seen: set[str] = set()
    unique: list[str] = []
    for tok in tokens:
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            unique.append(tok)

    quoted = [f'"{t}"' for t in unique[:10]]
    and_expr = " AND ".join(quoted)
    if len(quoted) == 1:
        return [and_expr]
    or_expr = " OR ".join(quoted)
    return [and_expr, or_expr]


class TranscriptLogger:
    """Appends lossless, secret-scrubbed turn events to `.harness/sessions/<id>/transcript.jsonl`."""

    @staticmethod
    def append_message(
        transcript_path: Path,
        turn_index: int,
        message: ChatMessage,
    ) -> None:
        """Append one scrubbed ChatMessage record to `transcript.jsonl`."""
        record = {
            "type": "message",
            "turn_index": turn_index,
            "role": message.role,
            "content": SecretScrubber.scrub(message.content),
            "thinking": SecretScrubber.scrub(message.thinking),
            "tool_calls": [
                {
                    "id": tc.id,
                    "name": tc.name,
                    "arguments": _scrub_value(tc.arguments),
                    "repaired": tc.repaired,
                }
                for tc in message.tool_calls
            ],
            "tool_call_id": message.tool_call_id,
            "name": message.name,
            "model_id": message.model_id,
            "created_at": message.created_at,
        }
        transcript_path.parent.mkdir(parents=True, exist_ok=True)
        with transcript_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    @staticmethod
    def append_marker(
        transcript_path: Path,
        kind: str,
        data: dict[str, Any],
    ) -> None:
        """Append a rollover, checkpoint, or model-switch marker line to `transcript.jsonl`."""
        record = {
            "type": kind,
            "timestamp": utc_now_iso(),
            "data": _scrub_value(data),
        }
        transcript_path.parent.mkdir(parents=True, exist_ok=True)
        with transcript_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    @staticmethod
    def read_entries(transcript_path: Path) -> list[dict[str, Any]]:
        """Parse all JSONL records from `transcript.jsonl`."""
        if not transcript_path.exists():
            return []
        entries: list[dict[str, Any]] = []
        for raw_line in read_own(transcript_path).split("\n"):
            line = raw_line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    entries.append(parsed)
            except ValueError:
                continue
        return entries
