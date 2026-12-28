"""The sources of a research as BibTeX and as a list of references."""

from __future__ import annotations

import re
import unicodedata

from harnass.engine.research import Research, Source

_SPECIAL = {
    "\\": r"\textbackslash{}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    **{c: f"\\{c}" for c in "{}&%$#_"},
}
_SKIPPED = {"a", "an", "the", "on", "of", "in"}


def _tex(text: str) -> str:
    return "".join(_SPECIAL.get(c, c) for c in " ".join(text.split()))


def _address(text: str) -> str:
    """An address is not typeset, so only what would end the field is coded."""
    return text.replace("{", "%7B").replace("}", "%7D").replace(" ", "%20")


def _plain(word: str) -> str:
    folded = unicodedata.normalize("NFKD", word).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", folded.lower())


def _key(source: Source, read_on: str) -> str:
    name = source.authors[0].split()[-1] if source.authors else source.site.split(".")[0]
    word = next((w for w in map(_plain, source.title.split()) if w and w not in _SKIPPED), "")
    year = source.year if source.kind == "paper" else read_on[:4]
    return f"{_plain(name)}{year}{word}" or f"source{source.n}"


def bibtex(research: Research) -> str:
    read_on = research.updated_at[:10]
    used: dict[str, int] = {}
    entries = []
    for source in research.sources:
        key = _key(source, read_on)
        used[key] = used.get(key, 0) + 1
        if used[key] > 1:
            key += chr(ord("a") + used[key] - 1)
        fields = [("title", f"{{{_tex(source.title)}}}")]
        if source.kind == "paper":
            fields += [
                ("author", " and ".join(map(_tex, source.authors))),
                ("journal", _tex(source.venue)),
                ("year", _tex(source.year)),
                ("doi", _address(source.doi)),
                ("url", _address(source.url)),
            ]
        else:
            changed = [("date", source.date)] if source.date else []
            fields += [*changed, ("url", _address(source.url)), ("note", f"Read on {read_on}")]
        listed = "".join(f"  {name} = {{{value}}},\n" for name, value in fields if value)
        entries.append(f"@{'article' if source.kind == 'paper' else 'misc'}{{{key},\n{listed}}}\n")
    return "\n".join(entries)


def references(research: Research) -> str:
    read_on = research.updated_at[:10]
    lines = []
    for s in research.sources:
        title = s.title.rstrip(".")
        if s.kind == "paper":
            who = ", ".join(s.authors[:6]) + (" et al." if len(s.authors) > 6 else "")
            head = f"{who} ({s.year}). " if who and s.year else f"{who}. " if who else ""
            venue = f" {s.venue}." if s.venue else ""
            date = f" ({s.year})" if s.year and not who else ""
            link = f"https://doi.org/{s.doi}" if s.doi else s.url
            lines.append(f"[{s.n}] {head}{title}{date}.{venue} {link}")
        else:
            changed = f", {s.date}" if s.date else ""
            lines.append(f"[{s.n}] {title}. {s.site}{changed}. {s.url} (read on {read_on})")
    return "\n".join(lines) + "\n" if lines else ""
