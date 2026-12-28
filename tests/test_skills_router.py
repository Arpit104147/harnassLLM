"""Tests for skills: choosing the right one, reading files from others, and changing them."""

import json
import re
import time
from pathlib import Path

import httpx
import pytest

from evals import no_changes
from evals.skill_messages import BY_HAND, COVERAGE
from evals.tuning import benchmark_skill_router
from harnass.config import HarnessConfig, ProviderType
from harnass.engine.loop import AgentLoop
from harnass.engine.skill_choice import asks_for_change, choose_skill, choose_skills
from harnass.engine.skill_router import Situation, _read, rank_skills
from harnass.engine.skills import (
    RoutedSkill,
    SkillError,
    SkillRegistry,
    builtin_skills,
    example_messages,
    parse_skill,
)
from harnass.models import LoadedModelInfo, StepRecord, ToolCall, ToolExecutionResult
from harnass.providers import ProviderError
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout


@pytest.fixture
def layout(tmp_path: Path) -> WorkspaceLayout:
    """An empty project with its own settings folder."""
    found = WorkspaceLayout(tmp_path / "project", tmp_path / "global")
    found.workspace_root.mkdir()
    found.ensure_initialized()
    return found


def _chosen(text: str, **now: bool) -> str:
    routed = choose_skill(text, builtin_skills(), Situation(**now))
    return routed.skill.name if routed else ""


# ---------------------------------------------------------------- built-in skills


def test_built_in_skills_are_short_and_follow_the_open_format() -> None:
    assert len(builtin_skills()) >= 35
    for name, skill in builtin_skills().items():
        assert Path(skill.path).parent.name == name
        assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) and len(name) <= 64
        assert 20 <= len(skill.description) <= 200
        assert skill.group != "Your own"
        assert len(skill.examples) >= 5 or name == "model-handoff"  # that one is not chosen by words
        # show-it teaches a small format, with one example for each kind of picture
        assert skill.tokens <= (300 if name == "show-it" else 115), f"{name} costs {skill.tokens} tokens"


def test_projects_stay_clean_and_old_copies_are_ignored(layout: WorkspaceLayout) -> None:
    SkillRegistry.load_all(layout)
    assert list(layout.skills_dir.iterdir()) == []  # nothing is copied into the project
    # Written by an earlier version of the app and never changed by the user
    old = """---
name: chat-recall
description: Search archived chunks on disk and read tight slices.
---
1. Match chunk topics in `[COMPRESSED HISTORY MANIFEST]`.
2. Grep archive dir with `fs_search`, then `fs_read` a 40-60L slice (never whole chunks).
"""
    (layout.skills_dir / "chat-recall.md").write_text(old, encoding="utf-8")
    assert SkillRegistry.load_all(layout)["chat-recall"].source == "builtin"
    (layout.skills_dir / "chat-recall.md").write_text(old + "3. My own rule.\n", encoding="utf-8")
    changed = SkillRegistry.load_all(layout)["chat-recall"]
    assert changed.source == "workspace" and "My own rule" in changed.procedure
    assert changed.mode == "code" and changed.examples  # still fits the same messages


# ---------------------------------------------------------------- choosing


def test_most_messages_get_the_right_skill() -> None:
    report = benchmark_skill_router()
    wrong = [f"{m.message[:60]!r}: {m.chosen or 'none'}, not {m.right}" for m in report.mismatches]
    assert report.accuracy >= 0.95, wrong
    assert report.accuracy_by_model >= 0.9, wrong
    assert report.accuracy_coverage >= 0.95, wrong
    assert report.accuracy_everyday == 1, wrong
    assert report.accuracy_left_out >= 0.78
    # Completely right: every skill that is needed, and none that is not
    assert report.accuracy_several >= 0.95
    assert report.accuracy_new >= 0.9
    assert report.avg_routed_skill_tokens <= 100


@pytest.mark.parametrize("topic", COVERAGE)
def test_everything_a_developer_does_is_covered(topic: str) -> None:
    got = {case.text: _chosen(case.text) for case in COVERAGE[topic]}
    assert any(got[case.text] in case.right for case in COVERAGE[topic]), got


@pytest.mark.parametrize(
    "text",
    [
        "Update compute_tax in billing.py to apply 0.15 rate and verify syntax.",
        "fix the findings from the code review",
        "edit the login check and look over the other routes",
        "change the plan limits for free users, then check the diff",
        "please correct the total in cart.py and double check the callers",
    ],
)
def test_who_asks_for_an_edit_gets_no_skill_that_only_looks(text: str) -> None:
    """`review-changes` ends with "Change nothing", and small models obey."""
    assert _chosen(text) not in ("repo-explore", "plan-task", "review-changes")


