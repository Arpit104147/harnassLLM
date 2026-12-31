"""The beginning of a turn: the session, what fits the question, and the skills that help with it."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from pathlib import Path

from harnass.config import TerminalMode
from harnass.engine import chat_grounding, doc_lookup, memory as mem, memory_notes, task_list
from harnass.engine.archive import context_budget
from harnass.engine.compress import whole_lines
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.prompt import PromptAssembler, estimate_tokens, format_handoff_block
from harnass.engine.recall import find_earlier
from harnass.engine.retrieval import code_note
from harnass.engine.skill_choice import asks_for_change, choose_skills
from harnass.engine.skill_router import Situation, last_step_failed
from harnass.engine.skills import RoutedSkill, SkillRegistry
from harnass.engine.titles import derive_session_title
from harnass.engine.turn.state import Turn
from harnass.models import AGENTS_GOAL, JOB_CHECK, JOB_TASK, Attachment, ChatMessage, DocumentSource, StoredMessage, StreamEvent
from harnass.providers.cloud_services import PREFIX
from harnass.storage import TranscriptLogger, WorkspaceLayout

_MOST_COUNTS = 4  # how often the steps are counted again, because the app itself found more to do
# Four more tools are much to read, so a model only gets them when the talk is about a running app
_WANTS_SERVER_RE = re.compile(
    r"\b(?:dev(?:elopment)? ?-?server|web ?server|localhost|(?:npm|pnpm|yarn|bun) (?:run )?(?:dev|start|serve)|vite"
    r"|uvicorn|gunicorn|runserver|flask run|http\.server|streamlit|(?:hot|live) ?-?reload)\b"
    r"|\b(?:start|run|launch|serve|open|preview) (?:up )?(?:the |my |our |this |it as an? )?(?:\w+ )?"
    r"(?:app|site|website|web ?page|frontend|server)\b",
    re.IGNORECASE,
)


async def open_session(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Look at the session: another model than before, its name, and what it starts with."""
    workspace_root = Path(turn.session.workspace_root)
    turn.ws_layout = WorkspaceLayout(workspace_root, turn.loop.layout.global_config_dir)
    turn.paths = turn.ws_layout.session_paths(turn.session.id)
    turn.context_length = await turn.archiver.resolve_context(turn.session, turn.context_length)
    turn.budget = context_budget(turn.config, turn.context_length, turn.session)
    turn.dialect = ModelDialectRegistry.detect(turn.session.active_model_id)
    turn.basis = PromptAssembler.basis(turn.config, turn.ws_layout, turn.session)

    turn.prior_messages = await turn.store.get_active_messages(turn.session.id)
    turn.recent_steps = await turn.store.get_recent_steps(turn.session.id, limit=8)
    await _note_other_model(turn)
    await _name_session(turn)
    yield StreamEvent(
        type="status",
        data={
            "stage": "preparing",
            "label": "Preparing context & skills...",
            "step": 1,
            "model_id": turn.session.active_model_id,
            "title": turn.session.title,
        },
    )


async def _note_other_model(turn: Turn) -> None:
    """When another model has answered before, tell the new one how far it was."""
    last_assistant_model = next(
        (
            m.model_id
            for m in reversed(turn.prior_messages)
            if m.role == "assistant" and m.model_id
        ),
        None,
    )
    prev_model = last_assistant_model or (
        turn.recent_steps[-1].model_id if turn.recent_steps else None
    )
    # A task starts with a clean slate, also if a bigger model made the plan
    turn.model_switched = bool(prev_model and prev_model != turn.session.active_model_id) and turn.name != JOB_TASK
    if turn.model_switched and turn.session.chat_only and prev_model:
        turn.handoff_block = (
            f"[MODEL SWITCH FROM `{prev_model}`] Continue the conversation naturally."
        )
    elif turn.model_switched and turn.recent_steps and prev_model:
        turn.handoff_block = format_handoff_block(
            turn.recent_steps, previous_model=prev_model
        )
    elif turn.model_switched and prev_model:
        turn.handoff_block = (
            f"[MODEL HANDOFF FROM `{prev_model}`] "
            "Continue the active task; check `.harness/HANDOFF.md` if needed."
        )

    if turn.model_switched and turn.handoff_block:
        turn.session = await turn.store.update_session_settings(
            turn.session.id,
            active_handoff_note=turn.handoff_block,
        )
        TranscriptLogger.append_marker(
            turn.paths.transcript_path,
            "model_handoff",
            {"from_model": prev_model, "to_model": turn.session.active_model_id},
        )
    else:
        turn.handoff_block = turn.session.active_handoff_note


