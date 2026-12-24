"""Scientific papers from free services: what they are about, and their whole text where it is free."""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel, Field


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


class Papers:
    async def search(self, words: str, count: int = 8) -> list[Paper]:
        return []

    async def read(self, paper: Paper) -> list[tuple[str, str]]:
        return []