def test_every_example_gets_its_own_skill() -> None:
    """A wrong choice can be put right for good with one more line in the examples."""
    for name, found in example_messages().items():
        chat = name != "-" and builtin_skills()[name].mode == "chat"
        for text in found.messages:
            now = Situation(chat_only=chat, web_enabled=name == "web-research", has_archives=name == "chat-recall")
            got = [r.skill.name for r in choose_skills(text, builtin_skills(), now)]
            assert not got if name == "-" else name in got, text


@pytest.mark.parametrize("case", [c for c in BY_HAND if c.right == ("",)], ids=lambda c: c.text)
def test_small_talk_and_general_questions_cost_nothing(case) -> None:
    assert _chosen(case.text, chat_only=case.chat) == ""


@pytest.mark.parametrize(
    ("text", "now", "expected"),
    [
        # Typos
        ("reveiw my chagnes", {}, "review-changes"),
        ("teh app is realy slwo", {}, "faster"),
        ("wirte tests for the parser", {}, "write-tests"),
        ("undo teh last chagne", {}, "undo-change"),
        # A word that only looks like a trigger with a typo is left alone
        ("put the text in the last form", {}, "interface|build-feature"),
        # "Change nothing" wins over everything that edits
        ("fix the login bug? no, only explain it, dont change anything", {}, "repo-explore"),
        ("review the parser without changing it", {}, "review-changes"),
        # Pasted output shows what is wrong, but its words are not the request
        ("why?\n```\nTypeError: x is undefined\n    at deploy (docker.js:4)\n```", {}, "debug-verify"),
        ("2026-01-01 10:00:00 ERROR database query slow, review schema\nwhat is this", {}, "repo-explore|"),
        # Knowledge from outside the message
        ("search the web for the newest react", {}, "dependencies|"),
        ("search the web for the newest react", {"web_enabled": True}, "web-research"),
        # Long messages: the wish is only in one part of them
        (
            "hi, i am a student and tomorrow is the deadline for my project about bees. my friend and i "
            "worked on the same page, and git shows a merge conflict in index.html. can you help me?",
            {},
            "merge-conflict",
        ),
        ("what does utils/retry.py do", {}, "repo-explore"),
        ("add login, fix the header and write tests", {}, "many-tasks"),
        ("tee minulle jokin pieni sellainen", {}, ""),  # a language it does not know
        ("bhai ye code samjhao", {}, "repo-explore"),  # one it knows a little of
        # Nothing but pasted output, which says enough
        ("npm ERR! code ERESOLVE\nnpm ERR! unable to resolve dependency tree", {}, "fix-build"),
        # Lists that are no tasks, and a "first" that is no first step
        ("what does this do?\n- name: Checkout\n- run: npm ci\n- run: npm test", {}, "repo-explore"),
        ("put this folder under git and make a first commit", {}, "commit-and-release"),
        # One vague word is no reason for a skill that changes files
        ("help", {}, ""),
        ("why?", {}, ""),
        ("make the timeout configurable", {}, "build-feature"),
        ("Quick followup check", {}, "review-changes|"),
        ("what is a docker volume", {}, ""),
        ("what port did we pick earlier?", {}, ""),
        ("what port did we pick earlier?", {"has_archives": True}, "chat-recall"),
        ("go on with the parser", {"model_switched": True}, "model-handoff"),
        ("add teams", {"plan_mode": True}, "plan-task"),
        ("the second option", {"recent_error": True}, "debug-verify"),
        ("thanks!", {"recent_error": True}, ""),
        # Skills for coding stay out of Chat, and the other way round
        ("fix the error in my essay", {"chat_only": True}, "rewrite"),
        ("fix the crash in auth.py", {"chat_only": True}, ""),
        ("summarize this", {}, ""),
        ("summarize this", {"chat_only": True}, "summarize"),
    ],
)
def test_edge_cases(text: str, now: dict[str, bool], expected: str) -> None:
    assert _chosen(text, **now) in expected.split("|")


@pytest.mark.parametrize(
    "text",
    [
        "give me 3 ideas for dinner",
        "make a playlist for my run",
        "plan a trip to goa for 3 days",
        "how many tests are in the ashes",
        "tell me a fact about space",
        "give example",
    ],
)
def test_an_everyday_word_is_no_reason_for_a_chat_skill(text: str) -> None:
    """A wrong skill makes the model answer something else than what was asked."""
    for web in (False, True):
        assert _chosen(text, chat_only=True, web_enabled=web, has_archives=True) == ""


