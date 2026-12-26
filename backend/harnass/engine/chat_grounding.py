"""Zero-system-prompt-token anti-hallucination helpers for Chat mode (<2 ms, 0 LLM calls).

1. `try_calculate`: deterministic arithmetic via `calculator.py` (no false positives on prose).
2. `check_freshness`: reuses `research_checks.web_rule` to nudge or enforce web search on factual/current queries.
3. `verify_chat_answer`: post-answer check for fabricated URLs and unverified quotes against retrieved sources/web outputs.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from harnass.engine import research_checks
from harnass.engine.calculator import CalcError, calculate
from harnass.models import DocumentSource


GroundingStatus = Literal["none", "grounded", "check_sources", "stale_risk"]

_PERCENT_OF_RE = re.compile(
    r"^\W*(?:what(?:'s| is)|calculate|compute|work out|find)?\W*"
    r"(\d+(?:\.\d+)?)\s*%\s*of\s*([\d,]+(?:\.\d+)?)\W*$",
    re.IGNORECASE,
)
_WORD_OPS = (
    (re.compile(r"\bmultiplied\s+by\b|\btimes\b", re.IGNORECASE), "*"),
    (re.compile(r"\bdivided\s+by\b", re.IGNORECASE), "/"),
    (re.compile(r"\bplus\b", re.IGNORECASE), "+"),
    (re.compile(r"\bminus\b", re.IGNORECASE), "-"),
    (re.compile(r"\bsquared\b", re.IGNORECASE), "^2"),
    (re.compile(r"\bcubed\b", re.IGNORECASE), "^3"),
    (re.compile(r"\bto\s+the\s+power\s+of\b", re.IGNORECASE), "^"),
)
_MATH_TOKEN_RE = re.compile(
    r"^(?:\s*(?:\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+"
    r"|\b(?:sqrt|sin|cos|tan|deg|ln|log|exp|pi|e)\b"
    r"|\*\*|[+\-*/^()×÷−π]))+\s*$"
)
_URL_RE = re.compile(r"https?://[^\s<>()\[\]\"'`]+", re.IGNORECASE)
_QUOTE_RE = re.compile(r'[“"]([^"”\n]{18,320})[”"]')
_TRAILING_URL_PUNCT = ".,;:!?)'\"”]"
_EXEMPT_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "example.com", "example.org"})


@dataclass(frozen=True)
class CalcCheck:
    expression: str
    formatted: str
    turn_note: str


class ChatGroundingInfo(BaseModel):
    """Compact grounding metadata attached to a Chat mode `done` event."""

    status: GroundingStatus = "none"
    calc_note: str = ""
    unverified_urls: list[str] = Field(default_factory=list)
    unverified_quotes: int = 0
    verified_quotes: int = 0
    freshness_nudge: bool = False
    doc_miss: bool = False


def _format_number(val: float) -> str:
    if not math.isfinite(val):
        raise CalcError("non-finite result")
    if abs(val) < 1e15 and abs(val - round(val)) < 1e-9:
        return f"{int(round(val)):,}"
    return f"{val:,.8f}".rstrip("0").rstrip(".")


def try_calculate(user_text: str) -> CalcCheck | None:
    """Evaluate a pure arithmetic/percentage question deterministically, or return None on prose."""
    stripped = (user_text or "").strip()
    if not stripped or len(stripped) > 180 or "\n" in stripped:
        return None

    if m := _PERCENT_OF_RE.match(stripped):
        pct_raw, base_raw = m.group(1), m.group(2).replace(",", "")
        expr = f"({pct_raw} / 100) * {base_raw}"
        try:
            val = calculate(expr)
            fmt = _format_number(val)
        except CalcError:
            return None
        display = f"{pct_raw}% of {m.group(2)} = {fmt}"
        return CalcCheck(
            expression=f"{pct_raw}% of {m.group(2)}",
            formatted=display,
            turn_note=f"[Verified calculation: {display}. Use this exact number.]",
        )

    lead = research_checks._ASKS_SUM.match(stripped)
    rest = stripped[lead.end() :].rstrip("?.! ").strip() if lead else stripped.rstrip("?.! ").strip()
    if not rest or not re.search(r"\d", rest):
        return None

    normalized = re.sub(r"(?<=\d),(?=\d{3}\b)", "", rest)
    for pat, repl in _WORD_OPS:
        normalized = pat.sub(f" {repl} ", normalized)
    normalized = re.sub(r"\bsquare\s+root\s+of\s+([\d.,()]+)", r"sqrt(\1)", normalized, flags=re.IGNORECASE)
    normalized = " ".join(normalized.split())
    if not re.search(r"[+\-*/^×÷−]|\b(?:sqrt|sin|cos|tan|deg|ln|log|exp)\s*\(", normalized):
        return None
    if not _MATH_TOKEN_RE.fullmatch(normalized):
        return None
    try:
        val = calculate(normalized)
        fmt = _format_number(val)
    except CalcError:
        return None
    display = f"{rest} = {fmt}"
    return CalcCheck(
        expression=rest,
        formatted=display,
        turn_note=f"[Verified calculation: {display}. Use this exact number.]",
    )


def check_freshness(user_text: str, *, web_enabled: bool) -> tuple[bool, str]:
    """Return `(needs_web_nudge_when_off, per_turn_note_when_on)` using `research_checks.web_rule`."""
    stripped = (user_text or "").strip()
    if not stripped or stripped.startswith("/"):
        return False, ""
    if try_calculate(stripped) is not None:
        return False, ""
    if research_checks.web_rule(stripped) != "web":
        return False, ""
    if web_enabled:
        return False, "[Current or specific factual query: call `web` to check live sources before answering.]"
    return True, ""


def _clean_url(raw: str) -> str:
    url = raw.rstrip(_TRAILING_URL_PUNCT)
    while url.endswith(")") and url.count(")") > url.count("("):
        url = url[:-1]
    return url


def _norm_url_key(raw: str) -> tuple[str, str]:
    try:
        parts = urlsplit(_clean_url(raw))
    except ValueError:
        return "", ""
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = parts.path.rstrip("/").lower()
    return host, path


def extract_urls(text: str) -> list[str]:
    seen: list[str] = []
    for m in _URL_RE.finditer(text or ""):
        cleaned = _clean_url(m.group(0))
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


def _strip_fenced_code(text: str) -> str:
    return re.sub(r"```[\s\S]*?```", " ", text or "")


def verify_chat_answer(
    answer_text: str,
    *,
    user_text: str = "",
    sources: list[DocumentSource] | None = None,
    inline_doc_texts: list[str] | None = None,
    web_outputs: list[str] | None = None,
    calc_note: str = "",
    freshness_nudge: bool = False,
    doc_miss: bool = False,
) -> ChatGroundingInfo | None:
    """Verify URLs and direct quotes in a Chat reply against retrieved passages and web outputs."""
    prose = _strip_fenced_code(answer_text)
    src_list = sources or []
    inline_list = inline_doc_texts or []
    web_list = web_outputs or []

    if web_list:
        freshness_nudge = False

    passage_texts = [p.text for s in src_list for p in s.passages]
    corpus_parts = [*passage_texts, *inline_list, *web_list]
    has_sources = bool(corpus_parts)

    allowed_exact: set[tuple[str, str]] = set()
    allowed_hosts: set[str] = set()
    for chunk in (*corpus_parts, user_text):
        for u in extract_urls(chunk):
            host, path = _norm_url_key(u)
            if host:
                allowed_exact.add((host, path))
                allowed_hosts.add(host)

    unverified_urls: list[str] = []
    for u in extract_urls(prose):
        host, path = _norm_url_key(u)
        if not host or host in _EXEMPT_HOSTS:
            continue
        if (host, path) in allowed_exact:
            continue
        # Allow root domain mention if a deeper path on that exact host was in the sources
        if not path and host in allowed_hosts:
            continue
        # When sources were used (or web was off and user gave no such URL), flag invented URLs
        if has_sources or host not in allowed_hosts:
            unverified_urls.append(u)

    verified_quotes = 0
    unverified_quotes = 0
    if has_sources and len(" ".join(corpus_parts)) <= 120_000:
        combined_corpus = "\n\n".join(corpus_parts)
        for m in _QUOTE_RE.finditer(prose):
            snippet = m.group(1).strip()
            if len(snippet.split()) < 4:
                continue
            if user_text and research_checks.quote_in(user_text, snippet):
                continue
            if research_checks.quote_in(combined_corpus, snippet):
                verified_quotes += 1
            else:
                unverified_quotes += 1

    status: GroundingStatus = "none"
    if unverified_urls or unverified_quotes > 0:
        status = "check_sources"
    elif has_sources and not doc_miss:
        status = "grounded"
    elif freshness_nudge:
        status = "stale_risk"

    if (
        status == "none"
        and not calc_note
        and not freshness_nudge
        and not doc_miss
        and not unverified_urls
    ):
        return None

    return ChatGroundingInfo(
        status=status,
        calc_note=calc_note,
        unverified_urls=unverified_urls[:5],
        unverified_quotes=unverified_quotes,
        verified_quotes=verified_quotes,
        freshness_nudge=freshness_nudge,
        doc_miss=doc_miss,
    )
