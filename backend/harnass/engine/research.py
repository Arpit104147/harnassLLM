"""A research: the question, its parts, the facts found and where they are from.

It is written to `research.json` after every change, so that it goes on after the app was closed.
"""

from __future__ import annotations

import re
import uuid
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from harnass.in_place import put_in_place
from harnass.models import Attachment, utc_now_iso
from harnass.storage import WorkspaceLayout
from harnass.tools.papers import Paper

MAX_PARTS = 6
MAX_SHORT_PARTS = 3
MAX_PAGES = 24
MAX_SECONDS = 20 * 60
MAX_SLOW_SECONDS = 2 * 60 * 60  # with a model that needs more time for the same work

WebChoice = Literal["auto", "always", "never"]
Depth = Literal["short", "thorough"]
PartStatus = Literal["open", "deciding", "searching", "reading", "writing", "done", "not_found"]

Aim = Literal["find", "solve", "discover", "compare"]
PartKind = Literal["look_up", "way", "known", "idea", "paper"]
SourceKind = Literal["web", "paper", "file"]

CITE_RE = re.compile(r"\[(\d{1,3})\]")


class Fact(BaseModel):
    """One statement that a page makes, with the words of the page."""

    text: str
    source: int
    quote: str
    confirmed_by: list[int] = Field(default_factory=list)
    column: str = ""  # of a paper that is compared: the field of the form


class Source(BaseModel):
    """A page that facts are from."""

    n: int
    url: str
    title: str
    site: str
    passages: list[str] = Field(default_factory=list)
    kind: SourceKind = "web"
    date: str = ""  # the day a web page was last changed, such as 2026-07-15, if it says so
    # Of a paper, for its citation
    authors: list[str] = Field(default_factory=list)
    year: str = ""
    venue: str = ""
    doi: str = ""


