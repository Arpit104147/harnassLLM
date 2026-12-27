"""A model that answers the small jobs of any animation, for tests and the demo app."""

from __future__ import annotations

import json

from tests.fakes.animation_demo import animation_answer
from tests.fakes.animation_kinds_demo import ANSWERS


# How each question about a kind of picture begins its second part
_ASKED = {
    "as a timeline": "timeline", "side by side": "comparison", "line by line, in": "calculation", "numbers as bars": "bars",
    "one part gives": "flow", "points around it": "parts", "layers, from the top": "layers", "as a tree of": "tree",
    "as a curve with": "curve", "Go through a short program": "code",
}  # fmt: skip


def answer(asked: str) -> str | None:
    """Return what a careful model says to a job of an animation, or nothing if it is something else."""
    if "Which picture shows it best?" in asked:
        return json.dumps({"kind": "places"})
    if "Somebody wants to understand" in asked:
        kind = next((k for words, k in _ASKED.items() if words in asked), "")
        return json.dumps(ANSWERS[kind][1]) if kind else animation_answer(asked.splitlines()[0])
    return None
