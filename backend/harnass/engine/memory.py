"""Cross-chat persistent memory: zero-latency extraction, secret scrubbing, and KV-stable formatting."""

from __future__ import annotations

import re
from typing import Literal

from harnass.engine.prompt import estimate_tokens
from harnass.models import utc_now_iso
from harnass.scrubber import SecretScrubber
from harnass.storage.transcript import words_of
from pydantic import BaseModel, Field


MemoryCategory = Literal["preference", "fact", "setup", "decision"]

MAX_MEMORY_TOKENS = 250
MAX_MEMORY_CHARS = 320
MAX_MATCHED_MEMORIES = 5
MAX_PINNED_MEMORIES = 6

# High-signal explicit cues for zero-LLM-cost extraction after user turns.
_EXTRACTION_RULES: tuple[tuple[re.Pattern[str], MemoryCategory], ...] = (
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(?:please\s+)?remember\s+(?:that\s+)?(.{6,220}?)(?=[.!?](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "fact",
    ),
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(?:from\s+now\s+on,?\s+)(.{6,220}?)(?=[.!?](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "preference",
    ),
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(i\s+(?:always|usually|strictly)\s+(?:prefer|use|want)\s+.{4,180}?)(?=[.!?](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "preference",
    ),
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(never\s+(?:use|suggest|run|add|install|commit)\s+.{4,180}?)(?=[.!?](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "preference",
    ),
    (
        re.compile(
            r"(?:^|[.!?\n]\s*)(my\s+(?:laptop|machine|computer|pc|os|system|distro|cpu|gpu|ram|setup|editor|shell|stack)\s+(?:is|has|runs|uses)\s+.{4,180}?)(?=[.!?](?:\s|$)|\n|$)",
            re.IGNORECASE,
        ),
        "setup",
    ),
)

_SECRET_LIKE_RE = re.compile(
    r"(?i)(?:password|passwd|api[_\s-]?key|secret[_\s-]?key|access[_\s-]?token|bearer\s+\S+|sk-[a-z0-9]{12,}|ghp_[a-z0-9]{12,}|github_pat_[a-z0-9_]{12,})"
)
_EMPTY_QUERY_WORDS = frozenset(
    {
        "the", "and", "for", "that", "this", "with", "from", "what", "how", "why",
        "when", "where", "who", "you", "your", "are", "was", "were", "have", "has",
        "can", "could", "would", "should", "will", "about", "into", "please", "tell",
    }
)


class MemoryEntry(BaseModel):
    """A persistent cross-chat memory item stored in SQLite."""

    id: int
    scope: str = "global"  # "global" | "project:<abs_path>" | "space:<id>"
    category: MemoryCategory = "fact"
    content: str
    source_session_id: str = ""
    pinned: bool = False
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


def normalize_memory_text(text: str) -> str:
    """Collapse whitespace, scrub secrets, and cap length."""
    cleaned = " ".join((text or "").strip().split()).rstrip(".,;:")
    scrubbed = SecretScrubber.scrub(cleaned)
    if len(scrubbed) > MAX_MEMORY_CHARS:
        scrubbed = scrubbed[: MAX_MEMORY_CHARS - 3].rsplit(" ", 1)[0].strip() + "..."
    return scrubbed


def is_safe_to_remember(text: str) -> bool:
    """Reject empty, redacted, or credential-like snippets before storing."""
    if not text or len(text.strip()) < 6:
        return False
    if "[REDACTED]" in text or _SECRET_LIKE_RE.search(text):
        return False
    return True


def extract_memories(user_text: str) -> list[tuple[MemoryCategory, str]]:
    """Deterministically pull explicit memory cues from a user message (0 LLM tokens)."""
    if not user_text or user_text.lstrip().startswith("/"):
        return []
    found: list[tuple[MemoryCategory, str]] = []
    seen: set[str] = set()
    for pattern, category in _EXTRACTION_RULES:
        for match in pattern.finditer(user_text):
            raw = match.group(1)
            candidate = normalize_memory_text(raw)
            if not is_safe_to_remember(candidate):
                continue
            key = candidate.lower()
            if key in seen:
                continue
            seen.add(key)
            found.append((category, candidate))
    return found[:3]


def build_memory_query(text: str) -> str:
    """Build a safe SQLite FTS5 OR query from the salient words of a message."""
    words = [
        w.lower()
        for w in dict.fromkeys(words_of(text))
        if (len(w) > 2 or not w.isascii()) and w.lower() not in _EMPTY_QUERY_WORDS
    ][:10]
    if not words:
        return ""
    return " OR ".join(f'"{w.replace(chr(34), "")}"*' if len(w) > 3 else f'"{w.replace(chr(34), "")}"' for w in words)


def memory_scopes_for(*, workspace_root: str = "", space_id: str = "", chat_only: bool = False) -> list[str]:
    """Return the active scopes whose memories apply to a session."""
    scopes = ["global"]
    if space_id:
        scopes.append(f"space:{space_id}")
    if not chat_only and workspace_root:
        scopes.append(f"project:{workspace_root}")
    return scopes


def format_memory_block(
    entries: list[MemoryEntry],
    *,
    header: str = "[Remembered about the user]",
    token_cap: int = MAX_MEMORY_TOKENS,
) -> str:
    """Format memories compactly within a hard token cap."""
    if not entries or token_cap <= 10:
        return ""
    lines = [header]
    used = estimate_tokens(header)
    added = 0
    for item in entries:
        line = f"- {item.content}"
        cost = estimate_tokens(line) + 1
        if used + cost > token_cap:
            break
        lines.append(line)
        used += cost
        added += 1
    return "\n".join(lines) if added else ""
