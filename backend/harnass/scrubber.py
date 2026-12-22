"""Redacts credentials before text reaches the model, logs, or disk.

Kept free of other harnass imports so the storage, tools and engine packages can all use it.
"""

from __future__ import annotations

import re


_KEY_LABEL = r"[A-Z0-9 ]*PRIVATE KEY-----"

# Formats that are credentials wherever they appear
_TOKEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        # A whole key, or one cut off before its END line (then: the lines of key data)
        re.compile(
            rf"-----BEGIN {_KEY_LABEL}"
            rf"(?:[\s\S]*?-----END {_KEY_LABEL}|(?:[^\n]*\n[^\n]*[A-Za-z0-9+/=]{{24,}})+[^\n]*)"
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r"\bsk-(?:unsloth|proj|live|test|ant|or)?-?[A-Za-z0-9_\-]{12,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{12,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-+/=]{12,}"), r"\1[REDACTED_TOKEN]"),
)

# `NAME = value`, but not `NAME == value`, `NAME => value` or `NAME =~ value`
_ASSIGNMENT_RE = re.compile(
    r"(?i)\b([A-Z0-9_]*(?:API_?KEY|ACCESS_KEY|SECRET(?:_KEY)?|PASSWORD|PASSWD|TOKEN|PRIVATE_KEY))"
    r"([ \t]*=(?![=>~])[ \t]*)"
    r"('[^'\n]*'|\"[^\"\n]*\"|[^\s'\"`&]+)"
)
# Empty, ${VAR}, <token>, %(name)s, *** and plain keywords or short numbers
_PLACEHOLDER_RE = re.compile(
    r"(?i)[$<{%*.].*|(?:true|false|none|null|nil|undefined|yes|no|on|off|\d{1,5})?"
)
_CODE_CHARS_RE = re.compile(r"[()\[\]{},;<>]")
# Letters only, joined by separators: access_token, form.password, x-auth-token
_WORDS_RE = re.compile(r"[A-Za-z_]+(?:[ .\-/:]+[A-Za-z_]+)*")

REDACTION_MARKER_RE = re.compile(r"\[REDACTED(?:_[A-Z_]+)?\]")


def _is_literal_secret(name: str, equals: str, value: str, quoted: bool) -> bool:
    """Tell a real credential apart from ordinary code such as `token = get_token()`."""
    if _PLACEHOLDER_RE.fullmatch(value) or value.lower() == name.lower():
        return False
    if name.isupper() and equals == "=":
        # .env and shell style: whatever follows is the value itself
        return quoted or not _CODE_CHARS_RE.search(value)
    if _WORDS_RE.fullmatch(value):
        return False
    if quoted:
        return len(value) >= 6 and " " not in value
    # Without quotes, code has an expression here while URLs, logs and config have a value
    if _CODE_CHARS_RE.search(value):
        return False
    min_length, min_digits = (6, 1) if equals == "=" else (16, 3)
    return len(value) >= min_length and sum(ch.isdigit() for ch in value) >= min_digits


def _redact_assignment(match: re.Match[str]) -> str:
    name, equals, value = match.groups()
    quote = value[0] if value[0] in "'\"" else ""
    if not _is_literal_secret(name, equals, value.strip(quote) if quote else value, bool(quote)):
        return match.group(0)
    # Keep the quotes so a redacted line of code is still valid code
    return f"{name}{equals}{quote}[REDACTED]{quote}"


class SecretScrubber:
    """Deterministic zero-token regex scrubber protecting logs and prompts."""

    @staticmethod
    def scrub(text: str | None) -> str:
        """Replace recognized secrets/credentials in text with safe placeholders."""
        if not text:
            return ""
        cleaned = text
        for pattern, repl in _TOKEN_PATTERNS:
            cleaned = pattern.sub(repl, cleaned)
        return _ASSIGNMENT_RE.sub(_redact_assignment, cleaned)
