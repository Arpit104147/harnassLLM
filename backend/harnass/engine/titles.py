"""The name of a chat, from its first message. No model is asked."""

from __future__ import annotations

import re

_TITLE_GREETING_RE = re.compile(
    r"^(?:(?:hi|hello|hey|yo|greetings)(?:\s+there)?[\s,!.?:-]+)+",
    re.IGNORECASE,
)
_TITLE_LEAD_IN_RE = re.compile(
    r"^(?:(?:can|could|would|will)\s+you(?:\s+please)?|please|help\s+me(?:\s+to)?|i\s+(?:want|need)\s+(?:you\s+)?to|tell\s+me(?:\s+about)?)\s+",
    re.IGNORECASE,
)


def derive_session_title(prompt_text: str, max_len: int = 48) -> str:
    """Build a concise chat title from the user's first message (0 LLM tokens)."""
    cleaned = prompt_text.strip()
    if cleaned.startswith("/plan "):
        cleaned = cleaned[6:].strip()
    elif cleaned.startswith("/job "):
        cleaned = cleaned[5:].strip()
    elif cleaned.startswith("/skill "):
        parts = cleaned[7:].strip().split(None, 1)
        cleaned = parts[1] if len(parts) == 2 else cleaned
    first_line = next((ln.strip() for ln in cleaned.splitlines() if ln.strip()), "")
    collapsed = " ".join(first_line.split()).lstrip("#>*- ").strip()
    if not collapsed:
        return "New Session"
    shortened = _TITLE_GREETING_RE.sub("", collapsed).strip()
    shortened = _TITLE_LEAD_IN_RE.sub("", shortened).strip()
    candidate = shortened or collapsed
    candidate = candidate.rstrip("?!.,;:") or candidate
    if candidate and candidate[0].islower():
        candidate = candidate[0].upper() + candidate[1:]
    if len(candidate) <= max_len:
        return candidate
    cut = candidate[: max_len - 1].rsplit(" ", 1)[0].strip()
    return f"{cut or candidate[: max_len - 1]}..."