def test_only_built_in_chat_skills_wait_for_a_clear_request(layout: WorkspaceLayout) -> None:
    _write(layout.skills_dir / "dinner.md", "---\ntriggers: dinner\nmetadata:\n  mode: chat\n---\nBe kind.")
    skills = SkillRegistry.load_all(layout)
    chat = Situation(chat_only=True)
    assert choose_skill("give me 3 ideas for dinner", skills, chat).skill.name == "dinner"
    assert choose_skill("give me 3 ideas for dinner", skills, chat, wanted="summarize").skill.name == "summarize"


def test_the_user_has_the_last_word() -> None:
    skills = builtin_skills()
    assert choose_skill("hi", skills, Situation(), "faster").skill.name == "faster"
    assert choose_skill("fix this error", skills, Situation(), "none") is None


@pytest.mark.parametrize(
    ("off", "text", "now"),
    [
        # Not even the second best, which would be a wrong one
        ("debug-verify", "there is an error", {}),
        ("write-tests", "write tests for the cart", {}),
        ("merge-conflict", "resolve the merge conflicts", {}),
        ("faster", "speed up the import script", {}),
        # Skills that are not chosen by the message
        ("debug-verify", "the second option", {"recent_error": True}),
        ("model-handoff", "ok go on", {"model_switched": True}),
    ],
)
def test_a_skill_that_is_switched_off_is_not_used(
    layout: WorkspaceLayout, off: str, text: str, now: dict[str, bool]
) -> None:
    assert choose_skill(text, SkillRegistry.load_all(layout), Situation(**now)).skill.name == off
    assert choose_skill(text, SkillRegistry.load_all(layout, [off]), Situation(**now)) is None


def test_long_pasted_text_is_not_read_word_by_word() -> None:
    """The app reads the message while it is typed, so this has to be quick."""
    message = _read("fix this please " + "Lorem ipsum, dolor; sit amet. " * 8_000 + " it crashes at the end", [])
    assert message.words[:2] == ["fix", "this"] and message.words[-1] == "end"
    assert len(message.words) <= 111 and sum(map(len, message.clauses)) <= 111


# ---------------------------------------------------------------- the user's own skills


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_reads_skills_made_for_other_tools(layout: WorkspaceLayout) -> None:
    root = layout.workspace_root
    _write(
        root / ".claude" / "skills" / "pdf-forms" / "SKILL.md",
        "---\nname: pdf-forms\ndescription: Fill in PDF forms: use when a user has a form to fill.\n"
        "license: MIT\nallowed-tools: Read Bash\n---\nUse the pdf tool.\n",
    )
    _write(root / ".agents" / "skills" / "deploy-shop" / "SKILL.md", "---\ntriggers: shop\n---\nRun make ship.\n")
    _write(layout.skills_dir / "names.md", "Name routes in plural.")
    _write(layout.skills_dir / "broken.md", "---\nname: [oops\n---\nStill here.")
    skills = SkillRegistry.load_all(layout)
    pdf = skills["pdf-forms"]
    # The colon makes this header invalid YAML, which is a common mistake
    assert pdf.description == "Fill in PDF forms: use when a user has a form to fill."
    assert (pdf.procedure, pdf.source, pdf.read_only) == ("Use the pdf tool.", "workspace", True)
    assert skills["deploy-shop"].triggers == ["shop"]
    assert skills["names"].procedure == "Name routes in plural."
    assert skills["broken"].procedure == "Still here."
    with pytest.raises(SkillError, match="Only your own"):
        SkillRegistry.delete_skill(layout, "pdf-forms")


def test_the_users_own_skills_come_first(layout: WorkspaceLayout) -> None:
    _write(layout.skills_dir / "routes.md", "---\ntriggers: endpoint, route\n---\nPlural names.")
    _write(
        layout.skills_dir / "invoices" / "SKILL.md",
        "---\nname: invoices\ndescription: How invoice numbers and taxes work in this shop.\n---\nAsk the ledger.",
    )
    skills = SkillRegistry.load_all(layout)
    assert choose_skill("add an endpoint for orders", skills, Situation()).skill.name == "routes"
    assert choose_skill("the taxes on invoices look odd", skills, Situation()).skill.name == "invoices"
    ranked = [m.skill.name for m in rank_skills("add an endpoint for orders", skills.values(), Situation())]
    assert ranked[:2] == ["routes", "build-feature"]


def test_an_own_version_is_found_for_the_same_messages(layout: WorkspaceLayout) -> None:
    text = "how does data get from the form into the database"
    before = choose_skill(text, SkillRegistry.load_all(layout), Situation()).skill.name
    SkillRegistry.save_skill(layout, "database", "Ask the admin.", description="Change a table or a query")
    skills = SkillRegistry.load_all(layout)
    assert choose_skill(text, skills, Situation()).skill.name == before != "database"
    routed = choose_skill("add a column for the phone number to users", skills, Situation())
    assert routed.skill.procedure == "Ask the admin."


