"""Turn the page a model's maker wrote into plain Markdown.

The text comes from strangers. The interface never runs or loads anything from it; here it only
becomes readable, because these pages are full of HTML, badges and pictures.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from urllib.parse import urljoin

from markdownify import markdownify
from pydantic import BaseModel


_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
# Every span has a limit: a page made of thousands of openings without an end must not take long
_ATTRIBUTES = r"\b[^>]{0,2000}>"
_HIDDEN_RE = re.compile(r"<!--|<(?:script|style|svg|video|iframe)\b", re.IGNORECASE)
_TABLE_RE = re.compile(rf"<table{_ATTRIBUTES}", re.IGNORECASE)
_ANCHOR_RE = re.compile(rf"<a{_ATTRIBUTES}", re.IGNORECASE)
_HEADING_RE = re.compile(rf"<h[1-6]{_ATTRIBUTES}", re.IGNORECASE)
_BOLD_RE = re.compile(rf"<(?:b|strong){_ATTRIBUTES}", re.IGNORECASE)
_HREF_RE = re.compile(r"\bhref\s*=\s*[\"']([^\"']{0,2000})[\"']", re.IGNORECASE)
_TARGET = r"\((?:[^()\s]|\([^()]{0,300}\)){0,2000}(?:\s{1,9}\"[^\"]{0,300}\")?\)"
_PICTURE_RE = re.compile(rf"!\[[^\]]{{0,500}}\]{_TARGET}|<img{_ATTRIBUTES}", re.IGNORECASE)
_BLOCK_TAGS = "div|p|center|details|summary|section|article|header|footer|figure|figcaption|picture|source|ul|ol|br|hr"
_BLOCK_RE = re.compile(rf"</?(?:{_BLOCK_TAGS}){_ATTRIBUTES}", re.IGNORECASE)
_BLOCK_START_RE = re.compile(rf"\s*</?(?:{_BLOCK_TAGS}|table|h[1-6])\b", re.IGNORECASE)
_INLINE_RE = re.compile(rf"</?(?:a|span|font|small|big|sub|sup|u|i|em|b|strong|kbd|mark|code|li|h[1-6]){_ATTRIBUTES}", re.IGNORECASE)
# A link without words, which is what is left of a badge
_EMPTY_LINK_RE = re.compile(rf"\[\s{{0,99}}\]{_TARGET}")
_LINK_RE = re.compile(r"(?<=\]\()([^)\s]+)")
_LINK_WORDS_RE = re.compile(r"\[([^\]]{0,500})\]\([^)]{0,2000}\)")
_EMPHASIS_RE = re.compile(r"[*`]+|(?<!\w)_+|_+(?!\w)")
_SAYS_WHAT_IT_IS_RE = re.compile(r"\b(?:is|are) (?:an?|the|our|\w+'s)\b|\b(?:version|derivative|family|series) of\b", re.IGNORECASE)
# What people who only convert a model write about their own work
_ABOUT_THE_FILES_RE = re.compile(
    r"\b(?:ggufs?|quants?|quantized|quantization|llama\.cpp|imatrix|discord|guide|tutorial|ko-fi|patreon|"
    r"donat\w+|sponsor\w*|click here|this repo(?:sitory)?|notebooks?|blog|shards?|lora)\b",
    re.IGNORECASE,
)
_MAX_SUMMARY = 300
_MAX_TABLE = 40_000


class ModelCard(BaseModel):
    """The description of a model."""

    # The first sentences that say what it is. Empty when the page has none
    summary: str = ""
    text: str = ""
    # Something was left out, so the page itself shows more
    had_pictures: bool = False


def _replace(text: str, opening: re.Pattern[str], change: Callable[[str, str], str]) -> str:
    """Change every HTML element that starts like `opening`. Gets its first tag and what is inside."""
    done: list[str] = []
    at = 0
    lower = text.lower()
    while match := opening.search(text, at):
        name = re.sub(r"[^a-z0-9!-]", " ", match[0].lower()).split()[0]
        ending = "-->" if name.startswith("!--") else f"</{name}"
        end = lower.find(ending, match.end())
        if end < 0 and opening is not _HIDDEN_RE:
            break  # nothing after this is closed either
        done += [text[at : match.start()], change(match[0], text[match.end() : end] if end >= 0 else "")]
        at = len(text) if end < 0 else end + len(ending)
        if ending != "-->" and 0 <= at < len(text):
            at = max(at, text.find(">", at, at + 100) + 1)
    return "".join([*done, text[at:]])


def _table(tag: str, inside: str) -> str:
    if len(inside) > _MAX_TABLE:
        return ""
    try:
        return f"\n\n{markdownify(f'{tag}{inside}</table>').strip()}\n\n"
    except RecursionError:  # thousands of tables inside each other
        return ""


def _link(tag: str, inside: str) -> str:
    words, address = _flat(inside), _HREF_RE.search(tag)
    return f"[{words}]({address[1].strip()})" if words and address else words


def _outdent(text: str) -> str:
    """Move HTML to the left. Without its tags, an indented line would turn into code."""
    lines, inside = [], False
    for line in text.split("\n"):
        inside = bool(line.strip()) and (inside or bool(_BLOCK_START_RE.match(line)))  # until an empty line
        lines.append(line.strip() if inside else line)
    return "\n".join(lines)


def _tidy(text: str, page: str) -> str:
    """Replace the HTML in a piece of Markdown that has no code blocks."""
    text = _outdent(text)
    text = _replace(text, _HIDDEN_RE, lambda _tag, _inside: "")
    text = _PICTURE_RE.sub("", text)
    text = _replace(text, _TABLE_RE, _table)
    text = _replace(text, _ANCHOR_RE, _link)
    text = _replace(text, _HEADING_RE, lambda tag, inside: f"\n\n{'#' * int(tag[2])} {_flat(inside)}\n\n")
    text = _replace(text, _BOLD_RE, lambda _tag, inside: f"**{inside.strip()}**" if inside.strip() else "")
    lines = []
    for line in text.split("\n"):
        plain = _INLINE_RE.sub("", _BLOCK_RE.sub("\n", line))
        if plain != line:  # indented for HTML, which would turn into code
            plain = "\n".join(part.strip() for part in plain.split("\n"))
        lines.append(_EMPTY_LINK_RE.sub("", plain).rstrip())
    return _LINK_RE.sub(lambda m: _absolute(m[1], page), "\n".join(lines))


def _flat(html: str) -> str:
    return re.sub(r"\s+", " ", _INLINE_RE.sub("", _BLOCK_RE.sub(" ", html))).strip()


def _absolute(link: str, page: str) -> str:
    """A link inside a model's page must not point into this app."""
    if re.match(r"[a-z][a-z0-9+.-]*:", link, re.IGNORECASE):
        return link
    return f"{page}{link}" if link.startswith("#") else urljoin(f"{page}/blob/main/", link)


