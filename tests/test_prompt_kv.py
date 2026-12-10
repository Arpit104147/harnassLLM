"""Tests for KV-stable prompt assembly, minimal token floor, and Web gating."""

import json
from pathlib import Path

from harnass.engine.prompt import (
    CHAT_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    PromptAssembler,
    build_tool_schemas,
)
from harnass.models import ChatMessage


def test_minimal_offline_preprompt_budget(tmp_path: Path) -> None:
    assert len(SYSTEM_PROMPT.split()) <= 60
    offline_tools = build_tool_schemas(web_enabled=False)
    online_tools = build_tool_schemas(web_enabled=True)
    assert [t["function"]["name"] for t in offline_tools] == [
        "fs_read",
        "fs_edit",
        "fs_search",
        "exec_cmd",
        "graph_query",
    ]
    assert len(online_tools) == 6
    assert online_tools[-1]["function"]["name"] == "web"

    last_prompt = tmp_path / "last_prompt.json"
    assembled = PromptAssembler.assemble(
        workspace_root=tmp_path,
        active_messages=[],
        web_enabled=False,
        graph_ready=False,
        last_prompt_path=last_prompt,
    )
    # Offline Slots 0+1+3 conservative char/3.7 ceiling must stay ultra-lean (<= 520 tokens)
    assert len(json.dumps(offline_tools, separators=(",", ":"))) <= 1450
    assert assembled.estimated_tokens <= 520
    assert last_prompt.exists()
    dumped = json.loads(last_prompt.read_text(encoding="utf-8"))
    assert dumped["static_prefix_hash"] == assembled.static_prefix_hash


def test_kv_prefix_stays_byte_identical_across_turns(tmp_path: Path) -> None:
    m1 = ChatMessage(role="user", content="Read app.py")
    m2 = ChatMessage(role="assistant", content="Reading now")
    m3 = ChatMessage(role="user", content="Now fix line 10")

    turn1 = PromptAssembler.assemble(
        workspace_root=tmp_path,
        active_messages=[m1],
        web_enabled=False,
    )
    # Simulate assistant reply appended at end of turn 1
    post_turn1_msgs = [*turn1.messages, {"role": "assistant", "content": m2.content}]
    cached_hash = turn1.hash_prefix(post_turn1_msgs, turn1.tools)
    cached_len = len(post_turn1_msgs)

    # Turn 2 appends user message AND injects an ephemeral skill note into ONLY the newest turn
    turn2 = PromptAssembler.assemble(
        workspace_root=tmp_path,
        active_messages=[m1, m2, m3],
        web_enabled=False,
        injected_skill_note="[Skill: safe-edit]\n1. Read first.",
        previous_prefix_len=cached_len,
    )
    assert turn2.kv_hit_check_hash == cached_hash
    assert turn2.static_prefix_hash == turn1.static_prefix_hash

    # Toggling Web ON alters Slot 1 tool schemas -> invalidates KV prefix cleanly
    turn2_web = PromptAssembler.assemble(
        workspace_root=tmp_path,
        active_messages=[m1, m2, m3],
        web_enabled=True,
        previous_prefix_len=cached_len,
    )
    assert turn2_web.kv_hit_check_hash != cached_hash
    assert turn2_web.static_prefix_hash != turn1.static_prefix_hash


def test_chat_only_prompt_omits_coding_tools_and_cwd_header(tmp_path: Path) -> None:
    assert build_tool_schemas(web_enabled=False, chat_only=True) == []
    web_only_tools = build_tool_schemas(web_enabled=True, chat_only=True)
    assert [t["function"]["name"] for t in web_only_tools] == ["web"]

    m1 = ChatMessage(role="user", content="Explain Python closures simply.")
    chat_prompt = PromptAssembler.assemble(
        workspace_root=tmp_path,
        active_messages=[m1],
        web_enabled=False,
        chat_only=True,
        graph_ready=True,
    )
    assert chat_prompt.tools == []
    assert chat_prompt.messages == [
        {"role": "system", "content": CHAT_SYSTEM_PROMPT},
        {"role": "user", "content": "Explain Python closures simply."},
    ]
    agent_prompt = PromptAssembler.assemble(
        workspace_root=tmp_path,
        active_messages=[m1],
        web_enabled=False,
        chat_only=False,
        graph_ready=True,
    )
    assert chat_prompt.estimated_tokens <= 60
    assert chat_prompt.estimated_tokens < agent_prompt.estimated_tokens - 300
    assert chat_prompt.static_prefix_hash != agent_prompt.static_prefix_hash