def test_an_own_skill_for_chat_does_not_disturb_code(layout: WorkspaceLayout) -> None:
    _write(layout.skills_dir / "letters.md", "---\ntriggers: report\nmetadata:\n  mode: chat\n---\nBe kind.")
    skills = SkillRegistry.load_all(layout)
    text = "the report page crashes when i open it"
    assert choose_skill(text, skills, Situation()).skill.name == "debug-verify"
    assert choose_skill(text, skills, Situation(chat_only=True)).skill.name == "letters"


@pytest.mark.parametrize(
    "header", ["triggers: 404", "triggers: yes", "metadata:\n  triggers: 5", "updated: 2024-13-45", "a: " + "[" * 3_000]
)
def test_one_odd_file_does_not_stop_the_others(layout: WorkspaceLayout, header: str) -> None:
    _write(layout.skills_dir / "odd.md", f"---\n{header}\n---\nStill here.")
    skills = SkillRegistry.load_all(layout)
    assert skills["odd"].procedure == "Still here." and len(skills) > 35
    if header.startswith("triggers"):
        assert choose_skill(f"what about {header.split()[1]} then", skills, Situation()).skill.name == "odd"


def test_a_readme_between_the_skills_is_no_skill(layout: WorkspaceLayout) -> None:
    for folder in (layout.skills_dir, layout.workspace_root / ".claude" / "skills"):
        _write(folder / "README.md", "How to add a skill.")
    _write(layout.workspace_root / ".claude" / "skills" / "notes.md", "No skill of the open format.")
    skills = SkillRegistry.load_all(layout)
    assert "readme" not in skills and "notes" not in skills
    assert choose_skill("write a readme", skills, Situation()).skill.name == "write-docs"


def test_a_skill_with_an_odd_name_can_be_used_and_deleted(layout: WorkspaceLayout) -> None:
    _write(layout.skills_dir / "x.md", "---\nname: Our API / v2!\n---\nPlural names.")
    _write(layout.skills_dir / "none.md", "A trap.")
    skills = SkillRegistry.load_all(layout)
    assert skills["our-api-v2"].procedure == "Plural names."
    assert choose_skill("fix this error", skills, Situation(), "none") is None  # "none" means no skill
    SkillRegistry.delete_skill(layout, "our-api-v2")
    assert [p.name for p in layout.skills_dir.iterdir()] == ["none.md"]


def test_long_skills_are_cut_with_a_pointer_to_the_rest(tmp_path: Path) -> None:
    text = "\n".join(f"{i}. A rule with quite a few words in it." for i in range(200))
    skill = parse_skill(text, fallback_name="long", path=tmp_path / "long.md", source="global")
    block = RoutedSkill(skill=skill, reason="").injected_block
    assert skill.tokens < 420
    assert block.startswith("[SKILL: long] (only advice, skip what does not fit)\n0. A rule") and block.endswith(f"[The rest is in {tmp_path}/long.md. Read it if you need it.]")


def test_save_import_and_delete(layout: WorkspaceLayout, tmp_path: Path) -> None:
    standard = builtin_skills()["faster"]
    saved = SkillRegistry.save_skill(
        layout, "Faster", "Use the profiler.", description="Speed: ours", triggers=["slow!", "zu langsam"]
    )
    assert Path(saved.path) == layout.skills_dir / "faster" / "SKILL.md"
    copy = SkillRegistry.load_all(layout)["faster"]
    assert (copy.procedure, copy.description) == ("Use the profiler.", "Speed: ours")
    assert copy.triggers == ["slow!", "zu langsam"]
    assert (copy.group, copy.changes) == (standard.group, standard.changes)
    SkillRegistry.delete_skill(layout, "faster")
    assert SkillRegistry.load_all(layout)["faster"].source == "builtin"  # the standard one is back

    _write(tmp_path / "from" / "SKILL.md", "---\nname: charts\n---\nSee colors.md")
    _write(tmp_path / "from" / "more" / "colors.md", "blue")
    (tmp_path / "from" / "link").symlink_to("/etc/passwd")
    imported = SkillRegistry.import_skill(layout, tmp_path / "from")
    folder = Path(imported.path).parent
    assert folder == layout.global_config_dir / "skills" / "charts"
    assert sorted(p.name for p in folder.rglob("*")) == ["SKILL.md", "colors.md", "more"]
    with pytest.raises(SkillError, match="already have"):
        SkillRegistry.import_skill(layout, tmp_path / "from")
    # Many skills are git downloads, and people also give the path of the file itself
    _write(tmp_path / "pdf" / "SKILL.md", "---\nname: pdf\n---\nRun scripts/fill.sh")
    _write(tmp_path / "pdf" / "scripts" / "fill.sh", "#!/bin/sh\n")
    (tmp_path / "pdf" / "scripts" / "fill.sh").chmod(0o755)
    for number in range(80):
        _write(tmp_path / "pdf" / ".git" / "objects" / str(number), "x")
    pdf = SkillRegistry.import_skill(layout, tmp_path / "pdf" / "SKILL.md")
    folder = Path(pdf.path).parent
    pdf = SkillRegistry.load_all(layout)["pdf"]
    # The model has to know where "scripts/fill.sh" is
    assert RoutedSkill(skill=pdf, reason="").injected_block.endswith(f"[Its files are in {folder}]")
    assert sorted(p.name for p in folder.rglob("*")) == ["SKILL.md", "fill.sh", "scripts"]
    assert (folder / "scripts" / "fill.sh").stat().st_mode & 0o100  # it can still be run
    for name, text in (("../evil", "x"), ("ok", "   ")):
        with pytest.raises(SkillError):
            SkillRegistry.save_skill(layout, name, text)
    with pytest.raises(SkillError, match="Choose a folder"):
        SkillRegistry.import_skill(layout, tmp_path / "nothing")


