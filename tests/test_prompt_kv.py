"""Tests for KV-stable prompt assembly, minimal token floor, and Web gating."""

import json
from pathlib import Path

from harnass.engine.constitution import CONSTITUTION
from harnass.engine.prompt import CHAT_SYSTEM_PROMPT, SYSTEM_PROMPT, PromptAssembler, estimate_tokens
from harnass.engine.tool_schemas import PARAMETERS, build_tool_schemas
from harnass.models import ChatMessage


def _names(tools: list[dict]) -> list[str]:
    return [t["function"]["name"] for t in tools]


def test_the_edit_tool_always_asks_for_the_old_text() -> None:
    """A 4B model got 2 of 8 edits right while it could leave old out, and 6 of 8 when it could not."""
    for many in (False, True):
        edit = next(t["function"] for t in build_tool_schemas(many_edits=many) if t["function"]["name"] == "edit")
        assert edit["parameters"]["required"] == ["path", "old", "new"]
        assert ("edits" in edit["parameters"]["properties"]) is many
    assert "edits" in PARAMETERS["edit"]  # so that it is read right, whoever sends it


def test_the_prompt_stays_small(tmp_path: Path) -> None:
    """Each word here is read again in every new session, on a laptop that reads 50 tokens a second.

    The limits fit the wording that did well with a real model. Make it longer only when a run
    of the live tasks shows that answers get better.
    """
    assert len(SYSTEM_PROMPT.removeprefix(CONSTITUTION).split()) <= 30
    tools = build_tool_schemas()
    assert _names(tools) == ["read", "edit", "search", "run"]
    assert _names(build_tool_schemas(web_enabled=True, has_map=True)) == [*_names(tools), "map", "web"]
    assert _names(build_tool_schemas(has_map=True, explore_enabled=True)) == [*_names(tools), "map", "explore"]
    assert _names(build_tool_schemas(web_enabled=True, chat_only=True)) == ["web"]

    def size(value: object) -> int:
        return len(json.dumps(value, separators=(",", ":")))

    assert size(tools) <= 960
    assert size(build_tool_schemas(has_map=True)) - size(tools) <= 200
    assert size(build_tool_schemas(explore_enabled=True)) - size(tools) <= 270

    last_prompt = tmp_path / "last_prompt.json"
    assembled = PromptAssembler.assemble(
        workspace_root=tmp_path,
        active_messages=[],
        last_prompt_path=last_prompt,
    )
    assert assembled.estimated_tokens <= 400 + estimate_tokens(CONSTITUTION)
    assert last_prompt.exists()
    raw_dumped = last_prompt.read_text(encoding="utf-8")
    assert "\n" not in raw_dumped  # Compact single-line serialization avoids disk bloat
    dumped = json.loads(raw_dumped)
    assert dumped["static_prefix_hash"] == assembled.static_prefix_hash

    # Re-assembling the identical payload skips redundant disk rewrites
    mtime_ns_1 = last_prompt.stat().st_mtime_ns
    PromptAssembler.assemble(
        workspace_root=tmp_path,
        active_messages=[],
        last_prompt_path=last_prompt,
    )
    assert last_prompt.stat().st_mtime_ns == mtime_ns_1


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
        has_map=True,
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
        has_map=True,
    )
    assert chat_prompt.estimated_tokens <= 60 + estimate_tokens(CONSTITUTION)
    assert chat_prompt.estimated_tokens < agent_prompt.estimated_tokens - 200
    assert chat_prompt.static_prefix_hash != agent_prompt.static_prefix_hash


def test_per_project_rules_and_brief_isolated_and_kv_stable(tmp_path: Path) -> None:
    from harnass.storage import WorkspaceLayout

    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    proj_a.mkdir()
    proj_b.mkdir()
    gcfg = tmp_path / ".global"

    lay_a = WorkspaceLayout(proj_a, gcfg)
    lay_b = WorkspaceLayout(proj_b, gcfg)

    lay_a.write_project_prompts(
        project_rules="Always run pytest after edits.",
        project_brief="Mini ecommerce API; keep diffs small.",
    )
    lay_b.write_project_prompts(
        project_rules="Never mutate migrations/.",
        project_brief="Analytics pipeline.",
    )

    assert lay_a.read_project_prompts() == (
        "Always run pytest after edits.",
        "Mini ecommerce API; keep diffs small.",
    )
    assert lay_b.read_project_prompts() == (
        "Never mutate migrations/.",
        "Analytics pipeline.",
    )

    rules_a, brief_a = lay_a.read_project_prompts()
    m1 = ChatMessage(role="user", content="Check pricing.py")
    p_agent = PromptAssembler.assemble(
        workspace_root=proj_a,
        active_messages=[m1],
        project_rules=rules_a,
        project_brief=brief_a,
    )
    header = p_agent.messages[0]["content"]
    assert "[PROJECT BRIEF]\nMini ecommerce API; keep diffs small." in header
    assert "[PROJECT RULES — MUST FOLLOW]\nAlways run pytest after edits." in header

    # KV prefix stays byte-identical on next turn while rules/brief stay fixed
    post_t1 = [*p_agent.messages, {"role": "assistant", "content": "Checked pricing.py"}]
    cached_hash = p_agent.hash_prefix(post_t1, p_agent.tools)
    p_turn2 = PromptAssembler.assemble(
        workspace_root=proj_a,
        active_messages=[m1, ChatMessage(role="assistant", content="Checked pricing.py"), ChatMessage(role="user", content="Fix it")],
        project_rules=rules_a,
        project_brief=brief_a,
        previous_prefix_len=len(post_t1),
    )
    assert p_turn2.kv_hit_check_hash == cached_hash

    # Chat-only mode stays clean and excludes project prompts
    p_chat = PromptAssembler.assemble(
        workspace_root=proj_a,
        active_messages=[m1],
        chat_only=True,
        project_rules=rules_a,
        project_brief=brief_a,
    )
    assert len(p_chat.messages) == 2
    assert "PROJECT RULES" not in json.dumps(p_chat.messages)
