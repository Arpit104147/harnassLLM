"""Makes an animation out of a question.

What the app knows exactly, such as a sorting method or a known law, it draws by itself, without a model. For
everything else it chooses the kind of picture, and the model fills it in with one small answer in a fixed
form. The app checks that answer, asks once more if something cannot be, and draws it.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any, Protocol

from harnass.engine import animation as scenes
from harnass.engine import doc_text
from harnass.engine import research_checks as checks
from harnass.engine.animation import Animation
from harnass.engine.doc_text import rough_tokens
from harnass.engine.small_jobs import SmallJobs, Stopped
from harnass.models import Attachment, ChatMessage, SessionInfo, StreamEvent
from harnass.providers.base import BaseProviderAdapter, ProviderError
from harnass.storage import SessionStore, TranscriptLogger, WorkspaceLayout
from harnass.tools.web import extract_clean_markdown


# The app starts faster if the hundreds of pictures are only loaded when somebody wants one
if TYPE_CHECKING:
    from types import ModuleType


# "Animate this" means the answer before
_THE_ANSWER_BEFORE_RE = re.compile(
    r"^\W*(?:(?:please|pls|can you|now|ok) )*(?:/animate|animate|show|explain|make|turn)?\s*(?:me )?(?:it|this|that|the answer)?\s*"
    r"(?:in|as|into|with)?\s*(?:an? )?(?:animation)?\W*$",
    re.IGNORECASE,
)
_ANIMATE_RE = re.compile(r"^\s*/animate\b\s*", re.IGNORECASE)
_WANTS_ANIMATION_RE = re.compile(
    r"^\W*(?:(?:please|pls|plz|hey|ok|now|can you|could you|will you|i want(?: you)? to|help me|let'?s) )*(?:"
    r"animate\b(?! (?:the|my|our) (?:button|menu|page|header|logo|div|text|css|sidebar|cards?)\b)"
    r"|(?:make|create|show|give|draw|build)(?: me)? (?:an? |the )?(?:\w+ ){0,2}animations? (?:of|about|on|that|which|to|how|for)\b"
    r"|(?:explain|show|teach|tell)\b.{3,160}\b(?:with|as|in|by|using|through) an? (?:\w+ )?animation\b)",
    re.IGNORECASE,
)
# Somebody wants a program that moves, and no explanation
_TO_PROGRAM_RE = re.compile(r"\b(?:css|html|javascript|react|svg|canvas|three\.?js|pygame|manim|matplotlib|flutter|python (?:script|program|code|file)|(?:in|with|using) (?:python|code|java|c\+\+))\b", re.IGNORECASE)
# "animate this code: …" is about the program itself
_THIS_CODE_RE = re.compile(r"^\W*(?:(?:please|pls|can you|now) )*animate (?:this|my|the following|how this) (?:\w+ )?(?:code|program|function|script|loop)\b", re.IGNORECASE)
_ANIMATED_RE = re.compile(r"\banimat(?:ed?|ion|ions)\b", re.IGNORECASE)
_MOST_FACTS = 1_500  # tokens
_MOST_FROM_WEB, _FETCH_TIMEOUT_S = 1_100, 10
_NO_STORY = "I could not make an animation out of this. Try it in other words, such as \"how a letter gets to its address\"."


def _kinds() -> ModuleType:
    from harnass.engine import animation_kinds

    return animation_kinds


def asks_for_animation(text: str) -> bool:
    """Tell whether a message plainly asks to explain something with an animation."""
    said = " ".join(text[:400].split())
    wants = _WANTS_ANIMATION_RE.search(said)
    if not wants and _ANIMATED_RE.search(said):
        from harnass.engine.animation_methods import methods_in

        wants = methods_in(said)
    return bool(wants) and (not _TO_PROGRAM_RE.search(said) or bool(_THIS_CODE_RE.match(said)))


class Web(Protocol):
    """How facts are looked up."""

    def search(self, query: str, max_results: int) -> list[dict[str, Any]]: ...

    async def fetch(self, url: str) -> tuple[str, str]: ...


class AnimationRunner:
    """Answers one message of a chat with an animation."""

    def __init__(
        self,
        *,
        adapter: BaseProviderAdapter,
        session: SessionInfo,
        store: SessionStore,
        layout: WorkspaceLayout,
        cancel: asyncio.Event,
        web: Web | None = None,
    ) -> None:
        self.session, self.store, self.cancel, self.web = session, store, cancel, web
        self.transcript = layout.session_paths(session.id).transcript_path
        self.jobs = SmallJobs(adapter, session, cancel)
        self.sources: list[tuple[str, str]] = []
        self._written = ""  # the last answer of the model, which may still be good for something

    async def run(self, question: str, attachments: list[Attachment] | None = None) -> AsyncIterator[StreamEvent]:
        """Yield the events of the answer."""
        from harnass.engine.loop import derive_session_title

        before = [r.message for r in await self.store.get_all_messages(self.session.id)]
        if self.session.title.strip() in ("", "New Session", "Untitled") and (title := derive_session_title(question)):
            await self.store.update_session_settings(self.session.id, title=title)
        turn = await self.store.next_turn_index(self.session.id)
        await self._save(ChatMessage(role="user", content=question, attachments=attachments or []), turn)
        shown = trouble = ""
        try:
            async for animation, doing in self._make(question, before, attachments or []):
                if animation:
                    if shown:
                        yield StreamEvent(type="content_recalled", data={"text": shown})
                    shown = animation.block()
                    yield StreamEvent(type="content_delta", data={"delta": shown})
                if doing:
                    yield StreamEvent(type="status", data={"stage": "tests", "label": doing})
        except Stopped:
            if shown:  # what is drawn already can be watched
                await self._save(ChatMessage(role="assistant", content=shown), turn)
            yield StreamEvent(type="aborted", data={"reason": "cancelled_by_user"})
            return
        except ProviderError as exc:
            trouble = str(exc)
            if not shown:
                yield StreamEvent(type="error", data={"message": trouble})
                return
        more = ""
        if not shown:
            more = _NO_STORY
        elif trouble:
            more = f"\n\nThe model stopped answering, so the last steps are missing: {trouble}"
        elif self.sources:
            more = "\n\nLooked up: " + ", ".join(f"[{title}]({url})" for title, url in self.sources)
        if more:
            yield StreamEvent(type="content_delta", data={"delta": more})
        await self._save(ChatMessage(role="assistant", content=shown + more), turn)
        yield StreamEvent(type="done", data={"finish_reason": "stop", "steps": 1})

    async def _make(
        self, question: str, before: list[ChatMessage], files: list[Attachment]
    ) -> AsyncIterator[tuple[Animation | None, str]]:
        kinds = await asyncio.to_thread(_kinds)
        wanted, facts = self._topic(question, before)
        if files and (read := await asyncio.to_thread(_from_files, files, wanted)):
            facts = read
        if not facts and (known := self._known(wanted)):
            async for shown in _at_once(known):
                yield shown
            return
        if not facts and self.web:
            yield None, "Looking it up"
            facts = await self._look_up(wanted)
        kind = kinds.kind_for(wanted)
        if not kind:
            yield None, "Choosing the picture"
            prompt = kinds.CHOICE.format(question=wanted[:600])
            kind = kinds.read_choice(await self.jobs.ask(prompt, kinds.CHOICE_FORM, 20)) or kinds.PLACES
        drawn: list[Animation] = []
        async for doing in self._ask_for(kind, wanted, facts, drawn):
            yield None, doing
        # Whatever the model wrote, its sentences can still be shown one after the other
        if drawn or (cards := kinds.cards_from(self._written)):
            async for shown in _at_once(drawn[0] if drawn else cards):
                yield shown

    def _known(self, wanted: str) -> Animation | None:
        """Draw what needs no model: a small Python program, or a known method."""
        from harnass.engine.animation_methods import exact

        kinds = _kinds()
        if code := kinds.code_in(wanted):
            return kinds.walked(code)
        return exact(wanted)

    def _topic(self, question: str, before: list[ChatMessage]) -> tuple[str, str]:
        """Return what shall be explained, and the text it has to keep to."""
        wanted = _ANIMATE_RE.sub("", question).strip()
        last = next((m.content for m in reversed(before) if m.role == "assistant" and m.content.strip()), "")
        asked = next((m.content for m in reversed(before) if m.role == "user"), "")
        if not last or wanted and not _THE_ANSWER_BEFORE_RE.match(wanted):
            return wanted, ""
        facts = scenes.without_scenes(last)
        while rough_tokens(facts) > _MOST_FACTS:
            facts = facts[: int(len(facts) * 0.8)]
        return _ANIMATE_RE.sub("", asked).strip() or "the text below", f"\nKeep to this text:\n{facts}\n"

    async def _look_up(self, wanted: str) -> str:
        """Return a few passages from the web. Without internet, the model tells what it knows."""
        assert self.web
        web = self.web
        try:
            async with asyncio.timeout(3 * _FETCH_TIMEOUT_S):
                query = checks.clean_query(checks.search_words(wanted) or wanted)
                found = [r for r in await asyncio.to_thread(web.search, query, 6) if str(r.get("href") or r.get("url") or "").startswith("http")][:4]
                pages = await asyncio.gather(*(self._page(web, str(r.get("href") or r.get("url"))) for r in found))
        except Exception:  # noqa: BLE001 - whatever goes wrong with a search, the animation is made without it
            return ""
        self.jobs.check_stop()
        cut = [page or [("", str(r.get("body") or ""))] for r, page in zip(found, pages, strict=True)]
        best = checks.best_passages(cut, wanted, room=_MOST_FROM_WEB)
        for n in dict.fromkeys(page for page, _, _ in best):
            title = re.sub(r"[\[\]\n]", " ", str(found[n].get("title") or checks.site_of(str(found[n].get("href")))))
            self.sources.append((" ".join(title.split())[:80], str(found[n].get("href") or found[n].get("url"))))
        return "\nKeep to these facts from the web:\n" + "\n".join(f"- {text}" for _, _, text in best) + "\n" if best else ""

    async def _page(self, web: Web, url: str) -> list[tuple[str, str]]:
        try:
            async with asyncio.timeout(_FETCH_TIMEOUT_S):
                body, kind = await web.fetch(url)
            return checks.page_passages(await asyncio.to_thread(extract_clean_markdown, body, kind, url))[:60]
        except Exception:  # noqa: BLE001 - one page that cannot be read is not missed
            return []

    async def _ask_for(self, name: str, wanted: str, facts: str, drawn: list[Animation]) -> AsyncIterator[str]:
        """Ask for the content of one kind of picture, and say how far it is. The result goes into `drawn`."""
        kinds = _kinds()
        kind = kinds.KINDS[name]
        prompt = kind.ask.format(question=wanted[:3_000], facts=facts)
        best, note = None, ""
        for temperature in (0.2, 0.6):
            async for doing in self._write(prompt + note, kind.form, kind.tokens, temperature):
                yield doing
            found = kinds.read(name, self._written)
            if found is None:
                continue
            wrong = found.get("wrong") or []
            if best is None or len(wrong) < len(best.get("wrong") or []):
                best = found
            if not wrong:
                break
            note = f"\n\nCareful: {'; '.join(wrong[:3])}. Do it again."
        if best is not None:
            drawn.append(kinds.picture(name, best))

    async def _write(self, prompt: str, form: dict[str, Any], tokens: int, temperature: float) -> AsyncIterator[str]:
        """Let the model write, and say how many steps are there already."""
        count = 0
        yield "Thinking up the steps"
        async for text in self.jobs.stream(prompt, form, tokens, temperature=temperature):
            self._written = text
            if (now := text.count('"say"')) > count:
                count = now
                yield f"Thinking up the steps: {count}"

    async def _save(self, message: ChatMessage, turn: int) -> None:
        message.model_id = self.session.active_model_id
        await self.store.append_message(self.session.id, message, turn)
        TranscriptLogger.append_message(self.transcript, turn, message)


def _from_files(files: list[Attachment], wanted: str) -> str:
    """Return the passages of attached files that fit the question best."""
    docs = [doc_text.content(item) for item in files if item.kind != "image" and item.path]
    best = checks.best_passages([doc_text.passages(doc) for doc in docs], wanted, room=_MOST_FACTS)
    # "Explain this" names nothing, so the beginning has to do
    texts = [text for _, _, text in best] or [text for doc in docs for _, text in doc_text.passages(doc)[:4]]
    return "\nKeep to this text:\n" + "\n".join(texts) + "\n" if texts else ""


async def _at_once(animation: Animation) -> AsyncIterator[tuple[Animation, str]]:
    """Show the first step first. So the interface sees that it is new, and plays it."""
    whole = animation.ready
    animation.ready = 1
    yield animation, ""
    animation.ready = whole
    yield animation, ""