def _summary(text: str, repo: str) -> str:
    """Find the first paragraph that tells what the model is."""
    names = [word for word in re.split(r"[-_.]", repo.rpartition("/")[2])[:3] if len(word) > 2]
    for paragraph in re.split(r"\n\s*\n", text):
        if re.match(r"\s*(?:#|>|[-*+] |\d+[.)] |\||`{3}|~{3}|<)", paragraph):
            continue
        words = _EMPHASIS_RE.sub("", _LINK_WORDS_RE.sub(r"\1", paragraph))
        words = re.sub(r"\s+", " ", words).strip()
        start = words[:200]
        if len(words) < 60 or not _SAYS_WHAT_IT_IS_RE.search(start) or _ABOUT_THE_FILES_RE.search(start):
            continue
        if not any(name.lower() in start.lower() for name in names):
            continue
        if len(words) <= _MAX_SUMMARY:
            return words
        end = max(words.rfind(mark, 60, _MAX_SUMMARY) for mark in (". ", "! ", "? "))
        return words[: end + 1] if end > 0 else words[:_MAX_SUMMARY].rpartition(" ")[0] + "…"
    return ""


def read_card(source: str, page: str) -> ModelCard:
    """Read a model's README. `page` is its address, so that short links keep working."""
    source = source.replace("\r\n", "\n").lstrip("\ufeff\n ")
    if source.startswith("---\n"):  # facts for computers
        source = re.sub(r"\A---\n.*?\n---\s*(?:\n|\Z)", "", source, count=1, flags=re.DOTALL)
    pieces: list[tuple[bool, list[str]]] = [(False, [])]
    fence = ""
    for line in source.split("\n"):
        mark = _FENCE_RE.match(line)
        if not fence and mark:
            fence = mark[1]
            pieces.append((True, [line]))
        elif fence:
            pieces[-1][1].append(line)
            if mark and mark[1].startswith(fence) and line.strip() == mark[1]:
                fence = ""
                pieces.append((False, []))
        else:
            pieces[-1][1].append(line)
    prose = "\n".join("\n".join(lines) for code, lines in pieces if not code)
    done = "\n".join("\n".join(lines) if code else _tidy("\n".join(lines), page) for code, lines in pieces)
    text = re.sub(r"\n{3,}", "\n\n", done).strip()
    return ModelCard(summary=_summary(text, page), text=text, had_pictures=bool(_PICTURE_RE.search(prose)))
