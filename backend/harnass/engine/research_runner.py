"""Works through a research: splits the question, looks each part up, and writes the report.

The model gets one small job at a time, each in a fresh context. The app decides what is looked up,
checks every fact against the page it is from, and leaves out what does not hold.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol, TypeVar

from harnass.engine import doc_text, research_compare, research_discover, research_files, research_solve
from harnass.engine import research_checks as checks
from harnass.engine import research_texts as texts
from harnass.engine.titles import derive_session_title
from harnass.engine.research import (
    CITE_RE,
    MAX_PAGES,
    MAX_PARTS,
    MAX_SECONDS,
    MAX_SHORT_PARTS,
    MAX_SLOW_SECONDS,
    OWN_KNOWLEDGE,
    Fact,
    Page,
    Part,
    SavedResearch,
    Source,
    report_text,
    spoken,
)
from harnass.engine.research_ending import next_questions
from harnass.engine.small_jobs import SmallJobs, Stopped
from harnass.models import Attachment, ChatMessage, SessionInfo, StreamEvent
from harnass.providers.base import BaseProviderAdapter, ProviderError
from harnass.runtime.awake import keep_awake
from harnass.scrubber import SecretScrubber
from harnass.storage import SessionStore, TranscriptLogger, WorkspaceLayout
from harnass.tools.papers import NoPapers, Paper, PaperSearch
from harnass.tools.web import extract_clean_markdown, page_date

REPORT = "research_report"  # the name of the message that holds the whole report
# The screen is told at most this often
_EVENT_GAP_S = 0.2
# After an error of the model server, before the next try
_ERROR_WAITS_S = (5, 30)
_FETCH_TIMEOUT_S = 12
_SEARCH_RESULTS = 8
_DESCRIPTIONS = 5  # of search results, to check what the model believes to know
# Tokens a second, reading included, with which the usual time is enough. A 4B model on a laptop has 5 to 6
_USUAL_SPEED = 5.0
_NEWER_DAYS = 30  # with less between them, two pages count as equally new
_NOT_CHECKED = "(not checked)"
_NO_INTERNET = "There is no internet connection, so nothing could be looked up."

_T = TypeVar("_T")


class Web(Protocol):
    """How a research reaches the web."""

    def search(self, query: str, max_results: int) -> list[dict[str, Any]]: ...

    async def fetch(self, url: str) -> tuple[str, str]:
        """Return the body of a page and its content type."""
        ...


@dataclass
class _Result:
    """A search result whose page was not read."""

    url: str
    title: str
    site: str


@dataclass
class _Passage:
    page: Page | _Result
    heading: str
    text: str


class _Enough(Exception):
    """The limit of time or pages is reached. The message is written for the user."""


class ResearchRunner:
    """Works on the research of one session until it is done, fails, or `cancel` is set."""

    def __init__(
        self,
        saved: SavedResearch,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        store: SessionStore,
        adapter: BaseProviderAdapter,
        web: Web,
        cancel: asyncio.Event,
        papers: PaperSearch | None = None,
    ) -> None:
        self.saved = saved
        self.research = saved.research
        self.session = session
        self.layout = layout
        self.store = store
        self.adapter = adapter
        self.web = web
        self.papers: PaperSearch = papers or NoPapers()
        self.cancel = cancel
        self._events: asyncio.Queue[StreamEvent | None] = asyncio.Queue()
        self.jobs = SmallJobs(
            adapter, session, cancel, lambda: self._doing("The model server did not answer, trying again"), _ERROR_WAITS_S
        )
        self._offline = False
        self._searched = False  # a search has worked, so the internet is there
        self._worked_before = self.research.worked_seconds
        self._start = time.monotonic()

    # ------------------------------------------------------------------------- from outside

    def run(self) -> AsyncIterator[StreamEvent]:
        """Do what is left: split the question, look into the open parts, write the report."""
        return self._report_on(self._work)

    def finish(self) -> AsyncIterator[StreamEvent]:
        """Write the short answer from the parts that are done."""
        return self._report_on(self._conclude)

    async def _report_on(self, work: Callable[[], Coroutine[Any, Any, None]]) -> AsyncIterator[StreamEvent]:
        """Run `work` and pass on what it says, the research itself at most five times a second."""
        research = self.research
        research.status, research.note = "running" if research.parts else "planning", ""
        self._changed()
        task = asyncio.create_task(self._safely(work))
        sent = 0.0
        changed = False
        try:
            while True:
                wait = max(0.0, sent + _EVENT_GAP_S - time.monotonic()) if changed else None
                try:
                    event = await asyncio.wait_for(self._events.get(), wait)
                except TimeoutError:
                    event = StreamEvent(type="research")
                if event is None:
                    break
                if event.type == "research":
                    if time.monotonic() - sent < _EVENT_GAP_S:
                        changed = True
                        continue
                    changed, sent = False, time.monotonic()
                    event = StreamEvent(type="research", data=research.model_dump())
                yield event
            await task  # an error of the app comes out here
        finally:
            if not task.done():  # ended by force
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            if research.status in ("planning", "running"):
                research.settle()
                with suppress(OSError):
                    self._save()
        yield StreamEvent(type="research", data=research.model_dump())
        yield StreamEvent(type="done", data={"content": "", "message": research.note})

    async def _safely(self, work: Callable[[], Coroutine[Any, Any, None]]) -> None:
        research = self.research
        try:
            async with keep_awake():
                await work()
        except Stopped:
            research.settle()
        except ProviderError as exc:
            research.settle()
            research.status = "failed"
            research.note = f"The model did not answer: {_short(str(exc))}"
        except Exception as exc:
            research.settle()
            research.status = "failed"
            research.note = f"The research stopped because of an error in the app: {_short(str(exc))}"
            self._events.put_nowait(StreamEvent(type="research"))
            raise
        finally:
            with suppress(OSError):
                self._save()
            self._events.put_nowait(None)

    def _save(self) -> None:
        self.research.worked_seconds = self._seconds()
        self.saved.save(self.layout)

    def _seconds(self) -> int:
        return self._worked_before + int(time.monotonic() - self._start)

    def _changed(self) -> None:
        self._save()
        self._events.put_nowait(StreamEvent(type="research"))

    def _doing(self, label: str) -> None:
        self._events.put_nowait(StreamEvent(type="status", data={"stage": "research", "label": label}))

    def _step(self, part: Part, status: str, label: str) -> None:
        self._check()
        part.status = status  # type: ignore[assignment]
        number = self.research.parts.index(part) + 1
        self._doing(f"Part {number} of {len(self.research.parts)}: {label}")
        self._changed()

    def _check(self) -> None:
        if self.cancel.is_set():
            raise Stopped
        research = self.research
        research.more_seconds = max(research.more_seconds, _more_time(self.jobs.speed))
        if self._seconds() >= (limit := MAX_SECONDS + research.more_seconds):
            raise _Enough(f"The research stopped after {limit // 60} minutes.")

    async def _unless_stopped(self, work: Coroutine[Any, Any, _T]) -> _T:
        """Wait for `work`, but not after the user pressed Stop."""
        task = asyncio.create_task(work)
        stop = asyncio.create_task(self.cancel.wait())
        try:
            await asyncio.wait({task, stop}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stop.cancel()
            if not task.done():
                task.cancel()
        if self.cancel.is_set():
            raise Stopped
        return task.result()

    # ------------------------------------------------------------------------- the model

    async def _ask(
        self,
        prompt: str,
        shape: dict[str, Any],
        max_tokens: int,
        *,
        temperature: float = 0.1,
        seed: int | None = None,
    ) -> str:
        """One small job for the model, in a fresh context and without thinking."""
        return await self.jobs.ask(prompt, shape, max_tokens, temperature=temperature, seed=seed)

    def _check_stop(self) -> None:
        if self.cancel.is_set():
            raise Stopped

    # ------------------------------------------------------------------------- the whole

    async def _work(self) -> None:
        stopped_early = ""
        try:
            match self.research.aim:
                case "solve":
                    await research_solve.solve(self)
                case "discover":
                    await research_discover.discover(self)
                case "compare":
                    await research_compare.compare(self)
                case _:
                    await self._find()
        except _Enough as limit:
            self.research.reset_unfinished()
            stopped_early = f"{limit} Some parts were not looked into." if self.research.parts else str(limit)
        await self._conclude(stopped_early)

    async def _find(self) -> None:
        research = self.research
        if not research.parts:
            await self._ask_question()
            self._doing("Splitting the question into parts")
            research.parts = await self._split()
        research.status = "running"
        self._changed()
        for part in research.parts:
            if not part.finished:
                self._check()
                await self._look_into(part)
                self._changed()

    async def _ask_question(self) -> None:
        """Put the question into the conversation, and name the session after it."""
        session_id = self.research.session_id
        rows = await self.store.get_all_messages(session_id)
        if any(r.message.role == "user" and r.message.content == self.research.question for r in rows):
            return  # planning was stopped, and goes on now
        if self.session.title.strip() in ("", "New Session", "Untitled"):
            title = derive_session_title(self.research.question)
            if title:
                await self.store.update_session_settings(session_id, title=title)
        await self._say(ChatMessage(role="user", content=self.research.question, attachments=self.research.files))

    async def _say(self, message: ChatMessage, turn: int | None = None) -> int:
        session_id = self.research.session_id
        message.model_id = self.session.active_model_id
        turn = turn or await self.store.next_turn_index(session_id)
        await self.store.append_message(session_id, message, turn)
        TranscriptLogger.append_message(self.layout.session_paths(session_id).transcript_path, turn, message)
        return turn

    async def _split(self) -> list[Part]:
        question = self.research.question
        short, how_to = self.research.depth == "short", checks.asks_how_to(question)
        if checks.web_rule(question) == "never" or checks.asks_for_one(question) or (short and how_to):
            return [Part(question=question)]
        most = MAX_SHORT_PARTS if short else MAX_PARTS
        asked = checks.clauses(question)
        if len(asked) > 1:
            return await self._one_for_each([*asked[: most - 1], " and ".join(asked[most - 1 :])][: len(asked)])
        count = f"2 to {most}"
        written = await self._ask(
            texts.SPLIT.format(count=count, question=question), texts.split_shape(most), 500
        )
        known = checks.numbers(question)
        kept = [question] if how_to else []  # then the parts only add to it
        for part in texts.read_list(written, "parts"):
            part = checks.with_subject(checks.tidy(part)[:300], question)
            # A number of its own would end up in a heading of the report without any source
            if part and checks.numbers(part) <= known and all(checks.alike(part, p) < 0.8 for p in kept):
                kept.append(part)
        return [Part(question=p) for p in kept[:most] or [question]]

    async def _one_for_each(self, asked: list[str]) -> list[Part]:
        """Make a part of each question that was asked. The model only says what "it" stands for."""
        question = self.research.question
        listed = "\n".join(f"{n}. {clause}?" for n, clause in enumerate(asked, 1))
        written = await self._ask(
            texts.ALONE.format(question=question, listed=listed, count=len(asked)), texts.split_shape(len(asked)), 400
        )
        whole = [checks.tidy(p)[:300] for p in texts.read_list(written, "parts")]
        parts = [Part(question=f"{_capital(asked[0])}?")]
        for n, clause in enumerate(asked[1:], 1):
            said = whole[n] if len(whole) == len(asked) else ""
            if not checks.asks_the_same(clause, said, question):
                said = f"{_capital(clause)}? ({_capital(asked[0])})"
            parts.append(Part(question=said))
        return parts

    # ------------------------------------------------------------------------- one part

    async def _look_into(self, part: Part) -> None:
        if self.research.files:
            if await research_files.look(self, part):
                return
            if self.research.web == "never":  # only the files are to be used
                part.why, part.status = "Not in your files", "not_found"
                return
        self._step(part, "deciding", "deciding how to answer")
        short = await self._decide(part)
        if short and await self._confirmed(part, short):
            return
        if part.way == "web":
            await self._from_the_web(part)
            if part.status == "not_found" and short:
                part.way, part.why = "knows", "The web did not say"
        if part.way == "knows":  # also if there turned out to be no internet
            await self._from_the_model(part, short)

    async def _confirmed(self, part: Part, short: str) -> bool:
        """Check with one search what the model believes to know: it can agree with itself on a mistake.

        The descriptions of the results are enough for that. If they say the same, the section is written
        from them. If not, nothing of it is kept, and the pages have to be read.
        """
        self._step(part, "searching", "checking it with one search")
        results = await self._search([checks.clean_query(checks.search_words(part.question))])
        if results is None:
            self._no_internet(part)
            return False
        told = {str(r.get("href") or r.get("url") or "").split("#")[0]: str(r.get("body") or "") for r in results}
        passages = [
            _Passage(_Result(url, title, checks.site_of(url)), title, " ".join(told[url].split()))
            for url, title in checks.pick_pages(results, part.question, _DESCRIPTIONS)
            if len(told.get(url, "").split()) >= 8
        ]
        if passages:
            shown = "\n\n".join(texts.passage_block(n, p.heading, p.text) for n, p in enumerate(passages, 1))
            asked = texts.FACTS.format(passages=shown, question=part.question)
            self._add_facts(part, passages, await self._ask(asked, texts.FACTS_SHAPE, 500))
        if part.facts:
            said = "\n".join(f"- {f.text}" for f in part.facts)
            asked = texts.COMPARE.format(question=part.question, answer=short, facts=said)
            result = texts.read_text(await self._ask(asked, texts.COMPARE_SHAPE, 20), "result")
            quoted = " ".join(f.quote for f in part.facts)
            if result == "same" and checks.numbers(short) <= checks.numbers(f"{said}\n{quoted}"):
                self._step(part, "writing", "writing the section")
                await self._write(part)
                part.way, part.status = "web", "done"
                return True
        part.facts = []
        part.way, part.why = "web", "A search did not confirm the model"
        return False

    def _no_internet(self, part: Part) -> None:
        self._offline = True
        self.research.note = _NO_INTERNET
        part.way, part.why = "knows", "No internet"

    async def _decide(self, part: Part) -> str:
        """Set how the part is answered. Returns the short answer if the model knows it."""
        choice = self.research.web
        if choice == "never":
            part.way, part.why = "knows", "You chose never"
        elif self._offline:
            part.way, part.why = "knows", "No internet"
        elif choice == "always":
            part.way, part.why = "web", "You chose always"
        elif (rule := checks.web_rule(part.question)) == "web":
            part.way, part.why = "web", "This can change"
        elif rule == "never":
            part.way, part.why = "knows", "Nothing to look up"
        elif not checks.asks_for_one(part.question):  # three short answers and one search would prove little
            part.way, part.why = "web", "This has several sides"
        else:
            answers = []
            for seed in (1, 2, 3):
                written = await self._ask(
                    texts.ANSWER.format(question=part.question),
                    texts.ANSWER_SHAPE,
                    40,
                    temperature=0.8,
                    seed=seed,
                )
                answers.append(texts.read_text(written, "answer"))
                if not checks.agree(*[answers[0]] * 2, answers[-1], part.question):
                    break  # no need to ask again
            if len(answers) == 3 and checks.agree(*answers, question=part.question):
                part.way, part.why = "knows", "3 of 3 answers agree"
                return answers[0]
            part.way, part.why = "web", "The answers differ"
        return ""

    async def _from_the_model(self, part: Part, short: str) -> None:
        self._step(part, "writing", "writing from what the model knows")
        hint = f"The short answer is: {short}\n" if short else ""
        written = await self._ask(texts.KNOWS.format(question=part.question, short=hint), texts.TEXT_SHAPE, 350)
        text = " ".join(checks.sentences(CITE_RE.sub("", checks.tidy(texts.read_text(written))))[:5])
        # What the three answers agreed on may not get lost or changed on the way
        if not text or not checks.numbers(short) <= checks.numbers(text):
            text = short
        part.text = " ".join(text.split())
        part.status = "done" if part.text else "not_found"

    async def _from_the_web(self, part: Part) -> None:
        tried: list[str] = []
        seen: list[tuple[str, str]] = []
        for again in (False, True):
            self._step(part, "searching", "searching the web" + (" again" if again else ""))
            queries = await self._queries(part, tried, seen)
            if not queries:
                break
            tried += queries
            results = await self._search(queries)
            if results is None:
                self._no_internet(part)
                return
            wanted = 3 if self.research.depth == "short" else 4
            chosen = checks.pick_pages(results, part.question, wanted + len(seen))
            chosen = [c for c in chosen if c not in seen][:wanted]
            seen += chosen
            papers = [] if again else await self._papers_on(part)
            if not chosen and not papers:
                continue
            passages = []
            if chosen:
                self._step(part, "reading", f"reading {len(chosen)} page{'s' if len(chosen) > 1 else ''}")
                passages = await self._read(part, chosen, " ".join([part.question, *tried]))
            passages += papers
            if passages:
                await self._take_facts(part, passages)
            if part.facts:
                break
        if not part.facts:
            part.status = "not_found"
            return
        self._step(part, "writing", "writing the section")
        await self._write(part)
        part.status = "done"

    async def _papers_on(self, part: Part) -> list[_Passage]:
        """For a question of science, up to 3 papers, their abstracts as the text of a page."""
        if not (checks.about_science(self.research.question) or checks.about_science(part.question)):
            return []
        words = checks.search_words(part.question)
        try:
            found = await self._unless_stopped(self.papers.search(words))
        except OSError:
            return []
        fit = [p for p in found if p.abstract and checks.shares_subject(words, f"{p.title} {p.abstract}")]
        passages = []
        for paper in fit[:3]:
            text = SecretScrubber.scrub(" ".join(paper.abstract.split()[:220]))
            page = next((p for p in self.saved.pages if p.url == paper.url), None)
            page = page or self._keep_page(paper.url, paper.title, text)
            if all(p.url != paper.url for p in self.saved.papers):
                self.saved.papers.append(paper)
            part.pages += 1
            passages.append(_Passage(page, page.title, text))
        return passages

    async def _queries(self, part: Part, tried: list[str], seen: list[tuple[str, str]]) -> list[str]:
        other = ""
        if tried:
            closest = "\n".join(f"- {title}" for _, title in seen[:2]) or "- none"
            other = texts.OTHER_WORDS.format(titles=closest, before="; ".join(tried))
        written = await self._ask(
            texts.QUERIES.format(question=part.question, other=other), texts.QUERIES_SHAPE, 120
        )
        queries = [checks.clean_query(q) for q in texts.read_list(written, "queries")[:2]]
        queries.append(checks.clean_query(checks.search_words(part.question)))
        done = {q.lower() for q in tried}
        unique = {q.lower(): q for q in queries if q and q.lower() not in done}
        return list(unique.values())

    async def _search(self, queries: list[str]) -> list[dict[str, Any]] | None:
        """Return what the searches found, or None if there is no internet."""
        found = await self._unless_stopped(
            _gather(asyncio.to_thread(self.web.search, q, _SEARCH_RESULTS) for q in queries)
        )
        results: list[dict[str, Any]] = []
        failed = 0
        for answer in found:
            if isinstance(answer, BaseException):
                # The search library also raises when it merely found nothing
                failed += "no results" not in str(answer).lower()
            else:
                self._searched = True
                results += answer
        if failed == len(found) and not self._searched:
            return None
        return results

    async def _read(self, part: Part, chosen: list[tuple[str, str]], about: str) -> list[_Passage]:
        """Read the pages at the same time, and pick the passages that fit the part best."""
        held = {page.url: page for page in self.saved.pages}
        room = max(0, MAX_PAGES - len(held))
        new = [(url, title) for url, title in chosen if url not in held][:room]
        if not new and not any(url in held for url, _ in chosen):
            raise _Enough(f"The research stopped after {MAX_PAGES} pages.")
        fetched = await self._unless_stopped(_gather(self._fetch(url) for url, _ in new))
        for (url, title), got in zip(new, fetched, strict=True):
            if isinstance(got, tuple) and got[0]:  # an error of one page never stops the research
                held[url] = self._keep_page(url, title, *got)
        pages = [held[url] for url, _ in chosen if url in held]
        part.pages += len(pages)
        cut = [await asyncio.to_thread(_passages_of, page) for page in pages]
        return [_Passage(pages[n], h, t) for n, h, t in checks.best_passages(cut, about)]

    async def _fetch(self, url: str) -> tuple[str, str]:
        """Return the text of a page, and the day it was last changed."""
        async with asyncio.timeout(_FETCH_TIMEOUT_S):
            body, kind = await self.web.fetch(url)
        if not re.search(r"html|text|xml", kind or "text/html", re.IGNORECASE):
            return "", ""
        text = await asyncio.to_thread(extract_clean_markdown, body, kind, url)
        return text, await asyncio.to_thread(page_date, body, kind, url)

    def _keep_page(self, url: str, title: str, markdown: str, day: str = "") -> Page:
        """Save the text of a page like an attached document, for the follow-up questions."""
        site = checks.site_of(url)
        title = SecretScrubber.scrub(title)
        folder = self.layout.session_paths(self.research.session_id).attachments_dir
        folder.mkdir(parents=True, exist_ok=True)
        file_id = uuid.uuid4().hex[:12]
        path = folder / file_id
        blocks = checks.page_passages(markdown)
        doc = {
            "unit": "section",
            "pages": 0,
            "headings": list(dict.fromkeys(h for h, _ in blocks if h))[:30],
            "blocks": blocks,
        }
        path.write_text(markdown, encoding="utf-8")
        (folder / f"{file_id}.doc.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        file = Attachment(
            id=file_id,
            name=f"{title} ({url})",
            kind="document",
            mime="text/markdown",
            size=len(markdown.encode()),
            path=str(path),
            tokens=doc_text.size(doc),
            use="parts",
        )
        page = Page(url=url, title=title, site=site, file=file, date=day)
        self.saved.pages.append(page)
        return page

    # ------------------------------------------------------------------------- the facts

    async def _take_facts(self, part: Part, passages: list[_Passage]) -> None:
        shown = "\n\n".join(
            texts.passage_block(n, p.heading, p.text) for n, p in enumerate(passages, 1)
        )
        prompt = texts.FACTS.format(passages=shown, question=part.question)
        failed = self._add_facts(part, passages, await self._ask(prompt, texts.FACTS_SHAPE, 900))
        if not failed:
            return
        again = texts.AGAIN.format(failed="\n".join(f"- {fact}: {why}" for fact, why in failed))
        before = len(part.facts)
        self._add_facts(part, passages, await self._ask(f"{prompt}\n\n{again}", texts.FACTS_SHAPE, 900))
        part.dropped += max(0, len(failed) - (len(part.facts) - before))

    def _add_facts(self, part: Part, passages: list[_Passage], written: str) -> list[tuple[str, str]]:
        """Check what the model wrote, keep what holds, and return the rest with the reason."""
        failed: list[tuple[str, str]] = []
        for fact, number, quote in texts.read_facts(written)[:5]:
            fact = checks.tidy(CITE_RE.sub("", fact))
            named = passages[number - 1 : number] if number > 0 else []
            # A model may count wrongly, so the other passages are looked at too
            found = next(
                ((p, real) for p in [*named, *passages] if (real := checks.quote_in(p.text, quote))), None
            )
            if found is None:
                failed.append((fact, "the quote is not in the passage, copy the exact words"))
                continue
            passage, real = found
            if not checks.on_the_subject(fact, f"{real} {passage.page.title}", part.question):
                continue  # asking again would not make it fit
            problem = checks.fact_problem(fact, real, passage.text)
            if problem:
                failed.append((fact, problem))
            elif fact:
                self._keep_fact(part, fact, real, passage)
        return failed

    def _keep_fact(self, part: Part, text: str, quote: str, passage: _Passage) -> None:
        page = passage.page
        source = self.research.source_for(page.url, page.title, page.site)
        if isinstance(page, Page):
            source.date = page.date
        if paper := next((p for p in self.saved.papers if p.url == page.url), None):
            describe(source, paper)
        if page.url.startswith("file:"):
            source.kind = "file"
        held = next((f for f in part.facts if _same(f, text)), None)
        if held is not None:
            if held.source != source.n and source.n not in held.confirmed_by:
                held.confirmed_by.append(source.n)
        else:
            part.facts.append(Fact(text=text, source=source.n, quote=quote))
        if passage.text not in source.passages:
            source.passages.append(passage.text)

    # ------------------------------------------------------------------------- the text

    async def _write(self, part: Part) -> None:
        days = {s.n: s.date for s in self.research.sources}
        facts = part.facts
        if checks.web_rule(part.question) == "web":  # for what can change, the newest belongs first
            facts = sorted(facts, key=lambda f: days.get(f.source, ""), reverse=True)
        listed = "\n".join(f"- {f.text} [{f.source}]" for f in facts)
        written = await self._ask(
            texts.WRITE.format(facts=listed, question=part.question), texts.TEXT_SHAPE, 450
        )
        kept = []
        for sentence in checks.sentences(checks.tidy(texts.read_text(written)))[:5]:
            if checked := _checked(sentence, part.facts, part.question, 0.5):
                kept.append(checked)
        if not kept:  # the facts themselves have passed every check
            kept = [_cited(f.text, f.source) for f in facts[:5]]
        kept += _differences(facts, days)
        part.text = " ".join(kept)

    async def _conclude(self, note: str = "") -> None:
        """Write the short answer, number the sources, and put the report into the conversation."""
        research = self.research
        done = [p for p in research.parts if p.status == "done"]
        results = {"solve": research_solve, "discover": research_discover, "compare": research_compare}
        if research.aim in results and (own := results[research.aim].result(research)):
            research.answer = own
        elif done and len(research.parts) == 1:
            research.answer = done[0].text
        elif done:
            self._doing("Writing the short answer")
            research.status = "running"
            research.answer = await self._short_answer(done)
        if note:
            research.note = note
        elif not done:
            research.note = "Nothing reliable was found for this question."
        elif all(p.way == "knows" for p in done) and not research.note and research.aim == "find":
            research.note = OWN_KNOWLEDGE
        research.renumber()
        research.next = next_questions(research)
        self._check_stop()
        await self._put_report()
        research.status = "done"
        self._changed()

    async def _short_answer(self, done: list[Part]) -> str:
        listed = "\n".join(f"- {p.question}: {p.text}" for p in done)
        while doc_text.rough_tokens(listed) > 1_800:
            listed = listed[: len(listed) * 9 // 10]
        prompt = texts.SUMMARY.format(parts=listed, question=self.research.question)
        facts = [f for p in done for f in p.facts]
        known = " ".join(p.text for p in done if p.way == "knows")
        mixed = bool(known) and bool(facts)
        for attempt in range(2):
            written = await self._ask(prompt, texts.TEXT_SHAPE, 350, temperature=0.1 + 0.3 * attempt)
            found = checks.sentences(checks.tidy(texts.read_text(written)))[:4]
            kept = [_summed_up(s, facts, known, self.research.question, mixed) for s in found]
            if kept and all(kept):
                return " ".join(_for_every_part(kept, done, mixed))
        return " ".join(_for_every_part([], done, mixed))

    async def _put_report(self) -> None:
        """Put the report into the conversation, with the pages behind it for follow-up questions."""
        session_id = self.research.session_id
        files = [page.file for page in self.saved.pages]
        rows = await self.store.get_all_messages(session_id)
        if any(row.message.name == REPORT for row in rows):
            return
        # The report answers the question, unless other messages were sent since
        turn = rows[-1].turn_index if len(rows) == 1 else await self.store.next_turn_index(session_id)
        for file in [*files, *self.research.files]:
            doc = await asyncio.to_thread(doc_text.content, file)
            await self.store.index_document(session_id, file.id, turn, doc_text.passages(doc))
        report = ChatMessage(
            role="assistant", name=REPORT, content=report_text(self.research), attachments=files
        )
        await self._say(report, turn)


# --------------------------------------------------------------------------------- helpers


def describe(source: Source, paper: Paper) -> None:
    """Note what a citation of a paper needs."""
    source.kind, source.authors, source.year = "paper", paper.authors, paper.year
    source.venue, source.doi = paper.venue, paper.doi


async def _gather(works: Any) -> list[Any]:
    return await asyncio.gather(*works, return_exceptions=True)


def _passages_of(page: Page) -> list[tuple[str, str]]:
    try:
        return [(h, t) for h, t in doc_text.content(page.file)["blocks"]]
    except (OSError, ValueError):
        return []


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= 200 else f"{text[:199]}…"


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _cited(sentence: str, *numbers: int) -> str:
    return f"{sentence.rstrip()} {''.join(f'[{n}]' for n in numbers)}"


def _fit(part: Part, sentence: str) -> tuple[bool, float]:
    """How well a sentence fits a part: first by the sources it names, then by its words."""
    cited = {n for f in part.facts for n in (f.source, *f.confirmed_by)}
    return bool({int(n) for n in CITE_RE.findall(sentence)} & cited), checks.support(sentence, part.text)


def _for_every_part(sentences: list[str], done: list[Part], mixed: bool) -> list[str]:
    """Put a short answer in the order of the parts, so that none is left out and none takes all the room.

    A small model likes to sum up only the first one.
    """
    of_part: dict[str, list[str]] = {part.id: [] for part in done}
    for sentence in sentences:
        fits = [_fit(part, sentence) for part in done]
        of_part[done[fits.index(max(fits))].id].append(sentence)
    chosen = []
    for part in done:
        if mine := of_part[part.id][: 4 if len(done) == 1 else 2]:
            chosen += mine
        elif first := next(iter(checks.sentences(part.text)), ""):
            chosen.append(_unchecked(first) if mixed and part.way == "knows" else first)
    return chosen


def _unchecked(sentence: str) -> str:
    """Say in a sentence that only the model stands behind it."""
    plain = sentence.rstrip()
    end = plain[-1] if plain[-1:] in (".", "!", "?") else "."
    return f"{plain.rstrip('.!?')} {_NOT_CHECKED}{end}"


def _same(fact: Fact, other: str) -> bool:
    """Say whether two facts state the same: equal numbers about the same words."""
    figures = checks.numbers(fact.text)
    if figures != checks.numbers(other) or checks.negated(fact.text) != checks.negated(other):
        return False
    return checks.alike(fact.text, other) >= (0.5 if figures else 0.8)


def _more_time(speed: float | None) -> int:
    """Return the seconds a slow model gets on top of the usual ones: half as fast, twice the time."""
    if not speed or speed >= _USUAL_SPEED:
        return 0
    return int(min(MAX_SECONDS * _USUAL_SPEED / speed, MAX_SLOW_SECONDS)) - MAX_SECONDS


def _differences(facts: list[Fact], days: dict[int, str]) -> list[str]:
    """Say where the sources give different numbers for the same thing, and which of them is newer."""
    said = []
    for at, one in enumerate(facts):
        for other in facts[at + 1 :]:
            first, second = checks.numbers(one.text), checks.numbers(other.text)
            if (
                one.source != other.source
                and first
                and second
                and not first & second
                and checks.alike(one.text, other.text) >= 0.6
            ):
                newer, older = sorted((one, other), key=lambda f: days.get(f.source, ""), reverse=True)
                first_day, second_day = days.get(newer.source, ""), days.get(older.source, "")
                names = ("one", "another")
                if second_day and _days_between(second_day, first_day) >= _NEWER_DAYS:
                    names = f"the newer one, of {spoken(first_day)},", f"an older one, of {spoken(second_day)},"
                else:
                    newer, older = one, other
                said.append(
                    f"The sources differ here: {names[0]} says “{newer.text.rstrip('.')}” [{newer.source}], "
                    f"{names[1]} “{older.text.rstrip('.')}” [{older.source}]."
                )
    return said[:2]


def _days_between(first: str, second: str) -> int:
    try:
        return (date.fromisoformat(second) - date.fromisoformat(first)).days
    except ValueError:
        return 0


def _checked(sentence: str, facts: list[Fact], question: str, needed: float) -> str:
    """Return the sentence with its marks if the facts it cites really say it, else nothing."""
    marks = [int(n) for n in CITE_RE.findall(sentence)]
    plain = CITE_RE.sub("", sentence).strip()
    if not marks:
        marks = checks.most_alike(plain, [(f.source, f"{f.text} {f.quote}") for f in facts])
        sentence = _cited(plain, *marks)
    cited = [f for f in facts if {f.source, *f.confirmed_by} & set(marks)]
    known = {n for f in cited for n in (f.source, *f.confirmed_by)}
    if not cited or not set(marks) <= known or len(plain.split()) < 2:
        return ""
    said = "\n".join(f"{f.text}\n{f.quote}" for f in cited)
    if (
        not checks.numbers(plain) <= checks.numbers(said)
        or checks.missing_names(plain, f"{said}\n{question}")
        or (checks.negated(plain) and not checks.negated(said))
        or all(checks.negated(f.text) for f in cited) and not checks.negated(plain)
        or checks.support(plain, f"{said}\n{question}") < needed
    ):
        return ""
    return sentence


def _summed_up(sentence: str, facts: list[Fact], known: str, question: str, mixed: bool) -> str:
    """Like `_checked`, for the short answer, which may also rest on what the model knows."""
    plain = CITE_RE.sub("", sentence).strip()
    if CITE_RE.search(sentence) and facts:
        return _checked(sentence, facts, question, 0.4)
    if (
        known
        and checks.numbers(plain) <= checks.numbers(known)
        and not checks.missing_names(plain, f"{known}\n{question}")
        and checks.support(plain, f"{known}\n{question}") >= 0.6
    ):
        return _unchecked(plain) if mixed else plain
    return _checked(plain, facts, question, 0.6) if facts else ""