class Part(BaseModel):
    """One part of the question, which is looked into on its own."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    question: str
    status: PartStatus = "open"
    way: Literal["", "knows", "web", "files"] = ""
    why: str = ""
    pages: int = 0
    facts: list[Fact] = Field(default_factory=list)
    dropped: int = 0  # facts that failed the checks
    text: str = ""
    kind: PartKind = "look_up"
    result: str = ""  # of a way: what the app worked out
    assumed: list[str] = Field(default_factory=list)  # numbers of a way that nothing gives

    @property
    def finished(self) -> bool:
        return self.status in ("done", "not_found")


class Given(BaseModel):
    name: str
    value: str
    unit: str = ""


class Problem(BaseModel):
    """What a problem to be solved gives and asks for."""

    given: list[Given] = Field(default_factory=list)
    wanted: str = ""
    unit: str = ""


class Research(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    session_id: str
    question: str
    web: WebChoice = "auto"
    depth: Depth = "thorough"
    aim: Aim = "find"
    problem: Problem | None = None
    status: Literal["planning", "running", "paused", "done", "failed"] = "planning"
    parts: list[Part] = Field(default_factory=list)
    sources: list[Source] = Field(default_factory=list)
    answer: str = ""
    note: str = ""
    files: list[Attachment] = Field(default_factory=list)  # the user's own, looked into before the web
    next: list[str] = Field(default_factory=list)  # questions to go on with
    summary: str = ""  # of a comparison: what the papers agree on
    gaps: list[Fact] = Field(default_factory=list)  # what the sources say is still missing
    worked_seconds: int = 0
    more_seconds: int = 0  # on top of the usual limit, for a slow model
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

    def source_for(self, url: str, title: str, site: str) -> Source:
        """Return the source with this address, and add it if it is new."""
        for source in self.sources:
            if source.url == url:
                return source
        source = Source(n=max((s.n for s in self.sources), default=0) + 1, url=url, title=title, site=site)
        self.sources.append(source)
        return source

    def reset_unfinished(self) -> None:
        """Open every part that was stopped half way, so that it is done again from its start."""
        for number, part in enumerate(self.parts):
            if not part.finished:
                self.parts[number] = Part(id=part.id, question=part.question, kind=part.kind, why=part.why if part.kind == "idea" else "")
        self._drop_unused_sources()

    def settle(self) -> None:
        """Say that nobody works on it any more."""
        self.reset_unfinished()
        if self.status in ("planning", "running"):
            self.status = "paused"

    def _drop_unused_sources(self) -> None:
        facts = [*self.gaps, *(fact for part in self.parts for fact in part.facts)]
        used = {n for fact in facts for n in (fact.source, *fact.confirmed_by)}
        self.sources = [s for s in self.sources if s.n in used]

    def renumber(self) -> None:
        """Number the sources 1, 2, 3 in the order in which the report first uses them."""
        self._drop_unused_sources()
        order: list[int] = [int(n) for n in CITE_RE.findall(self.answer)]
        for part in self.parts:
            order += [int(n) for n in CITE_RE.findall(part.text)]
            order += [n for fact in part.facts for n in (fact.source, *fact.confirmed_by)]
        order += [g.source for g in self.gaps]
        known = {s.n for s in self.sources}
        new = {old: at for at, old in enumerate((n for n in dict.fromkeys(order) if n in known), 1)}

        def cite(text: str) -> str:
            return CITE_RE.sub(lambda m: f"[{new[int(m[1])]}]" if int(m[1]) in new else m[0], text)

        self.answer = cite(self.answer)
        for part in self.parts:
            part.text = cite(part.text)
            for fact in part.facts:
                fact.source = new[fact.source]
                fact.confirmed_by = [new[n] for n in fact.confirmed_by]
        for gap in self.gaps:
            gap.source = new[gap.source]
        for source in self.sources:
            source.n = new[source.n]
        self.sources.sort(key=lambda s: s.n)


class Page(BaseModel):
    """A web page that was read. Its text is kept like an attached file, for follow-up questions."""

    url: str
    title: str
    site: str
    file: Attachment
    date: str = ""


class SavedResearch(BaseModel):
    """What `research.json` holds: the research, and the pages that were read for it."""

    research: Research
    pages: list[Page] = Field(default_factory=list)
    papers: list[Paper] = Field(default_factory=list)  # for their citations, and to go on after Stop

    @staticmethod
    def path(layout: WorkspaceLayout, session_id: str) -> Path:
        return layout.sessions_dir / session_id / "research.json"

    @classmethod
    def load(cls, layout: WorkspaceLayout, session_id: str, *, running: bool = False) -> SavedResearch | None:
        """Return the research of a session. A broken file counts as none.

        If it is not `running` but was saved like that, the app was closed in the middle.
        """
        try:
            saved = cls.model_validate_json(cls.path(layout, session_id).read_bytes())
        except (OSError, ValueError):
            return None
        if not running and saved.research.status in ("planning", "running"):
            saved.research.settle()
        return saved

    def save(self, layout: WorkspaceLayout) -> None:
        """Write it down. The app may be closed at any moment, so a half file never counts."""
        self.research.updated_at = utc_now_iso()
        target = self.path(layout, self.research.session_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(".part")
        partial.write_text(self.model_dump_json(indent=1), encoding="utf-8")
        put_in_place(partial, target)


_NOT_CHECKED = "*From the model's own knowledge, not checked by the app.*"
OWN_KNOWLEDGE = "This comes from the model's own knowledge. The app did not check it."


def report_text(research: Research) -> str:
    """Return the whole report as Markdown, as it is put into the conversation."""
    from harnass.engine.research_ending import still_open

    blocks = [research.answer] if research.answer else []
    only_known = all(p.way == "knows" for p in research.parts if p.status == "done")
    if blocks and only_known:
        blocks.append(_NOT_CHECKED)
    ways = [p.id for p in research.parts if p.kind == "way"]
    single = len(research.parts) == 1 and not ways  # its text is the answer already
    for part in research.parts:
        if part.status == "done" and part.kind != "paper" and not (blocks and single):  # papers are in the table
            mark = f"\n\n{_NOT_CHECKED}" if part.way == "knows" and not only_known else ""
            number = f"Way {ways.index(part.id) + 1}: " if part.kind == "way" else ""
            number = "Idea: " if part.kind == "idea" else number
            blocks.append(f"## {number}{part.question}\n\n{part.text}{mark}")
    for heading, status in (("Not found", "not_found"), ("Not looked into", "open")):
        missing = [f"- {p.question}" for p in research.parts if p.status == status]
        if missing:
            blocks.append(f"## {heading}\n\n" + "\n".join(missing))
    if opened := still_open(research):
        blocks.append("## Still open\n\n" + "\n".join(f"- {line}" for line in opened))
    if research.sources:
        listed = (_listed(s) for s in research.sources)
        blocks.append("## Sources\n\n" + "\n".join(listed))
    if research.files:
        said = {True: "used", False: "nothing found"}
        used = {s.url.partition("#")[0] for s in research.sources if s.kind == "file"}
        files = (f"- {f.name}: {said[f'file:{f.id}' in used]}" for f in research.files)
        blocks.append("## Your files\n\n" + "\n".join(files))
    if research.note and research.note != OWN_KNOWLEDGE:  # that is said above
        blocks.append(f"*{research.note}*")
    return "\n\n".join(blocks) or "Nothing reliable was found for this question."


_NO_BRACKETS = str.maketrans("[]", "()")


def _listed(source: Source) -> str:
    title = source.title.translate(_NO_BRACKETS)
    if source.kind == "file":  # there is no page to link to
        return f"{source.n}. {title}" + (f", {source.site}" if source.site else "")
    return f"{source.n}. [{title}]({source.url}) - {source.site}" + (f", {spoken(source.date)}" if source.date else "")


def spoken(day: str) -> str:
    """Return a day such as 2026-07-15 as 15 Jul 2026."""
    try:
        read = date.fromisoformat(day)
    except ValueError:
        return day
    return f"{read.day} {read:%b %Y}"
