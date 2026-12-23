"""Find what was said earlier in a session, in the messages that the app has put away.

Small models do not think of looking something up, or look in the wrong place. So the app does it
for every new message, with the words of that message, and adds what fits. This needs no extra
answer from the model.
"""

from __future__ import annotations

from pathlib import Path

from harnass.models import FtsHit
from harnass.storage import SessionStore
from harnass.storage.transcript import words_of


_MAX_PASSAGES = 3
# A line such as "My address is:" says little without the lines after it
_ENOUGH_CHARS = 300
# More words than this is a text to work on, not a question about something said before
_MAX_WORDS = 40
_SPEAKERS = {"user": "The user", "assistant": "You"}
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


def _telling_words(text: str) -> list[str]:
    """Return the words of a message that say what it is about, the longest and so rarest first."""
    words = {w.lower() for w in words_of(text)} - _COMMON
    return sorted((w for w in words if len(w) > 2 or w.isdigit()), key=lambda w: (-len(w), w))


def _bare(text: str) -> str:
    """Return a text without Markdown, to compare it."""
    return text.translate(str.maketrans("", "", "`*_")).strip("- …")


def _passage(hit: FtsHit, lines: list[str]) -> tuple[str, range]:
    """Return the found text with the rest of its paragraph, and which lines of the file that is."""
    text, end = hit.snippet, hit.line_no
    while end < len(lines) and lines[end].strip() and len(text) + len(lines[end]) < _ENOUGH_CHARS:
        text += f"\n{lines[end]}"
        end += 1
    return text.strip(), range(hit.line_no, end + 1)


def with_note(text: str, note: str) -> str:
    """Return a user's message as the model gets it, with what the app added.

    What was said earlier comes first. At the end, a small model would take an old request in it
    for the new one.
    """
    before, head, earlier = note.partition(_HEAD)
    skill, files_head, files = before.partition(FILES_HEAD)
    parts = (head + earlier, files_head + files, text, skill)
    return "\n\n".join(part.strip() for part in parts if part.strip())


async def find_earlier(store: SessionStore, session_id: str, message: str, *, shown: str = "") -> str:
    """Return what was put away and fits a new message, in its order, or nothing.

    What `shown` contains is left out, because the model reads that text anyway.
    """
    words = _telling_words(message)
    if not words or len(words) > _MAX_WORDS:
        return ""
    # What tools returned is left out: a file may have changed since then
    hits = [
        hit
        for hit in await store.search_archive_fts(session_id, " ".join(words), limit=60)
        if hit.role in _SPEAKERS and not (shown and _bare(hit.snippet)[:30] in _bare(shown))
    ]

    def _has(hit: FtsHit, word: str) -> bool:
        return word.rstrip("s") in hit.snippet.lower()

    # One word in common is only a sign if few other places have it
    rare = {w for w in words if sum(_has(hit, w) for hit in hits) <= 4}
    scores = [(sum(_has(hit, w) for w in words), any(_has(hit, w) for w in rare), hit) for hit in hits]
    fitting = [(count, hit) for count, has_rare, hit in scores if count >= 2 or has_rare]
    fitting.sort(key=lambda found: -found[0])  # hits with the same count stay in the order of the search

    files: dict[str, list[str]] = {}
    used: set[tuple[str, int]] = set()
    passages: list[tuple[int, int, str]] = []
    for _, hit in fitting:
        if len(passages) == _MAX_PASSAGES:
            break
        if (hit.file_path, hit.line_no) in used:
            continue
        if hit.file_path not in files:
            try:
                files[hit.file_path] = Path(hit.file_path).read_text(encoding="utf-8").splitlines()
            except OSError:
                files[hit.file_path] = []
        text, part = _passage(hit, files[hit.file_path])
        used |= {(hit.file_path, n) for n in part}
        passages.append((hit.turn_index, hit.line_no, f'- {_SPEAKERS[hit.role]} said: "{text}"'))
    return "\n".join([_HEAD, *(p[2] for p in sorted(passages))]) if passages else ""