async def _name_session(turn: Turn) -> None:
    """Name a new session after its first message."""
    if turn.session.title.strip() in ("", "New Session", "Untitled"):
        auto_title = derive_session_title(turn.user_text)
        if auto_title and auto_title != turn.session.title:
            turn.session = await turn.store.update_session_settings(
                turn.session.id, title=auto_title
            )


async def find_context(turn: Turn) -> None:
    """Look up what fits the question from earlier, from the space of the chat, from what the user wants remembered and in the code."""
    turn.chunks = await turn.store.list_archive_chunks(turn.session.id)
    turn.earlier = await look_up_earlier(turn) if (turn.chunks or turn.session.compressed_summary) else ""
    if turn.session.space_id:
        await _open_space(turn)
    if turn.config.memory_enabled and not turn.in_job:
        await _remember(turn, turn.budget.limit(turn.budget.memory, mem.MAX_MEMORY_TOKENS) or 0)
    if not turn.session.chat_only and not turn.in_job:
        # Only short references the model can open with `read`, in the note behind the question. A task of a long
        # job has its own short message, which ends with what to do, as for the memories above
        found = await code_note(turn.session.workspace_root, turn.config, turn.about or turn.user_text)
        turn.from_code = whole_lines(found, turn.budget.limit(turn.budget.retrieved_code))


async def look_up_earlier(turn: Turn) -> str:
    """Return what fits the question from the messages that were put away."""
    if turn.name == JOB_CHECK:  # the task it belongs to is just above, with what was found for it
        return ""
    shown = turn.user_text if turn.in_job else ""
    return await find_earlier(
        turn.store,
        turn.session.id,
        turn.about or turn.user_text,
        shown=shown,
        include_tool_results=turn.session.chat_only,
        compressed_summary=turn.session.compressed_summary,
    )


async def _open_space(turn: Turn) -> None:
    space_row = await turn.store.get_space(turn.session.space_id)
    if space_row is not None:
        turn.space_instructions = str(space_row.get("instructions") or "")
        for sdoc in await turn.store.list_space_documents(turn.session.space_id):
            dk = "text" if str(sdoc.get("kind")) == "text" else "document"
            turn.space_extra_docs.append(
                (
                    f"space:{turn.session.space_id}",
                    Attachment(
                        id=str(sdoc["id"]),
                        name=str(sdoc.get("filename") or "file"),
                        kind=dk,
                        mime=str(sdoc.get("mime") or "application/octet-stream"),
                        size=int(sdoc.get("size") or 0),  # type: ignore[arg-type]
                        path=str(sdoc.get("path") or ""),
                        pages=int(sdoc.get("pages") or 0),  # type: ignore[arg-type]
                        tokens=int(sdoc.get("tokens") or 0),  # type: ignore[arg-type]
                        use="parts",
                    ),
                )
            )


async def _remember(turn: Turn, most: int = mem.MAX_MEMORY_TOKENS) -> None:
    """Find what the user wanted remembered, at most so many tokens of it, and keep what this message adds to it.

    Only memories that fit the message go into the prompt, with a mark when the code they are about changed since.
    """
    files_root = Path(turn.session.workspace_root)  # in a worktree of its own, the chat shares the project's memories
    project = mem.project_of(turn.session.workspace_root, turn.session.worktree_base_root)
    active_scopes = mem.memory_scopes_for(
        workspace_root=str(project),
        space_id=turn.session.space_id,
        chat_only=turn.session.chat_only,
    )
    current = await mem.refresh_staleness(turn.store, active_scopes, files_root=files_root)
    pinned_rows = await turn.store.list_memories(
        scopes=active_scopes, pinned_only=True, limit=mem.MAX_PINNED_MEMORIES
    )
    turn.pinned_memory_block = mem.format_memory_block(
        [mem.entry_from_row(r) for r in pinned_rows], token_cap=min(160, most)
    )
    rem_budget = max(0, most - estimate_tokens(turn.pinned_memory_block))
    matched = await mem.relevant_memories(
        turn.store,
        active_scopes,
        turn.about or turn.user_text,
        mem.MAX_MATCHED_MEMORIES,
        include_pinned=False,
        checked=current,
        files_root=files_root,
    )
    if matched:
        turn.matched_memory_block = mem.format_memory_block(matched, header="[Recalled memory]", token_cap=rem_budget)
        if notes := [m.id for m in matched if m.author == mem.MODEL_AUTHOR]:
            await turn.store.note_memories_used(notes)
    if await turn.store.agent_role_of(turn.session.id):
        return  # the message to an agent is written by the app and by other models, not by the user
    changed = await memory_notes.changed_pins(turn.store, active_scopes, files_root)
    kept = await _keep_what_was_said(turn, project, files_root)
    turn.memory_notes = [*await memory_notes.kept_notes(turn.store, turn.session.id, kept), *changed]


