"""Gives the model what it needs from attached files.

A short file goes into the message whole. A long one would fill the context of a small model, and
reading it takes such a model long. So the app cuts it into passages and looks up, for every
question, the ones that fit. The model does not have to think of looking.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from harnass.engine import recall
from harnass.engine.doc_text import (
    HEADING_CHARS,
    PASSAGE_TOKENS,
    content,
    passages,
    rough_tokens,
    title,
    whole_text,
)
from harnass.engine.skill_router import nearest_word, stem
from harnass.models import Attachment, DocumentSource, Passage, StoredMessage
from harnass.storage import SessionStore
from harnass.storage.transcript import words_of


DOC_MISS_NOTE = (
    "[Note: No passage in the attached file(s) matched the exact terms of this question. "
    "Only the beginning of the file is shown below — if the answer is not there, say it was not found in the file.]"
)
_USUAL_CONTEXT = 8_192
_LOOKUP_TOKENS = 1_500
# Said alone, these ask nothing of a file
_CHATTER = re.compile(r"\W*(ok(ay)?|thanks?( you)?|thank u|great|good|nice|cool|hi|hello|bye)\W*", re.IGNORECASE)
_SUMMARY_WORDS = ("summary", "summarise", "summarize", "summarisation", "overview")
_SUMMARY_PHRASES = re.compile(
    r"tl;?dr|main points|key points|what(?:'s| is) (?:this|it) (?:all )?about|zusammenfass|fass\w* .{0,20}zusammen|सारांश",
    re.IGNORECASE,
)
# Words that ask about the file as such, or say nothing in German and Hindi
_EMPTY = frozenset(
    """
    document doc file pdf page pages text attached attachment whole explain list mention mentioned
    der die das den dem ein eine einen und oder ist sind was wie wer wo wann mit von zu im auf für
    über nicht bitte mir mich es er sie ich du datei dokument seite
    क्या है हैं का की के को में से पर और या यह वह इस उस कि तो भी नहीं बताओ बताइए मुझे कौन कब कहाँ कैसे
    """.split()
)
_MARKS = "…“”„‘’«»।–—•·"


def _context(context: int | None) -> int:
    return context if context and context > 512 else _USUAL_CONTEXT


def whole_fits_up_to(context: int | None) -> int:
    """Return how large a file may be to go into the message whole and leave room for the answer."""
    return _context(context) * 3 // 5


def _whole_by_itself(context: int | None) -> int:
    return _context(context) // 4


# ---------------------------------------------------------------- the question


def _plain_words(text: str) -> list[str]:
    return [w for w in (w.strip(_MARKS).lower() for w in words_of(text)) if w]


def _asks_for_summary(question: str) -> bool:
    if _SUMMARY_PHRASES.search(question):
        return True
    return any(w in _SUMMARY_WORDS or nearest_word(w, _SUMMARY_WORDS) for w in _plain_words(question))


def _telling(question: str) -> list[str]:
    """Return the words of a question that say what it is about."""
    return [
        w
        for w in dict.fromkeys(_plain_words(question))
        if (len(w) > 2 or w.isdigit() or (len(w) > 1 and not w.isascii()))
        and w not in recall._COMMON
        and w not in _EMPTY
        and w not in _SUMMARY_WORDS
        and not (w.isascii() and nearest_word(w, _SUMMARY_WORDS))
    ]


def _query(words: list[str], texts: list[str]) -> str:
    """Turn the words of a question into a search, with typos put right by the words of the files."""
    vocabulary = Counter(w for text in texts for w in _plain_words(text))
    known = [w for w, _ in vocabulary.most_common()]
    stems = {stem(w) for w in known}
    terms = []
    for word in words:
        if stem(word) not in stems:
            word = nearest_word(word, known) or word
        # Endings of other languages than English are found by the start of the word
        terms.append(f'"{word}"*' if len(word) > 3 or not word.isascii() else f'"{word}"')
    return " OR ".join(terms)


def decide(attachments: list[Attachment], question: str, context: int | None) -> list[Attachment]:
    """Settle for new files whether they go into the message whole or in parts."""
    summary = _asks_for_summary(question)
    by_itself, at_most = _whole_by_itself(context), whole_fits_up_to(context)
    taken = 0
    decided = []
    for item in attachments:
        if item.kind != "image":
            fits = taken + item.tokens <= at_most
            if item.use:  # the user's choice, as long as it fits
                use = item.use if fits or item.use == "parts" else "parts"
            else:
                use = "whole" if taken + item.tokens <= by_itself or (summary and fits) else "parts"
            taken += item.tokens if use == "whole" else 0
            item = item.model_copy(update={"use": use})
        decided.append(item)
    return decided


async def index(store: SessionStore, session_id: str, attachments: list[Attachment], turn_index: int) -> None:
    """Keep the passages of new files, also of whole ones: their message may be put away later."""
    for item in attachments:
        if item.kind == "image":
            continue
        try:
            doc = content(item)
        except (OSError, ValueError):
            continue
        await store.index_document(session_id, item.id, turn_index, passages(doc))


def _spread(count: int, wanted: int) -> list[int]:
    """Return `wanted` numbers from all over a file with `count` passages."""
    if wanted >= count:
        return list(range(count))
    return sorted({round(i * (count - 1) / max(1, wanted - 1)) for i in range(wanted)})


def _mark(item: Attachment, unit: str, place: str) -> str:
    named = {
        "page": f", page {place}",
        "section": f", section “{place}”",
        "lines": f", lines {place}",
        "sheet": f", sheet {place}",
    }
    return f"{item.name}{named[unit] if place else ''}:"


def _unit_for(item: Attachment) -> str:
    if item.pages:
        return "page"
    if item.name.lower().endswith(".xlsx"):
        return "sheet"
    return "lines" if item.kind == "text" else "section"


def _headings_of(item: Attachment) -> list[str]:
    try:
        if not Path(item.path).is_file() and not Path(f"{item.path}.doc.json").is_file():
            return []
        return list(content(item).get("headings") or [])
    except (OSError, ValueError, KeyError):
        return []


async def look_up(
    store: SessionStore,
    session_id: str,
    question: str,
    context: int | None,
    rows: list[StoredMessage],
    attached_now: list[Attachment],
    *,
    extra_docs: list[tuple[str, Attachment]] | None = None,
) -> tuple[str, list[DocumentSource]]:
    """Return what of the attached (and shared Space) files goes with a question.

    `rows` are all messages of the chat before this one. Files that the model can still read
    whole are left out. `extra_docs` holds `(fts_session_id, Attachment)` pairs from a Space.
    """
    in_view = {a.id for row in rows if not row.is_archived for a in row.message.attachments if a.use == "whole"}
    in_view |= {a.id for a in attached_now if a.use == "whole"}
    every = [*(a for row in rows for a in row.message.attachments), *attached_now]
    files: dict[str, Attachment] = {a.id: a for a in every if a.kind != "image" and a.use and a.id not in in_view}
    doc_scope: dict[str, str] = {doc_id: session_id for doc_id in files}
    for scope_sid, item in extra_docs or ():
        if item.kind != "image" and item.id not in files:
            files[item.id] = item
            doc_scope[item.id] = scope_sid
    if not files or _CHATTER.fullmatch(question.strip() or "about"):
        return "", []

    held: dict[str, list[tuple[str, str]]] = {}
    units: dict[str, str] = {}
    for doc_id, item in list(files.items()):
        held[doc_id] = await store.document_passages(doc_scope[doc_id], doc_id)
        if not held[doc_id]:
            del files[doc_id]
            doc_scope.pop(doc_id, None)
            continue
        units[doc_id] = _unit_for(item)
    if not files:
        return "", []

    context = _context(context)
    budget = min(_LOOKUP_TOKENS, context * 15 // 100)
    summary = _asks_for_summary(question)
    words = _telling(question)
    if summary:  # "summarize the handbook" names the file, not a subject in it
        names = " ".join(item.name.lower() for item in files.values())
        words = [w for w in words if w not in names]
    texts = [text for doc_id in files for _, text in held[doc_id]]
    query_str = _query(words, texts) if words else ""
    ranked: list[tuple[str, int]] = []
    if query_str:
        by_scope: dict[str, list[str]] = {}
        for doc_id in files:
            by_scope.setdefault(doc_scope[doc_id], []).append(doc_id)
        for scope_sid, doc_ids in by_scope.items():
            ranked.extend(await store.search_documents(scope_sid, doc_ids, query_str))

    if summary and not ranked:
        latest = list(files.values())[-1]
        if latest.tokens <= whole_fits_up_to(context):
            try:
                return f"{recall.FILES_HEAD}\n[All of {title(latest)}]\n{whole_text(content(latest))}", []
            except (OSError, ValueError):
                return "", []

    if ranked:
        how, order = "found", ranked
    elif summary:
        how = "spread"
        each = budget // len(files)
        order = [(d, n) for d in files for n in _spread(len(held[d]), max(1, each // (PASSAGE_TOKENS + 10)))]
    else:
        how = "beginning"
        newest = list(files)[::-1]
        order = [(d, n) for d in newest for n in range(min(len(held[d]), 8))]

    chosen: list[tuple[str, int]] = []
    used = 0
    for doc_id, n in order:
        place, text = held[doc_id][n]
        cost = rough_tokens(text) + rough_tokens(_mark(files[doc_id], units[doc_id], place))
        if used + cost > budget:
            continue
        used += cost
        chosen.append((doc_id, n))
    if not chosen:
        return "", []

    blocks: list[str] = []
    sources: list[DocumentSource] = []
    for doc_id, item in files.items():
        numbers = sorted(n for d, n in chosen if d == doc_id)
        if not numbers:
            continue
        if how == "beginning" and (headings := _headings_of(item)):
            blocks.append(f"Headings of {item.name}: {'; '.join(headings)[:HEADING_CHARS]}")
        taken = [held[doc_id][n] for n in numbers]
        blocks += [f"{_mark(item, units[doc_id], place)}\n{text}" for place, text in taken]
        sources.append(
            DocumentSource(
                file=item.name,
                unit=units[doc_id],  # type: ignore[arg-type]
                how=how,  # type: ignore[arg-type]
                passages=[Passage(place=place, text=text) for place, text in taken],
            )
        )
    missed = bool(words and not summary and not ranked)
    head = [recall.FILES_HEAD, DOC_MISS_NOTE] if missed else [recall.FILES_HEAD]
    return "\n\n".join([*head, *blocks]), sources
