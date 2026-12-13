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
    # Offline Slots 0+1+3 conservative char/3.7 ceiling must stay ultra-lean (<= 500 tokens)
    assert len(json.dumps(offline_tools, separators=(",", ":"))) <= 1450
    assert assembled.estimated_tokens <= 500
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
        web_enabled=False,
        graph_ready=False,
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


async def test_omits_graph_query_schema_when_unavailable_or_non_code(tmp_path: Path) -> None:
    from harnass.config import HarnessConfig, ProviderType
    from harnass.engine.loop import AgentLoop
    from harnass.models import LoadedModelInfo
    from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
    from harnass.storage import SessionStore, WorkspaceLayout

    full = PromptAssembler.assemble(workspace_root=tmp_path, active_messages=[], include_graph=True)
    no_graph = PromptAssembler.assemble(
        workspace_root=tmp_path, active_messages=[], include_graph=False
    )
    assert [t["function"]["name"] for t in no_graph.tools] == [
        "fs_read",
        "fs_edit",
        "fs_search",
        "exec_cmd",
    ]
    assert no_graph.estimated_tokens <= full.estimated_tokens - 60

    ws = tmp_path / "docs_only"
    ws.mkdir()
    (ws / "notes.md").write_text("# Docs\nNo code files here.\n", encoding="utf-8")
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".g")
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()

    class _ProbeAdapter(BaseProviderAdapter):
        def __init__(self) -> None:
            self.requests: list[ProviderRequest] = []

        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            self.requests.append(request)
            yield ProviderStreamChunk(content_delta="Checked docs.")

    adapter = _ProbeAdapter()
    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
        )
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)
        _ = [ev async for ev in loop.run_turn(session=sess, user_text="Summarize notes.md")]
        tool_names = [t["function"]["name"] for t in adapter.requests[0].tools]
        assert "graph_query" not in tool_names

        # Adding a code file makes graph_query schema available when auto_index_graph=True
        (ws / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
        _ = [ev async for ev in loop.run_turn(session=sess, user_text="Check app.py")]
        tool_names_code = [t["function"]["name"] for t in adapter.requests[1].tools]
        assert "graph_query" in tool_names_code
    finally:
        await store.close()