async def _keep_what_was_said(turn: Turn, project: Path, files_root: Path) -> list[dict[str, object]]:
    in_project = not turn.session.chat_only and not turn.session.research and bool(turn.session.workspace_root)
    kept: list[dict[str, object]] = []
    for cat, fact in mem.extract_memories(turn.user_text, in_project=in_project):
        if in_project and cat in mem.PROJECT_CATEGORIES:
            row = await mem.remember_in_project(
                turn.store, project, category=cat, content=fact, session_id=turn.session.id, files_root=files_root
            )
            kept += [row] if row else []
            continue
        if in_project and cat == "fact" and await mem.remember_said(
            turn.store, project, fact, turn.config, session_id=turn.session.id, files_root=files_root, rows=kept
        ):
            continue
        kept.append(
            await turn.store.upsert_memory(
                scope="global",
                category=cat,
                content=fact,
                source_session_id=turn.session.id,
                pinned=False,
            )
        )
    return kept


async def take_files(turn: Turn) -> None:
    """Put attached files into the message whole, or find the passages that fit the question."""
    turn.index = await turn.store.next_turn_index(turn.session.id)
    turn.attached = doc_lookup.decide(turn.attachments or [], turn.about or turn.user_text, turn.context_length)
    await doc_lookup.index(turn.store, turn.session.id, turn.attached, turn.index)
    turn.rows_before = await turn.store.get_all_messages(turn.session.id, include_archived=True)
    has_data_files = any(
        Path(a.name).suffix.lower() in {".csv", ".tsv", ".xlsx", ".json", ".jsonl"}
        for a in [*(a for r in turn.rows_before for a in r.message.attachments), *turn.attached, *(d for _, d in turn.space_extra_docs)]
    )
    turn.data_enabled = bool(turn.session.data_analysis_enabled or turn.config.data_analysis_enabled or has_data_files)
    turn.servers_enabled = _wants_server(turn)
    turn.from_files, turn.sources = await look_in_files(turn, turn.rows_before)


def _wants_server(turn: Turn) -> bool:
    """Whether the tools for servers are offered. Once they were, they stay, so that the engine can keep what it has read."""
    return (
        not turn.session.chat_only
        and turn.session.terminal_mode != TerminalMode.BASIC
        and "server_start" in turn.loop.tool_handlers
        and (
            turn.loop.has_server(turn.session.id)
            or any(
                _WANTS_SERVER_RE.search(text)
                for text in (turn.user_text, *(r.message.content for r in turn.rows_before if r.message.role == "user" and r.message.name != AGENTS_GOAL))
            )
        )
    )


async def look_in_files(turn: Turn, rows: list[StoredMessage]) -> tuple[str, list[DocumentSource]]:
    if turn.name == JOB_CHECK:
        return "", []
    question = turn.about or turn.user_text
    return await doc_lookup.look_up(
        turn.store,
        turn.session.id,
        question,
        turn.context_length,
        rows,
        turn.attached,
        extra_docs=turn.space_extra_docs,
    )


async def check_facts(turn: Turn) -> None:
    """In a plain chat: work out a sum, and see whether the question needs something new from the web."""
    turn.in_plain_chat = bool(turn.session.chat_only and not turn.session.research and not turn.in_job)
    turn.calc_check = chat_grounding.try_calculate(turn.user_text) if turn.in_plain_chat else None
    turn.freshness_nudge, turn.web_note = (
        chat_grounding.check_freshness(turn.user_text, web_enabled=turn.session.web_enabled)
        if turn.in_plain_chat
        else (False, "")
    )
    if turn.sources or any(a.kind != "image" for a in turn.attached):
        # User explicitly attached or Space-shared documents for this question; don't nag about web
        turn.freshness_nudge = False
    turn.grounding_note = "\n\n".join(
        part for part in (turn.calc_check.turn_note if turn.calc_check else "", turn.web_note) if part
    )


