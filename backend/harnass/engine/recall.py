"""Find what was said earlier in a session, in the messages that the app has put away.

Small models do not think of looking something up, or look in the wrong place. So the app does it
for every new message, with the words of that message, and adds what fits. This needs no extra
answer from the model.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from harnass.models import ArchiveChunkRecord, FtsHit
from harnass.storage import SessionStore
from harnass.storage.transcript import words_of


_MAX_PASSAGES = 4
_MAX_TOTAL_CHARS = 1_600
# A line such as "My address is:" says little without the lines after it
_ENOUGH_CHARS = 320
# Above this length, we narrow down to high-signal identifiers/numbers/rare words instead of dropping recall
_LONG_MESSAGE_WORDS = 40
_MAX_QUERY_WORDS = 12
_SPEAKERS = {"user": "The user", "assistant": "You"}
_SPEAKERS_WITH_TOOLS = {"user": "The user", "assistant": "You", "tool": "Earlier tool result"}
_HEAD = "[From earlier in this chat, already looked up for you]"
# What the app looked up in attached files, see `doc_lookup`
FILES_HEAD = "[From the attached files, already looked up for you. Answer from this and name the place]"
# Words that say nothing about the subject. Those of other languages only cost a few tokens
_COMMON = frozenset(
    """
    a about above after again all also am an and any are as ask at be because been before but by
    can check could day did do does doing done dont each earlier else even ever every few find first
    for from get give go going good got had has have hello help her here hey him his how i if in into
    is it its just keep know last let like little long look lot made make many may me mean message
    might more most much must my need new next no not now of off ok okay old on once one only or other
    our out over own part please put question really right said same say see she should show so some
    something still such sure take tell than thank thanks that the their them then there these they
    thing things think this those time to today told too try two up us use used very want was way we
    well were what when where which while who why will with word words would write yes yet you your
    """.split()
)

_BROAD_RECAP_RE = re.compile(
    r"\b(?:recap|summarize\s+(?:what|our|the|everything)|summary\s+of\s+(?:what|our|this)|"
    r"what\s+(?:did|have)\s+we\s+(?:decide|decided|discuss|discussed|cover|covered|agree|agreed|talk|talked)|"
    r"catch\s+me\s+up)\b",
    re.IGNORECASE,
)
_RECAP_META_WORDS = frozenset(
    """
    recap summarize summary decide decided decisions discuss discussed discussion cover covered
    agree agreed agreement talk talked conversation chat session history far everything points
    key main point topics topic notes
    """.split()
)
_ENGLISH_SUFFIXES = (
    "ations",
    "ation",
    "ments",
    "ment",
    "ings",
    "ing",
    "ities",
    "ity",
    "ness",
    "ions",
    "ion",
    "ers",
    "ies",
    "ied",
    "ed",
    "es",
    "er",
    "ly",
    "s",
)
_IDENTIFIER_RE = re.compile(r"`([^`\n]{2,64})`|\b([A-Za-z_][A-Za-z0-9_]*_[A-Za-z0-9_]+|[A-Za-z0-9_/-]+\.[A-Za-z0-9]{1,8})\b")


def _fold(text: str) -> str:
    """Lowercase and fold Latin combining diacritics while preserving Indic/Cyrillic marks."""
    low = text.lower()
    out: list[str] = []
    for ch in unicodedata.normalize("NFD", low):
        # Strip only Latin non-spacing diacritics (0x0300..0x036F) so Hindi/Indic vowel signs stay intact
        if 0x0300 <= ord(ch) <= 0x036F:
            continue
        out.append(ch)
    return "".join(out)


def _stem(word: str) -> str:
    """Lightweight English stemmer aligned with SQLite FTS5 Porter stemming."""
    w = _fold(word)
    if len(w) <= 3 or w.isdigit():
        return w
    for suf in _ENGLISH_SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            base = w[: -len(suf)]
            if suf in ("ied", "ies"):
                return base + "i"
            if len(base) >= 2 and base[-1] == base[-2] and base[-1] not in "aeiou":
                base = base[:-1]
            return base
    if w.endswith("e") and len(w) >= 5:
        return w[:-1]
    return w


def _high_signal_tokens(text: str) -> set[str]:
    """Extract backticked terms, file paths, snake_case identifiers, and multi-digit numbers."""
    special: set[str] = set()
    for m in _IDENTIFIER_RE.finditer(text):
        raw = m.group(1) or m.group(2) or ""
        for w in words_of(raw):
            low = w.lower()
            if low not in _COMMON and (len(low) > 2 or low.isdigit()):
                special.add(low)
    for w in words_of(text):
        if w.isdigit() and len(w) >= 2:
            special.add(w)
    return special


def _telling_words(text: str) -> tuple[list[str], set[str], int]:
    """Return `(selected_query_words, high_signal_set, total_noncommon_count)`."""
    all_raw = [w.lower() for w in words_of(text)]
    non_common = {w for w in all_raw if w not in _COMMON and (len(w) > 2 or w.isdigit())}
    total_count = len(non_common)
    high_sig = _high_signal_tokens(text) & non_common
    ranked = sorted(
        non_common,
        key=lambda w: (
            0 if w in high_sig else 1,
            -len(w),
            w,
        ),
    )
    if total_count > _LONG_MESSAGE_WORDS:
        return ranked[:_MAX_QUERY_WORDS], high_sig, total_count
    return ranked, high_sig, total_count


def _bare(text: str) -> str:
    """Return a text without Markdown, to compare it."""
    return text.translate(str.maketrans("", "", "`*_")).strip("- …")


def _word_in_snippet(snippet: str, snippet_stems: set[str], word: str) -> bool:
    """Check exact, diacritic-folded, or Porter-stem match between `word` and `snippet`."""
    low_snip = snippet.lower()
    low_word = word.lower()
    if low_word in low_snip or low_word.rstrip("s") in low_snip:
        return True
    folded_snip = _fold(low_snip)
    folded_word = _fold(low_word)
    if folded_word in folded_snip:
        return True
    st = _stem(low_word)
    if st in snippet_stems:
        return True
    # Shared root prefix >= 5 chars (e.g. `migrat` in `migration` / `migrated`, `config` in `configured`)
    if len(st) >= 5 and any(tok.startswith(st[:5]) or st.startswith(tok[:5]) for tok in snippet_stems if len(tok) >= 5):
        return True
    return False


def _passage(hit: FtsHit, lines: list[str]) -> tuple[str, range]:
    """Return the found text with the rest of its paragraph, and which lines of the file that is."""
    text, end = hit.snippet, hit.line_no
    while end < len(lines) and lines[end].strip() and len(text) + len(lines[end]) < _ENOUGH_CHARS:
        if lines[end].startswith(("## Turn ", "### User", "### Assistant", "### Tool")):
            break
        text += f"\n{lines[end]}"
        end += 1
    return text.strip(), range(hit.line_no, end + 1)


def _format_broad_digest(chunks: list[ArchiveChunkRecord], compressed_summary: str = "") -> str:
    """Build a compact overview when the user asks to recap/summarize earlier archived turns."""
    lines = [_HEAD]
    if compressed_summary.strip():
        for ln in compressed_summary.strip().splitlines()[:16]:
            if ln.strip():
                lines.append(ln.strip())
        return "\n".join(lines)
    if not chunks:
        return ""
    for ch in chunks[-6:]:
        if ch.kind == "offload":
            continue
        meta = ch.metadata or {}
        parts = [f"Turns {ch.turn_start}-{ch.turn_end}: {ch.summary}"]
        for key, label in (("pins", "constraints"), ("decisions", "decisions"), ("outcomes", "outcomes"), ("files", "files")):
            vals = meta.get(key) or []
            if vals:
                parts.append(f"{label}: {'; '.join(str(v) for v in vals[:3])}")
        lines.append("- " + " | ".join(parts))
    return "\n".join(lines) if len(lines) > 1 else ""


def with_note(text: str, note: str) -> str:
    """Return a user's message as the model gets it, with what the app added.

    What was said earlier comes first. At the end, a small model would take an old request in it
    for the new one.
    """
    before, head, earlier = note.partition(_HEAD)
    skill, files_head, files = before.partition(FILES_HEAD)
    parts = (head + earlier, files_head + files, text, skill)
    return "\n\n".join(part.strip() for part in parts if part.strip())


async def find_earlier(
    store: SessionStore,
    session_id: str,
    message: str,
    *,
    shown: str = "",
    include_tool_results: bool = False,
    compressed_summary: str = "",
) -> str:
    """Return what was put away and fits a new message, in its order, or nothing.

    What `shown` contains is left out, because the model reads that text anyway.
    """
    words, high_sig, total_noncommon = _telling_words(message)
    is_long = total_noncommon > _LONG_MESSAGE_WORDS
    allowed_roles = _SPEAKERS_WITH_TOOLS if include_tool_results else _SPEAKERS

    # Check broad recap queries ("recap what we decided", "summarize our conversation so far")
    specific_non_recap = [w for w in words if w not in _RECAP_META_WORDS]
    if _BROAD_RECAP_RE.search(message) and not specific_non_recap:
        chunks = await store.list_archive_chunks(session_id)
        if chunks or compressed_summary.strip():
            return _format_broad_digest(chunks, compressed_summary=compressed_summary)

    if not words:
        return ""

    raw_hits = await store.search_archive_fts(session_id, " ".join(words[:10]), limit=60)
    hits: list[FtsHit] = []
    for hit in raw_hits:
        if hit.role not in allowed_roles:
            continue
        if hit.role == "tool" and hit.snippet.lstrip().startswith(("{", "[Tool calls:")):
            continue
        if shown and _bare(hit.snippet)[:30] in _bare(shown):
            continue
        hits.append(hit)

    if not hits:
        return ""

    hit_stems = [{_stem(tok) for tok in words_of(h.snippet)} for h in hits]

    def _has(hit_idx: int, word: str) -> bool:
        return _word_in_snippet(hits[hit_idx].snippet, hit_stems[hit_idx], word)

    # One word in common is only a sign if few other places have it
    rare = {w for w in words if sum(_has(i, w) for i in range(len(hits))) <= 4}
    fitting: list[tuple[float, FtsHit]] = []
    for i, hit in enumerate(hits):
        matched = [w for w in words if _has(i, w)]
        count = len(matched)
        has_rare = any(w in rare for w in matched)
        has_high_sig = any(w in high_sig and w in rare for w in matched)
        if is_long:
            # Long prompts need >=2 matching terms or a rare identifier/number so generic prose stays silent
            if count < 2 and not has_high_sig:
                continue
        else:
            if count < 2 and not has_rare:
                continue
        # Combine matched-word count with FTS5 BM25 score (more negative bm25 = better match)
        bm25_bonus = min(0.9, max(0.0, -hit.score * 0.05))
        fitting.append((count + bm25_bonus + (0.4 if has_high_sig else 0.0), hit))

    fitting.sort(key=lambda found: -found[0])

    files: dict[str, list[str]] = {}
    used: set[tuple[str, int]] = set()
    passages: list[tuple[int, int, str]] = []
    total_chars = 0
    for _, hit in fitting:
        if len(passages) >= _MAX_PASSAGES or total_chars >= _MAX_TOTAL_CHARS:
            break
        if (hit.file_path, hit.line_no) in used:
            continue
        if hit.file_path not in files:
            try:
                files[hit.file_path] = Path(hit.file_path).read_text(encoding="utf-8").splitlines()
            except OSError:
                files[hit.file_path] = []
        text, part = _passage(hit, files[hit.file_path])
        if total_chars + len(text) > _MAX_TOTAL_CHARS and passages:
            continue
        used |= {(hit.file_path, n) for n in part}
        speaker = allowed_roles[hit.role]
        rendered = (
            f'- {speaker}: "{text}"'
            if hit.role == "tool"
            else f'- {speaker} said: "{text}"'
        )
        passages.append((hit.turn_index, hit.line_no, rendered))
        total_chars += len(text)
    return "\n".join([_HEAD, *(p[2] for p in sorted(passages))]) if passages else ""
