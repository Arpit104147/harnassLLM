"""Targeted tests for harnassLLM v0.4.6 features."""

from __future__ import annotations

from pathlib import Path

from harnass.engine.titles import derive_session_title
from harnass.engine.prompt import PromptAssembler, scale_context_breakdown
from harnass.models import ChatMessage, ContextBreakdown


def test_derive_session_title_cleans_greetings_and_lead_ins() -> None:
    assert derive_session_title("hello there, can you please check my total ram capacity?") == "Check my total ram capacity"
    assert derive_session_title("Hi! help me to fix the login bug.") == "Fix the login bug"
    assert derive_session_title("hi") == "Hi"
    assert derive_session_title("/job build a markdown editor") == "Build a markdown editor"
    assert derive_session_title("   ") == "New Session"
    long = "Explain carefully how a self balancing binary search tree performs left and right rotations"
    short = derive_session_title(long)
    assert short.endswith("...")
    assert len(short) <= 48


def test_prompt_assembler_emits_context_breakdown(tmp_path: Path) -> None:
    assembled = PromptAssembler.assemble(
        workspace_root=tmp_path,
        active_messages=[
            ChatMessage(role="user", content="Explain AVL trees", skill_note="Use short examples."),
            ChatMessage(role="assistant", content="AVL trees keep left and right subtree heights balanced."),
        ],
        chat_only=False,
        project_notes="Always run pytest before finishing.",
    )
    b = assembled.breakdown
    assert b is not None
    assert b.system_tokens > 0
    assert b.tools_tokens > 0
    assert b.notes_tokens > 0
    assert b.skills_tokens > 0
    assert b.files_tokens == 0
    assert b.history_tokens > 0


def test_scale_context_breakdown_matches_exact_prompt_tokens() -> None:
    raw = ContextBreakdown(
        system_tokens=200,
        tools_tokens=300,
        notes_tokens=100,
        skills_tokens=50,
        files_tokens=150,
        history_tokens=200,
        free_tokens=0,
    )
    scaled = scale_context_breakdown(raw, prompt_tokens=1234, limit=4096)
    assert scaled is not None
    total = (
        scaled.system_tokens
        + scaled.tools_tokens
        + scaled.notes_tokens
        + scaled.skills_tokens
        + scaled.files_tokens
        + scaled.history_tokens
    )
    assert total == 1234
    assert scaled.free_tokens == 4096 - 1234

    over = scale_context_breakdown(raw, prompt_tokens=5000, limit=4096)
    assert over is not None and over.free_tokens == 0