async def choose(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Choose the skills for this message, and make a list of the tasks in it."""
    by_hand = [name for name in (turn.forced_skill or "").split(",") if name.strip()]
    turn.routed = choose_skills(
        turn.about or turn.user_text,
        SkillRegistry.load_all(turn.ws_layout, turn.config.disabled_skills),
        Situation(
            chat_only=turn.session.chat_only,
            web_enabled=turn.session.web_enabled,
            # Nothing to look up if the app has already found it
            has_archives=bool(turn.chunks) and not turn.earlier and not turn.in_job,
            model_switched=turn.model_switched,
            recent_error=last_step_failed(turn.recent_steps) and not turn.in_job,
            plan_mode=turn.plan_mode,
        ),
        by_hand,
        turn.config.max_skills,
    )
    # What the model has read before in this conversation counts on
    before = "" if by_hand else "\n".join(m.skill_note or "" for m in turn.prior_messages if m.role == "user")
    fresh = [r for r in turn.routed if r.steps not in before]
    if not by_hand:
        fresh = _that_fit(fresh, turn.budget.limit(turn.budget.skills))
    turn.skill_note = "\n\n".join(r.injected_block for r in fresh)
    turn.emitted_skill = ",".join(r.skill.name for r in fresh)
    for r in fresh:
        yield StreamEvent(
            type="skill_routed", data={"name": r.skill.name, "reason": r.reason, "source": r.skill.source}
        )
    # The user's own words as a list, so that no task gets lost on the way
    only_talks = turn.in_job or turn.plan_mode or turn.session.chat_only or not asks_for_change(turn.user_text, turn.routed)
    if tasks := [] if only_talks else task_list.tasks_of(turn.user_text):
        yield StreamEvent(type="tasks", data={"items": tasks})
    turn.skill_note = "\n\n".join(
        part for part in (turn.skill_note, _short_list(tasks, turn.budget.limit(turn.budget.task_state)), turn.closing) if part
    )


def _that_fit(routed: list[RoutedSkill], most: int | None) -> list[RoutedSkill]:
    """The skills for which there is room. The first one, which fits the message best, always goes along."""
    if most is None:
        return routed
    kept, left = routed[:1], most - sum(estimate_tokens(r.injected_block) for r in routed[:1])
    for one in routed[1:]:
        if (size := estimate_tokens(one.injected_block)) <= left:
            kept.append(one)
            left -= size
    return kept


def _short_list(tasks: list[str], most: int | None) -> str:
    """The tasks as the model reads them. With little room, only how each one begins: the message has the whole words."""
    listed = task_list.for_model(tasks)
    for words in (10, 7, 4) if most is not None else ():
        if estimate_tokens(listed) <= most:
            break
        listed = task_list.for_model([t if len(t.split()) <= words else f"{' '.join(t.split()[:words])} ..." for t in tasks])
    return listed


async def save_question(turn: Turn) -> None:
    """Save the message together with everything that was found for it, and set the limits of the turn."""
    turn.finishing = None if turn.in_job or turn.plan_mode or turn.session.chat_only else turn.loop.finish_checks
    if turn.finishing:
        turn.finishing.begin(turn.user_text, turn.index, turn.cancel)
        found = await turn.finishing.still_open()
        turn.still_open = whole_lines(found, turn.budget.limit(turn.budget.task_state))

    # Persist user message (with skill_note stored separately from display content)
    user_msg = ChatMessage(
        role="user",
        content=turn.user_text,
        name=turn.name,
        model_id=turn.session.active_model_id,
        skill_note=turn.note_for_question(),
        attachments=turn.attached,
        sources=turn.sources,
        memory_notes=turn.memory_notes,
    )
    turn.user_message_id = await turn.save(user_msg)

    # A long job looks for itself whether something was changed
    turn.must_act = (
        not (turn.in_job or turn.plan_mode or turn.session.chat_only)
        and turn.session.terminal_mode != TerminalMode.BASIC
        and asks_for_change(turn.user_text, turn.routed)
    )
    turn.checking = None if turn.in_job or turn.plan_mode or turn.session.chat_only else turn.loop.answer_tests
    turn.prev_prefix_hash = turn.session.last_prefix_hash
    turn.prev_prefix_len = turn.session.last_prefix_len
    turn.pending_handoff = turn.handoff_block
    turn.call_ids = {tc.id for m in turn.prior_messages for tc in m.tool_calls}
    turn.most_steps = turn.last_step = turn.config.most_steps(online=turn.session.active_model_id.startswith(PREFIX))
    turn.very_last_step = turn.most_steps * _MOST_COUNTS
    turn.long_from, turn.shorten_to = turn.budget.chat, turn.budget.floor
