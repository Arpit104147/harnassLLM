"""How every research ends: what is still open, and what to ask next. No model is asked."""

from __future__ import annotations

from harnass.engine import research_checks as checks
from harnass.engine.research import CITE_RE, Research


def still_open(research: Research) -> list[str]:
    """Return what is open beyond the parts that were not found, which the report lists by themselves."""
    said = [f"{gap.text} [{gap.source}]" for gap in research.gaps]
    if research.answer.startswith("**Not settled."):
        said.append("Which result is right: the ways did not agree.")
    return said


def next_questions(research: Research) -> list[str]:
    """Return up to 3 questions to go on with. Each can be understood without the report."""
    asked = []
    ideas = [p for p in research.parts if p.kind == "idea" and p.status == "done" and p.result != "Already done"]
    if ideas:
        asked.append(f"What speaks against this idea: {ideas[0].question.rstrip('.?!')}?")
    elif research.aim != "discover" and any(p.status == "done" for p in research.parts):
        first = next(iter(checks.sentences(_plain(research.answer))), "").rstrip(".?!:")
        if first:
            about = f"{research.question.rstrip('.?!')}: {first}" if research.aim == "solve" else first
            asked.append(f"What speaks against this: {about[:300]}?")
    asked += [p.question for p in research.parts if p.status == "not_found" and p.kind == "look_up"][:1]
    asked += [f"What is known about this open point: {g.text.rstrip('.?!')}?" for g in research.gaps]
    return asked[:3]


def _plain(text: str) -> str:
    return " ".join(CITE_RE.sub("", text).replace("*", "").replace("`", "").split()).removeprefix("Result: ")