def test_saving_keeps_facts_the_app_does_not_know(layout: WorkspaceLayout) -> None:
    text = (
        "---\nname: pdf\nlicense: MIT\ntriggers: old\nmetadata:\n  author: Mia\nversion: 1.10\n"
        "allowed-tools:\n  - Read\n  - Bash\n---\nOld."
    )
    _write(layout.skills_dir / "pdf" / "SKILL.md", text)
    SkillRegistry.save_skill(layout, "pdf", "New.", description="Forms", triggers=["form"], mode="any")
    saved = SkillRegistry.load_all(layout)["pdf"]
    assert (saved.procedure, saved.mode, saved.triggers) == ("New.", "any", ["form"])
    assert "license: MIT" in saved.raw_markdown and "author: Mia" in saved.raw_markdown
    assert "\nversion: 1.10\nallowed-tools:\n  - Read\n  - Bash\n---" in saved.raw_markdown
    assert saved.raw_markdown.count("triggers:") == 1


def test_a_change_goes_into_the_file_the_skill_is_in(layout: WorkspaceLayout) -> None:
    _write(layout.skills_dir / "zz-old.md", "---\nname: invoices\n---\nOld.")
    _write(layout.skills_dir / "v1" / "SKILL.md", "---\nname: taxes\n---\nOld.")
    for name in ("invoices", "taxes"):
        SkillRegistry.save_skill(layout, name, "New.")
        assert SkillRegistry.load_all(layout)[name].procedure == "New."
    assert sorted(str(p.relative_to(layout.skills_dir)) for p in layout.skills_dir.rglob("*.md")) == [
        "v1/SKILL.md",
        "zz-old.md",
    ]


def test_deleting_one_skill_never_touches_another(layout: WorkspaceLayout, tmp_path: Path) -> None:
    _write(layout.skills_dir / "SKILL.md", "---\nname: stray\n---\nLies in the wrong place.")
    _write(layout.skills_dir / "good" / "SKILL.md", "Stays.")
    _write(tmp_path / "shared" / "SKILL.md", "---\nname: linked\n---\nBelongs to someone else.")
    (layout.skills_dir / "linked").symlink_to(tmp_path / "shared")
    SkillRegistry.delete_skill(layout, "stray")
    SkillRegistry.delete_skill(layout, "linked")
    assert [p.name for p in layout.skills_dir.iterdir()] == ["good"]
    assert (tmp_path / "shared" / "SKILL.md").is_file()


def test_a_refused_import_leaves_nothing_behind(layout: WorkspaceLayout, tmp_path: Path) -> None:
    _write(tmp_path / "big" / "SKILL.md", "Fine.")
    (tmp_path / "big" / "video.bin").write_bytes(b"0" * (3 * 1024 * 1024))
    with pytest.raises(SkillError, match="too large"):
        SkillRegistry.import_skill(layout, tmp_path / "big")
    assert "big" not in SkillRegistry.load_all(layout)


