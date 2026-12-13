"""Tests for Phase 4.4 zero-static-token `.md` skill registry and IntentSkillRouter."""

from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.loop import AgentLoop
from harnass.engine.skills import DEFAULT_SKILL_TEMPLATES, IntentSkillRouter, SkillRegistry
from harnass.models import LoadedModelInfo, ToolCall, ToolExecutionResult
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout


def test_seed_seven_skills_preserves_edits_and_overrides(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    layout = WorkspaceLayout(ws, tmp_path / ".global")
    layout.ensure_initialized()

    # Global custom skill + global override shadowed by workspace
    global_skills = layout.global_config_dir / "skills"
    global_skills.mkdir(parents=True, exist_ok=True)
    (global_skills / "deploy-check.md").write_text(
        "---\nname: deploy-check\ndescription: Global check\ntriggers: deploy, staging\n---\n1. Run smoke tests.\n",
        encoding="utf-8",
    )
    (global_skills / "repo-explore.md").write_text(
        "---\nname: repo-explore\ndescription: Global repo override\n---\nGlobal body\n",
        encoding="utf-8",
    )

    skills = SkillRegistry.load_all(layout)
    for name in DEFAULT_SKILL_TEMPLATES:
        assert name in skills
        assert (layout.skills_dir / f"{name}.md").exists()
    assert "deploy-check" in skills
    assert skills["deploy-check"].source == "global"
    # Seeded workspace skill takes precedence over global duplicate
    assert skills["repo-explore"].source == "workspace"

    # Existing edits on disk are NEVER overwritten by subsequent load_all calls
    edit_path = layout.skills_dir / "safe-edit.md"
    edit_path.write_text(
        edit_path.read_text(encoding="utf-8") + "5. Custom user team rule.\n",
        encoding="utf-8",
    )
    reloaded = SkillRegistry.load_all(layout)
    assert "Custom user team rule." in reloaded["safe-edit"].procedure

    with pytest.raises(ValueError, match="Invalid skill name"):
        SkillRegistry.save_skill(layout, "../evil", "bad")


def test_intent_skill_router_precedence_and_zero_static_bloat(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    layout = WorkspaceLayout(ws, tmp_path / ".global")
    skills = SkillRegistry.load_all(layout)
    SkillRegistry.save_skill(
        layout,
        "release-check",
        "---\nname: release-check\ndescription: Release steps\ntriggers: bump version, changelog\n---\n1. Check tag.\n",
        scope="global",
    )
    skills = SkillRegistry.load_all(layout)

    # Casual chat receives ZERO skill injection
    assert IntentSkillRouter.route(user_text="hello, how are you?", skills=skills) is None
    assert (
        IntentSkillRouter.route(user_text="Write a short poem about mountains", skills=skills)
        is None
    )

    # Priority order checks
    assert IntentSkillRouter.route(
        user_text="Refactor parser", skills=skills, forced_skill="repo-explore"
    ).skill.name == "repo-explore"  # type: ignore[union-attr]

    assert IntentSkillRouter.route(
        user_text="Fix parser", skills=skills, plan_mode=True
    ).skill.name == "plan-task"  # type: ignore[union-attr]

    assert IntentSkillRouter.route(
        user_text="Continue task", skills=skills, model_switched=True
    ).skill.name == "model-handoff"  # type: ignore[union-attr]

    assert IntentSkillRouter.route(
        user_text="What did we set earlier for port?", skills=skills, has_archives=True
    ).skill.name == "chat-recall"  # type: ignore[union-attr]

    assert IntentSkillRouter.route(
        user_text="Next step", skills=skills, recent_error=True
    ).skill.name == "debug-verify"  # type: ignore[union-attr]

    assert IntentSkillRouter.route(
        user_text="Search the web for latest pydantic flags", skills=skills, web_enabled=True
    ).skill.name == "web-research"  # type: ignore[union-attr]
    # Offline must NOT inject web-research
    assert IntentSkillRouter.route(
        user_text="Search the web for latest pydantic flags", skills=skills, web_enabled=False
    ) is None

    assert IntentSkillRouter.route(
        user_text="Make a plan to split db layer", skills=skills
    ).skill.name == "plan-task"  # type: ignore[union-attr]

    assert IntentSkillRouter.route(
        user_text="Refactor the token counter", skills=skills
    ).skill.name == "safe-edit"  # type: ignore[union-attr]

    assert IntentSkillRouter.route(
        user_text="Trace callers of handle_route", skills=skills
    ).skill.name == "repo-explore"  # type: ignore[union-attr]

    assert IntentSkillRouter.route(
        user_text="Please prepare changelog now", skills=skills
    ).skill.name == "release-check"  # type: ignore[union-attr]

    # Custom triggers must not be masked by broad edit verbs (`update`, `add`, `create`)
    assert IntentSkillRouter.route(
        user_text="Update the changelog before tagging", skills=skills
    ).skill.name == "release-check"  # type: ignore[union-attr]

    # Mixed-case manually written frontmatter name still resolves via forced_skill
    mixed_path = layout.skills_dir / "mixed-skill.md"
    mixed_path.write_text("---\nname: MixedSkill\ndescription: Case test\n---\n1. Run.\n", encoding="utf-8")
    mixed_skills = SkillRegistry.load_all(layout)
    routed_mixed = IntentSkillRouter.route(
        user_text="anything", skills=mixed_skills, forced_skill="mixedskill"
    )
    assert routed_mixed is not None and routed_mixed.skill.name == "MixedSkill"


async def test_skill_routed_turn_stays_kv_warm_across_steps_and_next_turn(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()

    class _TwoStepSkillAdapter(BaseProviderAdapter):
        def __init__(self) -> None:
            self.requests: list[ProviderRequest] = []
            self.step = 0

        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            self.requests.append(request)
            self.step += 1
            if self.step == 1:
                yield ProviderStreamChunk(
                    content_delta="",
                    tool_call_deltas=[
                        {"index": 0, "id": "r1", "function": {"name": "fs_read", "arguments": '{"path":"a.py"}'}}
                    ],
                )
            elif self.step == 2:
                yield ProviderStreamChunk(content_delta="1. Step one\n2. Step two")
            else:
                yield ProviderStreamChunk(content_delta="Confirmed cleanly.")

    adapter = _TwoStepSkillAdapter()
    try:
        sess = await store.create_session(
            workspace_root=ws,
            provider=ProviderType.LM_STUDIO,
            active_model_id="google/gemma-4-26b-a4b-qat",
        )
        loop = AgentLoop(
            config=cfg,
            layout=layout,
            store=store,
            adapter=adapter,
            tool_handlers={
                "fs_read": lambda tc: _ok_result(tc),  # type: ignore[arg-type, return-value]
            },
        )
        ev1 = [
            ev
            async for ev in loop.run_turn(
                session=sess, user_text="Break down the refactor", plan_mode=True
            )
        ]
        sess = await store.get_session(sess.id) or sess

        routed = [e for e in ev1 if e.type == "skill_routed"]
        assert len(routed) == 1 and routed[0].data["name"] == "plan-task"

        telem1 = [e.data for e in ev1 if e.type == "telemetry"]
        assert telem1[0]["kv_cache_status"] == "Cold"
        # Step 2 MUST stay KV Warm because skill_note stays stable on user message
        assert telem1[1]["kv_cache_status"] == "Warm"
        assert "[SKILL CHECKLIST: plan-task]" in adapter.requests[0].messages[1]["content"]
        assert "[SKILL CHECKLIST: plan-task]" in adapter.requests[1].messages[1]["content"]

        # Display history stored clean user content without skill checklist clutter
        all_msgs = await store.get_all_messages(sess.id)
        assert all_msgs[0].message.content == "Break down the refactor"

        # Turn 2 also stays KV Warm against Turn 1
        ev2 = [
            ev async for ev in loop.run_turn(session=sess, user_text="Looks good, go ahead")
        ]
        telem2 = next(e.data for e in ev2 if e.type == "telemetry")
        assert telem2["kv_cache_status"] == "Warm"

        # Turn 3 with same plan-task intent omits duplicate `[SKILL CHECKLIST: plan-task]`
        sess = await store.get_session(sess.id) or sess
        ev3 = [
            ev async for ev in loop.run_turn(session=sess, user_text="Update step 2 plan cleanly", plan_mode=True)
        ]
        assert not any(e.type == "skill_routed" for e in ev3)
        latest_user_payload = adapter.requests[-1].messages[-1]["content"]
        assert "[SKILL CHECKLIST: plan-task]" not in latest_user_payload
        assert next(e.data for e in ev3 if e.type == "telemetry")["kv_cache_status"] == "Warm"
    finally:
        await store.close()


async def _ok_result(tc: ToolCall) -> ToolExecutionResult:
    return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=True, output="1:a1| x = 1")


async def test_fastapi_skills_endpoints_and_plan_turn(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")

    class _Adapter(BaseProviderAdapter):
        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            yield ProviderStreamChunk(content_delta="Planned.")

    app = create_app(cfg, adapter_overrides={ProviderType.LM_STUDIO: _Adapter()})
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            listed = (await client.get("/skills")).json()
            assert {s["name"] for s in listed} >= set(DEFAULT_SKILL_TEMPLATES)

            put_ok = await client.put(
                "/skills/my-audit",
                json={"content": "---\nname: my-audit\ndescription: Custom\ntriggers: audit\n---\n1. Audit.", "scope": "workspace"},
            )
            assert put_ok.status_code == 200 and put_ok.json()["name"] == "my-audit"

            put_bad = await client.put(
                "/skills/..bad", json={"content": "x", "scope": "workspace"}
            )
            assert put_bad.status_code == 400

            sess = (
                await client.post(
                    "/sessions",
                    json={
                        "workspace_root": str(ws),
                        "provider": "lmstudio",
                        "active_model_id": "google/gemma-4-26b-a4b-qat",
                    },
                )
            ).json()
            async with client.stream(
                "POST",
                f"/sessions/{sess['id']}/chat",
                json={"message": "Build auth service", "plan_mode": True},
            ) as resp:
                raw = (await resp.aread()).decode("utf-8")
            assert "event: skill_routed" in raw
            assert "plan-task" in raw


def test_chat_only_skips_coding_skills_and_keeps_optional_web(tmp_path: Path) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    layout = WorkspaceLayout(ws, tmp_path / ".global")
    skills = SkillRegistry.load_all(layout)

    # Everyday phrases containing "write a", "fix", or "how does" stay skill-free in chat_only
    assert (
        IntentSkillRouter.route(
            user_text="Write a short thank-you note and fix the tone",
            skills=skills,
            chat_only=True,
        )
        is None
    )
    assert (
        IntentSkillRouter.route(
            user_text="How does photosynthesis work?",
            skills=skills,
            chat_only=True,
        )
        is None
    )
    routed_web = IntentSkillRouter.route(
        user_text="Search the web for Ubuntu 24.04 release notes",
        skills=skills,
        web_enabled=True,
        chat_only=True,
    )
    assert routed_web is not None and routed_web.skill.name == "web-research"
