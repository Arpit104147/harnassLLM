"""Chats from 0.8.7 to 0.9.0 can hold an animation. The feature is gone, but what it said has to stay readable."""

from __future__ import annotations

import json
from pathlib import Path

from harnass.engine.old_animations import without_animations
from harnass.engine.prompt import PromptAssembler
from harnass.models import ChatMessage

OLD = {
    "title": "How a queue works", "shape": "row", "places": [{"name": "Line", "picture": "group"}], "things": [], "ready": 2,
    "steps": [
        {"title": "Ann comes", "say": "She stands at the end.", "changes": [], "put": {"a": {"kind": "box", "x": 12.5}}},
        {"title": "Ann goes", "say": "The first one leaves first.", "changes": []},
    ],
}  # fmt: skip
BLOCK = f"```animation\n{json.dumps(OLD)}\n```"
SAID = "[An animation was shown: How a queue works]\n1. Ann comes: She stands at the end.\n2. Ann goes: The first one leaves first."


def test_only_what_it_said_stays() -> None:
    assert without_animations(BLOCK) == SAID
    assert without_animations(f"Look:\n\n{BLOCK}\n\nAnd again:\n\n{BLOCK}\n\nDone.") == f"Look:\n\n{SAID}\n\nAnd again:\n\n{SAID}\n\nDone."
    for damaged in ('{"title": "x"', '{"title": "x"}', '{"title": "x", "steps": [1]}', '{"steps": []}'):
        assert without_animations(f"Before.\n```animation\n{damaged}\n```\nAfter.").replace("\n", "") in ("Before.After.", f"Before.```animation{damaged}```After.")
    plain = "Use `animation: spin 1s` in the CSS.\n```css\n.a { animation: spin }\n```"
    assert without_animations(plain) == plain


def test_a_model_never_gets_the_data() -> None:
    messages = [
        ChatMessage(role="user", content="animate a queue"), ChatMessage(role="assistant", content=BLOCK),
        ChatMessage(role="user", content="And a stack?"),
    ]  # fmt: skip
    sent = PromptAssembler.assemble(workspace_root=Path("/home/me"), active_messages=messages, chat_only=True).messages
    assert sent[2]["content"] == SAID
    assert "picture" not in json.dumps(sent)