# ---------------------------------------------------------------- in a session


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
        assert "[SKILL: plan-task]" in adapter.requests[0].messages[1]["content"]
        assert "[SKILL: plan-task]" in adapter.requests[1].messages[1]["content"]

        # Display history stored clean user content without skill checklist clutter
        all_msgs = await store.get_all_messages(sess.id)
        assert all_msgs[0].message.content == "Break down the refactor"

        # Turn 2 also stays KV Warm against Turn 1
        ev2 = [
            ev async for ev in loop.run_turn(session=sess, user_text="Looks good, go ahead")
        ]
        telem2 = next(e.data for e in ev2 if e.type == "telemetry")
        assert telem2["kv_cache_status"] == "Warm"

        # Turn 3 with same plan-task intent omits duplicate `[SKILL: plan-task]`
        sess = await store.get_session(sess.id) or sess
        ev3 = [
            ev async for ev in loop.run_turn(session=sess, user_text="Update step 2 plan cleanly", plan_mode=True)
        ]
        assert not any(e.type == "skill_routed" for e in ev3)
        latest_user_payload = adapter.requests[-1].messages[-1]["content"]
        assert "[SKILL: plan-task]" not in latest_user_payload
        assert next(e.data for e in ev3 if e.type == "telemetry")["kv_cache_status"] == "Warm"
    finally:
        await store.close()


async def _ok_result(tc: ToolCall) -> ToolExecutionResult:
    return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=True, output="1:a1| x = 1")


async def test_pressing_stop_is_not_an_error(tmp_path: Path) -> None:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "global")
    layout = WorkspaceLayout(tmp_path, config.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()

    class _Quiet(BaseProviderAdapter):
        async def list_models(self) -> list[LoadedModelInfo]:
            return []

        async def health_check(self) -> bool:
            return True

        async def stream_chat(self, request: ProviderRequest, cancel_event=None):
            yield ProviderStreamChunk(content_delta="ok")

    try:
        loop = AgentLoop(config=config, layout=layout, store=store, adapter=_Quiet())
        for status, expected in (("ABORTED", []), ("ERROR", ["debug-verify"])):
            session = await store.create_session(
                workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="m"
            )
            step = StepRecord(step_number=1, model_id="m", intent="", action="run", target="x", status=status)
            await store.append_step(session.id, step)
            events = [e async for e in loop.run_turn(session=session, user_text="the second option")]
            assert [e.data["name"] for e in events if e.type == "skill_routed"] == expected
    finally:
        await store.close()


class _Writer(BaseProviderAdapter):
    def __init__(self) -> None:
        self.requests: list[ProviderRequest] = []
        self.broken = False

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        self.requests.append(request)
        if self.broken:
            raise ProviderError("The engine is not running.")
        yield ProviderStreamChunk(content_delta="---\nname: new-skill\n---\n")
        yield ProviderStreamChunk(content_delta="1. Run make check.")


async def test_the_interface_can_do_all_of_it(tmp_path: Path) -> None:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "global", auto_index_graph=False)
    writer = _Writer()
    app = create_app(config, adapter_overrides={ProviderType.LM_STUDIO: writer})
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        listed = {s["name"]: s for s in (await c.get("/skills")).json()}
        assert listed["debug-verify"]["group"] == "Fix" and listed["debug-verify"]["tokens"] > 0
        tried = (await c.post("/skills/try", json={"text": "plz fix teh crash"})).json()
        [chosen] = tried["chosen"]
        assert chosen["name"] == "debug-verify" and "crash" in chosen["reasons"] and "teh" not in chosen["reasons"]
        assert "debug-verify" not in [m["name"] for m in tried["others"]]
        asked = (await c.post("/skills/try", json={"text": "why does the login crash?"})).json()
        assert "?" not in [reason for match in asked["chosen"] + asked["others"] for reason in match["reasons"]]
        both = (await c.post("/skills/try", json={"text": "refactor the parser and write tests for it"})).json()
        assert [m["name"] for m in both["chosen"]] == ["safe-edit", "write-tests"]
        await c.patch("/settings", json={"max_skills": 1})
        both = (await c.post("/skills/try", json={"text": "refactor the parser and write tests for it"})).json()
        assert [m["name"] for m in both["chosen"]] == ["safe-edit"]
        assert (await c.patch("/settings", json={"max_skills": 0})).status_code == 422
        assert json.loads((tmp_path / "global" / "settings.json").read_text())["max_skills"] == 1
        await c.patch("/settings", json={"max_skills": 5})

        await c.put("/skills/debug-verify/enabled", json={"enabled": False})
        off = (await c.post("/skills/try", json={"text": "plz fix teh crash"})).json()
        assert "debug-verify" not in [m["name"] for m in off["chosen"]]
        saved = json.loads((tmp_path / "global" / "settings.json").read_text())
        assert saved["disabled_skills"] == ["debug-verify"]
        await c.put("/skills/debug-verify/enabled", json={"enabled": True})

        body = {"procedure": "Ask first.", "triggers": ["ledger"], "scope": "global"}
        assert (await c.put("/skills/ledger", json=body)).json()["source"] == "global"
        assert (await c.put("/skills/Bad Name!", json=body)).status_code == 422
        assert (await c.delete("/skills/debug-verify")).status_code == 409
        assert (await c.delete("/skills/ledger")).json() == {"deleted": True}
        assert (await c.post("/skills/import", json={"path": "/nope"})).status_code == 422

        session = (await c.post("/sessions", json={"active_model_id": "m"})).json()["id"]
        assert (await c.post(f"/sessions/{session}/skill-draft")).status_code == 409
        await c.post(f"/sessions/{session}/chat", json={"message": "use make check, not pytest"})
        tried = await c.post("/skills/try", json={"text": "plz fix teh crash", "session_id": session})
        assert [m["name"] for m in tried.json()["chosen"]] == ["debug-verify"]
        draft = await c.post(f"/sessions/{session}/skill-draft")
        assert draft.text == "---\nname: new-skill\n---\n1. Run make check."
        assert "use make check, not pytest" in writer.requests[-1].messages[0]["content"]
        writer.broken = True  # an error is a message, and not a part of the skill
        failed = await c.post(f"/sessions/{session}/skill-draft")
        assert (failed.status_code, failed.json()["detail"]) == (502, "The engine is not running.")

        # The message box also shows skills that are not chosen by the words of the message
        async def shown(text: str) -> list[str]:
            answer = (await c.post("/skills/try", json={"text": text, "session_id": session})).json()
            return [m["name"] for m in answer["chosen"]]

        assert await shown("the second option") == []
        step = StepRecord(step_number=1, model_id="m", intent="", action="run", target="x", status="ERROR")
        await app.state.store.append_step(session, step)
        assert await shown("the second option") == ["debug-verify"]
        await c.patch(f"/sessions/{session}", json={"active_model_id": "other"})
        assert await shown("the second option") == ["model-handoff"]


