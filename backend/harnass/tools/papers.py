"""Scientific papers from free services: what they are about, and their whole text where it is free.

OpenAlex, arXiv and Europe PMC are asked. None wants an account, and nothing but the search words and
the name of the app is sent to them.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urljoin
from xml.etree import ElementTree

import httpx
from pydantic import BaseModel, Field

from harnass.engine import doc_text
from harnass.engine import research_checks as checks
from harnass.tools import documents
from harnass.tools.web import _PublicOnly, validate_public_url

_OPENALEX = "api.openalex.org"
_ARXIV = "export.arxiv.org"
_EUROPEPMC = "www.ebi.ac.uk"
_EPMC = f"https://{_EUROPEPMC}/europepmc/webservices/rest"
_ARXIV_HOSTS = (_ARXIV, "arxiv.org")
_USER_AGENT = "harnassLLM"
_SEARCH_SECONDS = 10
_TEXT_SECONDS = 30
_MAX_BYTES = 20 * 1024 * 1024
_ATOM = "{http://www.w3.org/2005/Atom}"
_ARXIV_NS = "{http://arxiv.org/schemas/atom}"
_REFERENCES = re.compile(
    r"^[ \t]*(?:\d{1,2}\.?[ \t]+|[IVX]+\.[ \t]+)?(?:references|bibliography|literature cited|works cited)[ \t]*:?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)


class Paper(BaseModel):
    title: str
    url: str
    authors: list[str] = Field(default_factory=list)
    year: str = ""
    venue: str = ""  # the journal or the conference
    doi: str = ""
    abstract: str = ""
    full_text: str = ""  # the address of the free text, if there is one


class PaperSearch(Protocol):
    """How a research reaches papers."""

    async def search(self, words: str, count: int = 8) -> list[Paper]:
        """Return papers that fit, the best first. Raises OSError if no service answered."""
        ...

    async def read(self, paper: Paper) -> list[tuple[str, str]]:
        """Return the whole text as `(heading or page, passage)`, or nothing if it is not free."""
        ...


class NoPapers:
    """For a research that has no way to papers, as in most tests."""

    async def search(self, words: str, count: int = 8) -> list[Paper]:
        return []

    async def read(self, paper: Paper) -> list[tuple[str, str]]:
        return []


class Papers:
    """The real services."""

    # arXiv asks for no more than one request in three seconds, of all researches together
    arxiv_gap = 3.0
    _arxiv_next = 0.0

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def search(self, words: str, count: int = 8) -> list[Paper]:
        asked = await asyncio.gather(
            self._openalex(words, count),
            self._arxiv(words, count),
            self._europepmc(words, count),
            return_exceptions=True,
        )
        answers = [a for a in asked if not isinstance(a, BaseException)]
        if not answers:
            raise OSError("No service for papers answered.")
        wanted = checks.telling(words)

        def worth(paper: Paper) -> tuple[int, bool, bool]:
            common = wanted & checks.telling(f"{paper.title} {paper.abstract}")
            return len(common), bool(paper.abstract), bool(paper.full_text)

        return sorted(_one_of_each(answers), key=worth, reverse=True)[:count]

    async def read(self, paper: Paper) -> list[tuple[str, str]]:
        if not paper.full_text:
            return []
        try:
            raw = await self._get(paper.full_text, _TEXT_SECONDS)
            if raw.startswith(b"%PDF"):
                return await _pdf_passages(raw)
            if paper.full_text.startswith(_EPMC):
                return await asyncio.to_thread(_jats_passages, raw)
        except (OSError, ValueError, httpx.HTTPError, ElementTree.ParseError, documents.DocumentProblem):
            pass
        return []

    async def _get(self, url: str, seconds: float, params: dict[str, Any] | None = None) -> bytes:
        """Read one address over https, following redirects to public addresses only."""
        current = str(httpx.URL(url, params=params) if params else httpx.URL(url))
        async with httpx.AsyncClient(transport=self._transport or _PublicOnly()) as client:
            for _ in range(6):
                address = httpx.URL(current)
                if address.scheme != "https" or validate_public_url(current):
                    raise ValueError(f"Not read: {current}")
                if address.host in _ARXIV_HOSTS:
                    await self._wait_for_arxiv()
                async with asyncio.timeout(seconds):
                    async with client.stream(
                        "GET", current, headers={"User-Agent": _USER_AGENT}, timeout=seconds
                    ) as response:
                        location = response.headers.get("location")
                        if response.is_redirect and location:
                            current = urljoin(current, location.strip())
                            continue
                        response.raise_for_status()
                        if "," in response.headers.get("content-encoding", ""):
                            raise ValueError("The page is packed in an unusual way.")
                        raw = bytearray()
                        async for part in response.aiter_bytes():
                            raw += part
                            if len(raw) > _MAX_BYTES:
                                raise ValueError("The file is too large.")
                        return bytes(raw)
        raise ValueError(f"Too many redirects: {url}")

    async def _wait_for_arxiv(self) -> None:
        now = time.monotonic()
        turn = max(now, Papers._arxiv_next)
        Papers._arxiv_next = turn + self.arxiv_gap
        await asyncio.sleep(turn - now)

    async def _openalex(self, words: str, count: int) -> list[Paper]:
        raw = await self._get(
            f"https://{_OPENALEX}/works", _SEARCH_SECONDS, {"search": words, "per-page": count}
        )
        found = []
        for work in json.loads(raw).get("results") or []:
            doi = _doi(work.get("doi"))
            place = work.get("primary_location") or {}
            free = (work.get("best_oa_location") or {}).get("pdf_url") or ""
            found.append(
                Paper(
                    title=_plain(work.get("title") or work.get("display_name")),
                    url=f"https://doi.org/{doi}" if doi else str(work.get("id") or ""),
                    authors=[
                        name
                        for entry in work.get("authorships") or []
                        if (name := _plain((entry.get("author") or {}).get("display_name")))
                    ],
                    year=str(work.get("publication_year") or ""),
                    venue=_plain((place.get("source") or {}).get("display_name")),
                    doi=doi,
                    abstract=_from_index(work.get("abstract_inverted_index") or {}),
                    full_text=free if free.startswith("https://") else "",
                )
            )
        return found

    async def _arxiv(self, words: str, count: int) -> list[Paper]:
        wanted = re.findall(r"[^\W_]{2,}", words)[:5]
        raw = await self._get(
            f"https://{_ARXIV}/api/query",
            _SEARCH_SECONDS,
            {"search_query": " AND ".join(f"all:{w}" for w in wanted), "max_results": count},
        )
        found = []
        for entry in _xml(raw).iter(f"{_ATOM}entry"):
            number = (entry.findtext(f"{_ATOM}id") or "").partition("/abs/")[2]
            if not number:  # an error is told as an entry too
                continue
            found.append(
                Paper(
                    title=_plain(entry.findtext(f"{_ATOM}title")),
                    url=f"https://arxiv.org/abs/{number}",
                    authors=[_plain(a.findtext(f"{_ATOM}name")) for a in entry.findall(f"{_ATOM}author")],
                    year=(entry.findtext(f"{_ATOM}published") or "")[:4],
                    venue=_plain(entry.findtext(f"{_ARXIV_NS}journal_ref")) or "arXiv",
                    doi=_doi(entry.findtext(f"{_ARXIV_NS}doi")),
                    abstract=_plain(entry.findtext(f"{_ATOM}summary")),
                    full_text=f"https://arxiv.org/pdf/{number}",
                )
            )
        return found

    async def _europepmc(self, words: str, count: int) -> list[Paper]:
        raw = await self._get(
            f"{_EPMC}/search",
            _SEARCH_SECONDS,
            {"query": words, "format": "json", "resultType": "core", "pageSize": count},
        )
        found = []
        for work in (json.loads(raw).get("resultList") or {}).get("result") or []:
            authors = (work.get("authorList") or {}).get("author") or []
            names = [
                _plain(f"{a.get('firstName') or ''} {a.get('lastName') or ''}")
                or _plain(a.get("fullName") or a.get("collectiveName"))
                for a in authors
            ]
            pmcid = re.fullmatch(r"PMC\d+", str(work.get("pmcid") or ""))
            found.append(
                Paper(
                    title=_plain(work.get("title")).rstrip("."),
                    url=f"https://europepmc.org/article/{work.get('source')}/{work.get('id')}",
                    authors=[n for n in names if n],
                    year=str(work.get("pubYear") or ""),
                    venue=_plain(((work.get("journalInfo") or {}).get("journal") or {}).get("title")),
                    doi=_doi(work.get("doi")),
                    abstract=_plain(work.get("abstractText")),
                    full_text=f"{_EPMC}/{pmcid[0]}/fullTextXML"
                    if pmcid and work.get("isOpenAccess") == "Y"
                    else "",
                )
            )
        return found


def _plain(text: Any) -> str:
    """Return a text without tags and line breaks, as the services write titles and abstracts."""
    return " ".join(html.unescape(re.sub(r"<[^<>]{0,200}>", " ", str(text or ""))).split())


def _doi(text: Any) -> str:
    return re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", str(text or "").strip().lower())


def _from_index(index: dict[str, list[int]]) -> str:
    """Put an abstract together from "word: the places where it stands"."""
    placed = sorted((at, word) for word, places in index.items() for at in places)
    return _plain(" ".join(word for _, word in placed))


def _one_of_each(answers: list[list[Paper]]) -> list[Paper]:
    """Make one of a paper that several services know: the same DOI, else the same title."""
    held: dict[str, Paper] = {}
    found: list[Paper] = []
    # Europe PMC and arXiv first: their free texts can be relied on more than a link elsewhere
    for paper in (p for answer in reversed(answers) for p in answer):
        title = re.sub(r"[\W_]+", "", paper.title.lower())
        if not title:
            continue
        keys = [f"title:{title}", *([f"doi:{paper.doi}"] if paper.doi else [])]
        known = next((held[k] for k in keys if k in held), None)
        if known is None:
            known = paper
            found.append(paper)
        else:
            for name in ("authors", "year", "venue", "doi", "abstract", "full_text"):
                if not getattr(known, name) or (name == "venue" and known.venue == "arXiv" and paper.venue):
                    setattr(known, name, getattr(paper, name))
        held.update(dict.fromkeys(keys, known))
    return found


def _xml(raw: bytes) -> ElementTree.Element:
    """Read XML from outside. A file that declares entities is refused: they can fill the memory."""
    text = raw.decode("utf-8")
    if "<!ENTITY" in text:
        raise ValueError("The file declares entities.")
    return ElementTree.fromstring(text)


def _jats_passages(raw: bytes) -> list[tuple[str, str]]:
    """Cut the text of an article of Europe PMC. Its references are outside the body."""
    body = _xml(raw).find(".//body")
    if body is None:
        return []
    blocks: list[list[str]] = []

    def walk(element: ElementTree.Element, heading: str) -> None:
        for child in element:
            if child.tag == "sec":
                title = child.find("title")
                walk(child, heading if title is None else _plain("".join(title.itertext())))
            elif child.tag not in ("title", "ref-list"):
                line = " ".join("".join(child.itertext()).split())
                if not line:
                    continue
                if blocks and blocks[-1][0] == heading:
                    blocks[-1][1] += f"\n{line}"
                else:
                    blocks.append([heading, line])

    walk(body, "")
    return doc_text.passages({"unit": "section", "blocks": blocks})


async def _pdf_passages(raw: bytes) -> list[tuple[str, str]]:
    """Read a PDF like an attached one, and leave out the list of references at its end."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "paper.pdf"
        path.write_bytes(raw)
        doc = await documents.read(path, "pdf")
    return doc_text.passages({**doc, "blocks": _without_references(doc["blocks"])})


def _without_references(blocks: list[list[str]]) -> list[list[str]]:
    total = sum(len(text) for _, text in blocks)
    before = 0
    cut: tuple[int, int] | None = None
    for at, (_, text) in enumerate(blocks):
        for found in _REFERENCES.finditer(text):
            # Not an entry of a table of contents at the start
            if before + found.start() > total * 0.4:
                cut = (at, found.start())
        before += len(text)
    if cut is None:
        return blocks
    at, start = cut
    kept = blocks[:at]
    if blocks[at][1][:start].strip():
        kept.append([blocks[at][0], blocks[at][1][:start]])
    return kept
