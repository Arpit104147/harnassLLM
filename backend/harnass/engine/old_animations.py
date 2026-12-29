"""Reads the animations in old chats.

From 0.8.7 to 0.9.0, the app could answer a question with an animation. It stands in the answer as JSON, with the place
of every box. A model needs none of that, only what the steps said.
"""

from __future__ import annotations

import json
import re

_BLOCK_RE = re.compile(r"```animation\n(\{.*?\})\n```", re.DOTALL)


def without_animations(text: str) -> str:
    """Put what an animation said in the place of its data. One that cannot be read is left out."""

    def said(found: re.Match[str]) -> str:
        try:
            old = json.loads(found[1])
            lines = [f"{n}. {step['title']}: {step['say']}" for n, step in enumerate(old["steps"], 1)]
            return "\n".join([f"[An animation was shown: {old['title']}]", *lines])
        except (ValueError, KeyError, TypeError):
            return ""

    return _BLOCK_RE.sub(said, text) if "```animation" in text else text