def _misread(messages: list[str], wish: bool) -> list[str]:
    return [text for text in messages if _read(text, ()).leave_alone is not wish]


def test_who_wants_nothing_changed_gets_no_skill_that_edits() -> None:
    messages = no_changes.WISHES + no_changes.WISHES_BY_MODEL
    assert not _misread(messages, wish=True)
    for text in messages:
        routed = choose_skills(text, builtin_skills(), Situation())
        assert not [r.skill.name for r in routed if r.skill.changes], text
        assert not asks_for_change(text, routed), text


def test_an_order_with_a_limit_is_still_an_order() -> None:
    """ "A copy without changing the list" was read as "change nothing": no fitting skill, and small models only explained."""
    assert not _misread(no_changes.ORDERS + no_changes.ORDERS_BY_MODEL, wish=False)
    for text in no_changes.ORDERS:
        assert "repo-explore" not in [r.skill.name for r in choose_skills(text, builtin_skills(), Situation())], text


def test_a_report_about_something_that_does_not_change_is_no_wish() -> None:
    """ "The numbers don't change when I add an item" got an explanation instead of a repair."""
    assert not _misread(no_changes.REPORTS, wish=False)


def test_a_long_text_does_not_hold_up_the_choice() -> None:
    for text in ("don't change the header " * 400, "do not\n" * 3000 + "change anything", "without changing " + "a.b/c-" * 4000, "make a very " * 500 + "plan"):
        start = time.perf_counter()
        _read(text, ())
        assert time.perf_counter() - start < 0.5


@pytest.mark.parametrize(
    ("text", "wanted"),
    [
        ("Cart.total() in cart.py only returns the price of the last item. Fix it.", True),
        ("write a function that sorts a copy without changing the original list", True),
        ("fix the login bug, but don't touch the tests", True),
        ("plz fix teh crash", True),
        ("can you rename format_price to show_price?", True),
        ("the tests are red, make them green", True),
        ("I want you to add a dark mode", True),
        ("The login page is ugly.\nPlease improve it", True),
        ("hello from the second project", False),
        ("the new project looks nice", False),
        ("what is wrong with total()?", False),
        ("how do I add a dark mode here?", False),
        ("run the tests", False),
        ("fix it, but do not change anything yet", False),
    ],
)
def test_only_a_plain_request_is_an_order_to_change_files(text: str, wanted: bool) -> None:
    """The app reminds a model that only describes a change, so it must be sure that one was wanted."""
    assert asks_for_change(text, choose_skills(text, builtin_skills(), Situation())) is wanted


