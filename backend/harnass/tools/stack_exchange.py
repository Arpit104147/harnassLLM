"""Reads a question of Stack Overflow or one of its sister sites, with its best answers.

The pages themselves refuse every program (403), so the official interface of the sites is asked.
It needs no key, and gives 300 questions a day.
"""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from urllib.parse import urlencode, urlsplit

from pydantic import BaseModel, Field

_SITE = re.compile(
    r"^(?:www\.)?((?:[a-z]{2}\.)?stackoverflow\.com|superuser\.com|serverfault\.com|askubuntu\.com|"
    r"mathoverflow\.net|(?:[a-z\-]+\.){1,2}stackexchange\.com)$"
)
_QUESTION = re.compile(r"^/(?:questions|q)/(\d+)(?:/|$)")
# Asks for the texts, votes and dates of a question and its answers, and nothing about people.
# Such a filter was made once at /2.3/filters/create and never changes
_FILTER = "!T.hvPg9Md)Vxpu-n*UG7mVvKL(YV2q"
_MOST_ANSWERS = 4


class _Answer(BaseModel):
    body: str
    score: int = 0
    is_accepted: bool = False
    last_activity_date: int = 0


class _Question(_Answer):
    title: str
    answers: list[_Answer] = Field(default_factory=list)


class _Reply(BaseModel):
    items: list[_Question] = Field(default_factory=list)


def api_address(url: str) -> str | None:
    """Return where the interface has the question of a page, or None if the page is not a question."""
    parts = urlsplit(url)
    site, asked = _SITE.match((parts.hostname or "").lower()), _QUESTION.match(parts.path)
    if not site or not asked:
        return None
    return f"https://api.stackexchange.com/2.3/questions/{asked[1]}?{urlencode({'site': site[1], 'filter': _FILTER})}"


def read_question(raw: str) -> tuple[str, str]:
    """Return a question with its best answers as Markdown, and the day of the newest of them.

    Raises a ValueError if it is no question.
    """
    from markdownify import markdownify

    items = _Reply.model_validate_json(raw).items
    if not items:
        raise ValueError("There is no such question.")
    question = items[0]
    best = sorted(question.answers, key=lambda a: (not a.is_accepted, -a.score))[:_MOST_ANSWERS]
    blocks = [f"# {html.unescape(question.title)}", markdownify(question.body, heading_style="ATX")]
    for answer in best:
        kind = "Accepted answer" if answer.is_accepted else "Answer"
        blocks += [
            f"## {kind}, {answer.score} votes, {_day(answer.last_activity_date)}",
            markdownify(answer.body, heading_style="ATX"),
        ]
    if not best:
        blocks.append("## No answer yet")
    newest = max((a.last_activity_date for a in best), default=question.last_activity_date)
    return "\n\n".join(b.strip() for b in blocks), _day(newest)


def _day(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, UTC).date().isoformat()
