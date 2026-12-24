"""Compares papers: finds them, reads them, and puts what they say into one table."""

from __future__ import annotations

from typing import TYPE_CHECKING

from harnass.engine.research import Research

if TYPE_CHECKING:
    from harnass.engine.research_runner import ResearchRunner


async def compare(run: ResearchRunner) -> None:
    await run._find()


def result(research: Research) -> str:
    """Return the top of the report. Nothing lets the model write a short answer."""
    return ""