@pytest.mark.parametrize(
    ("text", "skill"),
    [
        ("write a mail to my boss that I am sick", "write-for-me"),
        ("reply to this email politely", "write-for-me"),
        ("write a birthday wish for my mom", "write-for-me"),
        ("Write two sentences about the sea.", ""),
        ("write a poem about rain", ""),
        ("write an essay about climate change", ""),
        ("write a speech for my sisters birthday", ""),
        ("write a tweet about my new app", ""),
    ],
)
def test_the_rules_for_letters_are_only_for_letters(text: str, skill: str) -> None:
    """A small model follows every word, so a poem got "[brackets]" and a friendly end."""
    chosen = choose_skill(text, builtin_skills(), Situation(chat_only=True))
    assert (chosen.skill.name if chosen else "") == skill


@pytest.mark.parametrize(
    "text",
    [
        "show me how bubble sort works",
        "can you animate how a queue works",
        "make a flowchart for making tea",
        "plot y = 2x + 3",
        "show me the temperatures as a line chart: Mon 21, Tue 24, Wed 19",
        "make a bar chart of apples 5, pears 3, plums 8",
        "i still don't understand",
        "show this as a picture",
    ],
)
def test_asking_to_see_something_gets_the_picture_skill(text: str) -> None:
    assert _chosen(text, chat_only=True) == "show-it"
    assert _chosen(text) == "show-it"


@pytest.mark.parametrize(
    "text",
    [
        "show me the file",
        "draw up a contract",
        "show my changes",
        "show me how to install ubuntu",
        "how to draw a horse",
        "draw a cat using ascii art",
        "add an animation to the menu",
        "make a bar chart component in react",
        "create a bar chart from sales.csv with matplotlib",
        "draw a diagram with mermaid",
        "draw a tree with d3",
    ],
)
def test_other_uses_of_show_and_draw_are_no_picture(text: str) -> None:
    assert _chosen(text, chat_only=True) != "show-it"
    assert _chosen(text) != "show-it"


@pytest.mark.parametrize(
    "text",
    [
        "create a line chart with chart.js in index.html",
        "make a bar chart for the sales dashboard",
        "show a bar chart of the monthly sales on the home screen",
        "plot the monthly sales as a chart",
        "show the revenue as a line chart for 2023 and 2024",
        "make a line chart of the last 12 months with the top 5 products",
        "make a bar chart in report.md: a 4, b 5",
        "visualize the data from sales.csv",
        "add an architecture diagram to the readme",
    ],
)
def test_a_chart_for_the_project_is_code_to_write(text: str) -> None:
    """With the picture skill, the model draws in its answer and leaves the files as they are."""
    assert _chosen(text) not in ("", "show-it")


@pytest.mark.parametrize(
    "text",
    [
        "plot the monthly sales as a chart",
        "make a bar chart from this file",
        "show me a bar chart of my screen time: Mon 3, Tue 4",
        "make a line chart of python and java users: python 30, java 15",
    ],
)
def test_a_chart_in_chat_is_a_picture(text: str) -> None:
    assert _chosen(text, chat_only=True) == "show-it"


def test_a_long_stretch_without_spaces_is_cut() -> None:
    message = _read("draw " + "x=" * 20_000, [])
    assert max(map(len, message.plain.split())) == 80


@pytest.mark.parametrize(
    ("text", "chat", "expected"),
    [
        ("Student: Summarize the methodology section and extract the three main hypotheses from the attached PDF.", True, {"summarize"}),
        ("Examen mañana! Pregúntame sobre las funciones básicas de Python como 'print', 'if', y 'for loop'.", True, {"quiz-me"}),
        ("Please write a detailed commit message where I added sorting and fixed the index out of bounds bug.", False, {"commit-and-release"}),
        ("Help me containerize my Python Flask app with a simple Dockerfile.", False, {"ship-it"}),
        ("I need to add a new column 'user_id' to the 'messages' table.", False, {"database"}),
        ("I think I finally fixed the indentation error. Can you verify the syntax?", False, {"review-changes"}),
        ("I'm stuck on this data preprocessing step; why is my dataset dropping 30% of rows during normalization?", False, {"wrong-result"}),
        ("Hey! I'm trying to add a filter by price range but the logic keeps failing. Can we debug this together?", False, {"debug-verify", "wrong-result"}),
        ("Sorry about the typo in the loop earlier. The code works now, but my coffee addiction might be slowing down my debugging speed.", False, {""}),
        ("recomend me a movie for tonight", True, {""}),
    ],
)
def test_v049_skill_router_accuracy_improvements(text: str, chat: bool, expected: set[str]) -> None:
    assert _chosen(text, chat_only=chat) in expected
