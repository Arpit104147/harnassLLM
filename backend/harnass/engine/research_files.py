"""The user's own files as sources. They are looked into before the web, with the same checks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from harnass.engine import doc_lookup, doc_text
from harnass.engine import research_checks as checks
from harnass.models import Attachment

if TYPE_CHECKING:
    from harnass.engine.research_runner import ResearchRunner, _Passage

# Below this share of the words of a question, a file does not speak about it
_SPOKEN_OF = 0.5


def _place(unit: str, place: str) -> str:
    named = {"page": f"page {place}", "section": f"section “{place}”", "lines": f"lines {place}"}
    return named[unit] if place else ""


def best(files: list[Attachment], question: str) -> list[tuple[Attachment, str, str]]:
    """Return `(file, place, passage)` of the passages that fit the question best."""
    every: list[tuple[Attachment, str, str]] = []
    for item in files:
        try:
            doc = doc_text.content(item)
        except (OSError, ValueError):
            continue
        every += [(item, _place(doc["unit"], p), text) for p, text in doc_text.passages(doc)]
    chosen = [every[at] for at, _, _ in checks.best_passages([[(p, t)] for _, p, t in every], question)]
    said = "\n".join(f"{item.name} {place} {text}" for item, place, text in chosen)
    if chosen and checks.support(question, said) >= _SPOKEN_OF:
        return chosen
    # "Summarise my notes" names no subject, so the beginning of the files is read
    return every[:4] if doc_lookup._asks_for_summary(question) else []


async def look(run: ResearchRunner, part) -> bool:
    """Write the part from the user's files, and say whether they held something about it."""
    from harnass.engine.research_runner import _Passage, _Result

    part.way = "files"
    run._step(part, "reading", "reading your files")
    found = best(run.research.files, part.question)
    passages: list[_Passage] = [
        _Passage(
            _Result(f"file:{item.id}#{place}", item.name, place),
            ", ".join(filter(None, [item.name, place])),
            text,
        )
        for item, place, text in found
    ]
    if passages:
        await run._take_facts(part, passages)
    if not part.facts:
        part.way = ""
        return False
    run._step(part, "writing", "writing the section")
    await run._write(part)
    part.why, part.status = "From your files", "done"
    return True
