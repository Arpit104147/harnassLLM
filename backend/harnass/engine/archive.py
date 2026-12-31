"""Zero-token iGPU 10k->3k chunk rollover, /checkpoint reset, and archive manifest builder."""

from __future__ import annotations

import asyncio
import json
import re
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from harnass.config import AutoStrategy, HarnessConfig, ProviderType, RolloverMode
from harnass.engine import token_scale
from harnass.engine.compress import (
    STOPPED,
    OVERSIZED_MSG_TOKENS,
    build_fast_summary,
    card_of_steps,
    compact_oversized_text,
    keep_requirements,
    steps_done,
    synthesize_summary_llm,
    whole_lines,
)
from harnass.engine.context_budget import ContextBudget, split
from harnass.engine.kept_thoughts import keeps_all_thoughts, letters_for
from harnass.engine.old_animations import without_animations
from harnass.engine.prompt import PromptAssembler, estimate_tokens, scale_context_breakdown
from harnass.engine.repeats import same_results
from harnass.engine.rule_check import RuleBook
from harnass.engine.session_start import SessionStart
from harnass.models import (
    ACT_NOW,
    AGENTS_RESULT,
    CRAFT_REVIEW,
    FRESH_START,
    JOB_CHECK,
    JOB_GOAL,
    JOB_TASK,
    TEST_CHECK,
    VERIFY_EDIT,
    ArchiveChunkRecord,
    ChatMessage,
    ContextBreakdown,
    LoadedModelInfo,
    RolloverOutcome,
    SessionInfo,
    StoredMessage,
    SummaryUse,
    utc_now_iso,
)
from harnass.providers.base import BaseProviderAdapter
from harnass.providers.cloud import known
from harnass.providers.cloud_services import PREFIX
from harnass.providers.openai_compat import service_at
from harnass.scrubber import SecretScrubber
from harnass.storage import SessionStore, TranscriptLogger, WorkspaceLayout


_CONSTRAINT_RE = re.compile(
    r"\b(?:must|never|always|don't|do not|instead|prefer|decided|agreed|constraint|"
    r"important|port|deadline|rule|avoid)\b",
    re.IGNORECASE,
)


_MOST_WORDS = 24_000  # tokens for what the user wrote, also when the model can hold a million
_FEWEST_WORDS = 300  # in a very small chat, they would leave no room for anything else
_LAST_STEPS = 3  # of a message in progress always stay
_STEPS_HEAD = (
    "[YOUR FIRST STEPS FOR THIS MESSAGE WERE PUT AWAY TO SAVE ROOM. Your work is in the files. Go on from there]"
)
_STEPS_SUMMARY = "[SUMMARY OF THESE STEPS]"
_STANDARD_FLOOR: int = HarnessConfig.model_fields["rollover_floor_tokens"].default


def group_turns(rows: list[StoredMessage]) -> list[tuple[int, list[StoredMessage]]]:
    """Group StoredMessage rows cleanly by integer `turn_index` without splitting pairs."""
    grouped: OrderedDict[int, list[StoredMessage]] = OrderedDict()
    for row in rows:
        grouped.setdefault(row.turn_index, []).append(row)
    return list(grouped.items())


def extract_chunk_metadata(turns: list[StoredMessage]) -> dict[str, Any]:
    """Deterministically extract topic, files, commands, errors, decisions, and outcomes (<2 ms, 0 LLM tokens)."""
    topic = ""
    files: list[str] = []
    seen_files: set[str] = set()
    commands: list[str] = []
    seen_cmds: set[str] = set()
    errors: list[str] = []
    seen_errs: set[str] = set()
    pins: list[str] = []
    decisions: list[str] = []
    outcomes: list[str] = []
    topics: list[str] = []

    for row in turns:
        msg = row.message
        cleaned = SecretScrubber.scrub(without_animations(msg.content or "")).strip()
        if msg.role == "user" and cleaned and msg.name not in (ACT_NOW, FRESH_START):
            first_line = next((ln.strip() for ln in cleaned.splitlines() if ln.strip()), "")
            topic = topic or first_line[:96]
            topics.append(first_line[:60])
            for line in cleaned.splitlines():
                s = line.strip()
                if s and _CONSTRAINT_RE.search(s) and len(pins) < 5 and s[:120] not in pins:
                    pins.append(s[:120])
        elif msg.name == AGENTS_RESULT:  # nobody has decided what agents say
            from harnass.engine.agents_report import in_short  # not on import: it would import the tools too early

            outcomes.append(in_short(cleaned)[:240])
        elif msg.role == "assistant" and cleaned and msg.name not in (JOB_TASK, JOB_CHECK, TEST_CHECK, VERIFY_EDIT, CRAFT_REVIEW):
            lines_a = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
            for line in lines_a:
                s = line.lstrip("#*-• ").strip()
                if len(s) >= 12 and _CONSTRAINT_RE.search(s) and len(decisions) < 4 and s[:120] not in decisions:
                    decisions.append(s[:120])
            if lines_a and not msg.tool_calls:
                last_ln = lines_a[-1].lstrip("#*-• ").strip()
                if len(last_ln) >= 12 and not last_ln.endswith("?") and len(outcomes) < 3:
                    outcomes.append(last_ln[:120])

        for tc in msg.tool_calls:
            p = tc.arguments.get("path") or tc.arguments.get("file_path")
            if p and str(p) not in seen_files and len(files) < 10:
                seen_files.add(str(p))
                files.append(str(p))
            cmd = tc.arguments.get("command")
            if cmd and str(cmd) not in seen_cmds and len(commands) < 6:
                seen_cmds.add(str(cmd))
                commands.append(str(cmd).replace("\n", " ")[:64])

        if msg.role == "tool":
            if cleaned.startswith("ERROR:") or "FAILED" in cleaned[:200]:
                first_err = next((ln.strip() for ln in cleaned.splitlines() if ln.strip()), "")
                short_err = first_err[:120]
                if short_err and short_err not in seen_errs and len(errors) < 4:
                    seen_errs.add(short_err)
                    errors.append(short_err)

    return {
        "topic": topic or "General task discussion",
        "files": files,
        "commands": commands,
        "errors": errors,
        "pins": pins,
        "decisions": decisions,
        "outcomes": outcomes,
        "topics": topics,
    }


def format_turns_markdown(
    turns: list[StoredMessage],
    *,
    kind: Literal["rollover", "checkpoint"],
    chunk_name: str,
    turn_start: int,
    turn_end: int,
    metadata: dict[str, Any],
    note: str = "",
) -> tuple[str, list[tuple[int, int, str, str]]]:
    """Render clean Markdown archive chunk and compute exact 1-based FTS5 line index."""
    title_kind = "Task Checkpoint" if kind == "checkpoint" else "Rollover Chunk"
    header = [
        f"# {title_kind}: `{chunk_name}` (Turns {turn_start}-{turn_end})",
        f"- **Topic:** {metadata.get('topic', 'Task context')}",
    ]
    if note.strip():
        header.append(f"- **Checkpoint Note:** {SecretScrubber.scrub(note.strip())}")
    if metadata.get("files"):
        header.append(f"- **Files:** {', '.join(metadata['files'])}")
    if metadata.get("commands"):
        header.append(f"- **Commands:** {'; '.join(metadata['commands'])}")
    if metadata.get("errors"):
        header.append(f"- **Errors:** {' | '.join(metadata['errors'])}")
    if metadata.get("pins"):
        header.append(f"- **Constraints:** {' | '.join(metadata['pins'])}")
    header.append("")

    # Build tuple list `(line_no, turn_index, role, line_text)` cleanly
    lines: list[str] = list(header)
    fts_rows: list[tuple[int, int, str, str]] = [
        (idx, turn_start, "meta", ln) for idx, ln in enumerate(header, start=1) if ln.strip()
    ]

    for turn_idx, items in group_turns(turns):
        t_head = f"## Turn {turn_idx}"
        lines.append(t_head)
        lines.append("")
        for row in items:
            msg = row.message
            if msg.role == "user":
                role_hdr = "### User"
            elif msg.role == "assistant":
                model_tag = f" (`{msg.model_id}`)" if msg.model_id else ""
                role_hdr = f"### Assistant{model_tag}"
            elif msg.role == "tool":
                tname = msg.name or "tool"
                role_hdr = f"### Tool (`{tname}`)"
            else:
                role_hdr = f"### {msg.role.title()}"

            lines.append(role_hdr)
            # Remarks between two steps, such as "Let me look", are no answers. In a long job, the app
            # writes the tasks, and the user may have changed the list since the plan
            of_app = msg.name in (JOB_TASK, JOB_CHECK, TEST_CHECK, VERIFY_EDIT, CRAFT_REVIEW, ACT_NOW, FRESH_START) or (
                msg.role == "assistant" and items[0].message.name == JOB_GOAL
            )
            role = "step" if msg.tool_calls or of_app else msg.role
            body = SecretScrubber.scrub(without_animations(msg.content or "")).strip()
            if msg.attachments:
                body += f"\n[Attached: {', '.join(a.name for a in msg.attachments)}]"
            if body:
                for b_ln in body.splitlines():
                    lines.append(b_ln)
                    fts_rows.append((len(lines), turn_idx, role, b_ln))

            if msg.tool_calls:
                calls_desc = "; ".join(
                    f"{tc.name}({json.dumps(tc.arguments, ensure_ascii=False)[:140]})"
                    for tc in msg.tool_calls
                )
                call_line = f"[Tool calls: {SecretScrubber.scrub(calls_desc)}]"
                lines.append(call_line)
                fts_rows.append((len(lines), turn_idx, role, call_line))
            lines.append("")

    text = "\n".join(lines).rstrip() + "\n"
    return text, fts_rows


def _shown(path: Path) -> str:
    """Shorten a path inside `.harness` to how the model reaches it from the project folder."""
    _, found, rest = path.as_posix().partition("/.harness/")
    return f".harness/{rest}" if found else str(path)


def _chat_headlines(chunks: list[ArchiveChunkRecord]) -> str:
    """List how the messages that were put away begin, as far as about 200 tokens reach."""
    rollover_chunks = [ch for ch in chunks if ch.kind != "offload"]
    source = rollover_chunks or chunks
    topics = [t for ch in source for t in (ch.metadata or {}).get("topics") or [ch.summary]]
    shown: list[str] = []
    room = 800
    for topic in reversed(topics):
        room -= len(topic) + 3
        if room < 0:
            break
        shown.insert(0, f"- {topic}")
    if older := len(topics) - len(shown):
        shown.insert(0, f"- ({older} older messages)")
    head = "[EARLIER IN THIS CHAT. Only how each message begins]"
    return "\n".join([head, *shown])


_SMALL_TALK = frozenset(
    "ok okay yes yep no hi hello hey thanks thank you please and now just go on continue exactly where"
    " stopped try again do it next good great nice cool".split()
)


def _is_answer(message: ChatMessage) -> bool:
    """Whether this is what the model said in the end, or what came of its agents. Not a step on the way or a note of the app."""
    named = bool(message.name) and message.name != AGENTS_RESULT
    return message.role == "assistant" and not (message.tool_calls or named) and bool(message.content.strip())


def _cut(text: str, tokens: int, where: str) -> str:
    """Keep the start of a long text, and say where the rest is."""
    lines, left = [], tokens - 25
    for line in text.splitlines():
        if left < estimate_tokens(line) + 1:
            lines.append(line[: max(0, left * 3)].rstrip())
            break
        lines.append(line)
        left -= estimate_tokens(line) + 1
    return "\n".join(lines).rstrip() + f"\n[... the rest is in `{where}`]"


def _only_rules(text: str) -> str:
    """The sentences of a message that say how something has to be."""
    return " ".join(s.strip()[:400] for s in re.split(r"(?<=[.!?])\s+|\n+", text) if _CONSTRAINT_RE.search(s))


def user_words(chunks: list[ArchiveChunkRecord], room: int) -> str:
    """What the user wrote in the messages that were put away, word for word, as far as `room` tokens reach.

    A summary leaves out numbers and rules, and a model that no longer sees them breaks them. The first
    message is mostly the task, and the newest ones change it, so these come first when there is little room.
    Of the older ones, at least the rules stay: in a very long chat, they would be out of sight otherwise.
    """
    done = max((i for i, c in enumerate(chunks) if c.kind == "checkpoint"), default=-1)  # that task is finished
    parts = [c for c in chunks[done + 1 :] if c.kind != "offload"]
    manual = bool(parts and parts[-1].metadata.get("manual"))
    first = next((c.said[0][0] for c in parts if c.said), None)
    said = [
        (turn, SecretScrubber.scrub(text if manual else text.strip()), _shown(Path(c.file_path)))
        for c in parts
        for turn, text in c.said
        if (manual and turn == first) or set(re.findall(r"\w+", text.lower())) - _SMALL_TALK
    ]
    # Only there when the newest answer went away with the rest, or "go on" would mean nothing any more
    last = parts[-1] if parts and (parts[-1].metadata or {}).get("last_answer") else None
    answer = str(last.metadata["last_answer"]) if last else ""
    if manual and said and room:
        room = max(room, _FEWEST_WORDS, estimate_tokens(said[0][1]) + 6)
    if room < _FEWEST_WORDS or not (said or answer):
        return ""
    blocks: list[str] = []
    if answer:
        for_answer = room // 4 if said else room
        if estimate_tokens(answer) > for_answer:
            answer = _cut(answer, for_answer, _shown(Path(last.file_path)))
        room -= estimate_tokens(answer)
    sizes = [estimate_tokens(text) + 6 for _, text, _ in said]
    all_fits = sum(sizes) <= room
    rules = ["" if all_fits or not i else _only_rules(text) for i, (_, text, _) in enumerate(said)]
    rule_sizes = [estimate_tokens(text) + 14 if text else 0 for text in rules]
    kept: dict[int, str] = {}
    left = room
    for i in [0, *range(len(said) - 1, 0, -1)] if said else []:
        turn, text, where = said[i]
        if i:  # up to half of the room waits for the rules in the messages before this one
            fits = sizes[i] <= left - min(sum(rule_sizes[1:i]), room // 2)
            if not fits and not 0 < rule_sizes[i] <= left:
                continue
            kept[i] = f"(message {turn}) {text}" if fits else f"(message {turn}, only its rules) {rules[i]}"
        else:  # whatever else there is, the task gets most of the room
            most = room if all_fits else max(room * 3 // 4, room - sum(sizes[1:]))
            kept[i] = f"(message {turn}) {text if manual or sizes[i] <= most else _cut(text, most, where)}"
        left -= estimate_tokens(kept[i]) + 2
    if left >= 60 and (newest := next((i for i in range(len(said) - 1, 0, -1) if i not in kept), 0)):
        turn, text, where = said[newest]
        kept[newest] = f"(message {turn}) {_cut(text, left, where)}"
    if kept:
        head = "[WHAT THE USER WROTE EARLIER, WORD FOR WORD. It still counts, unless a newer message changes it]"
        blocks.append("\n".join([head, *(kept[i] for i in sorted(kept))]))
    if answer:
        blocks.append(f"[YOUR LAST ANSWER]\n{answer}")
    return "\n\n".join(blocks)


def build_archive_manifest(
    chunks: list[ArchiveChunkRecord],
    *,
    chat_only: bool = False,
    max_recent: int = 5,
    long_from: int = 0,
) -> str:
    """List what was put away and how to find it (<250 tokens), after the user's own words.

    `long_from` is from how many tokens on the chat is long. A twelfth of it is for the words. In a small
    chat without files, the headlines have to do.
    """
    if not chunks:
        return ""
    small_chat = chat_only and long_from < 20_000 and not chunks[-1].metadata.get("manual")
    words = "" if small_chat else user_words(chunks, min(_MOST_WORDS, long_from // 12))
    return "\n\n".join(part for part in (words, _list_of_chunks(chunks, chat_only, max_recent)) if part)


def _list_of_chunks(chunks: list[ArchiveChunkRecord], chat_only: bool, max_recent: int) -> str:
    if chat_only:
        return _chat_headlines(chunks)
    archive_dir = _shown(Path(chunks[-1].file_path).parent)
    lines = [
        f"[COMPRESSED HISTORY MANIFEST — DIR: `{archive_dir}`]",
    ]
    if len(chunks) > max_recent:
        older = chunks[:-max_recent]
        lines.append(
            f"- Earlier chunks ({older[0].chunk_name}..{older[-1].chunk_name}): "
            f"{len(older)} chunks covering turns {older[0].turn_start}-{older[-1].turn_end}."
        )

    for ch in chunks[-max_recent:]:
        meta = ch.metadata or {}
        line = f"- `{ch.chunk_name}` (t{ch.turn_start}-{ch.turn_end}, {ch.line_count}L): {ch.summary}"
        extras: list[str] = []
        if meta.get("files"):
            extras.append(f"files={','.join(meta['files'][:4])}")
        if meta.get("errors"):
            extras.append(f"err={meta['errors'][0]}")
        if extras:
            line += f" [{' | '.join(extras)}]"
        lines.append(line)

    lines.append(
        "To recall: search with path=DIR, then read DIR/<chunk> around the line it found."
    )
    return "\n".join(lines)


def _how_many_go(older: list[Any], others: list[Any], size_of: Callable[[list[Any]], int], floor: int, *, fewest: int = 0) -> int:
    """How many of the oldest messages have to go until the rest fits.

    Every one of them makes the chat shorter, so half of what is left is tried each time. One after the other,
    a chat of 1,000 messages stopped the whole app for 13 seconds.
    """
    low, high = min(fewest, len(older)), len(older)
    while low < high:
        middle = (low + high) // 2
        if size_of([*older[middle:], *others]) > floor:
            low = middle + 1
        else:
            high = middle
    return low


def _online_model(config: HarnessConfig, session: SessionInfo) -> LoadedModelInfo | None:
    if session.active_model_id.startswith(PREFIX):
        return known(session.active_model_id)
    return known(session.active_model_id, own_url=service_at(config.custom_url).url)


def _online_context(session: SessionInfo, supplied: int | None, model: LoadedModelInfo | None) -> int | None:
    # A client can request less room, but an old window may still report a larger size.
    reported = model.context_length if model else None
    current = [size for size in (supplied, reported) if size and size > 512]
    return min(current, default=session.online_context_length)


def _manual_units(
    rows: list[StoredMessage], all_turns: bool, keep: int, protect: int | None,
) -> tuple[list[list[StoredMessage]], int]:
    """Return removable units in age order and the minimum number the command should archive."""
    completed = [ms for turn, ms in group_turns(rows) if protect is None or turn < protect]
    if not completed or all_turns:
        return completed, len(completed)
    # Keep the newest question and answer. An assistant call and all its results are indivisible.
    latest = completed.pop()
    last_answer = next((r for r in reversed(latest) if _is_answer(r.message)), None)
    minimum = max(1, len(completed) + 1 - max(1, keep)) if completed else 0
    steps: list[list[StoredMessage]] = []
    for row in latest:
        if row.message.role == "assistant" and row is not last_answer:
            steps.append([row])
        elif row.message.role == "tool" and steps:
            steps[-1].append(row)
    return [*completed, *steps], minimum


def _kept_reason(goal: int, size: int, parts: ContextBreakdown | None, count: int) -> str:
    if size <= goal or not parts:
        return ""
    history = parts.history_tokens + parts.files_tokens + parts.skills_tokens
    reasons = []
    if count:
        messages = "the last message uses" if count == 1 else f"the last {count} messages use"
        reasons.append(f"{messages} {history:,} tokens including attachments")
    if parts.notes_tokens:
        reasons.append(f"saved user text, summaries and notes use {parts.notes_tokens:,} tokens")
    reasons.append(f"system instructions and tools use {parts.system_tokens + parts.tools_tokens:,} tokens")
    return f"Above the {goal:,}-token goal because " + " and ".join(reasons) + "."


def chat_limits(config: HarnessConfig, context_length: int | None, session: SessionInfo | None = None) -> tuple[int, int]:
    """Return from how many tokens on a chat is long, and how short it gets then.

    What the user chose counts, but a chat is always shortened before the context of the model is
    full. A quarter of it stays free for the next message and the answer. Models at a service have a
    limit of their own: they read fast, and most of them ask little for text that they have just read.
    """
    long_from = usual = config.soft_token_cap
    model = _online_model(config, session) if session and session.provider == ProviderType.OPENAI_COMPAT else None
    online = session is not None and session.provider == ProviderType.OPENAI_COMPAT and bool(
        model or session.active_model_id.startswith(PREFIX) or session.online_context_length
    )
    if session and online:
        context_length = _online_context(session, context_length, model)
        long_from = config.online_token_cap or max(usual, model.long_chat if model else 0)
    if isinstance(context_length, int) and context_length > 512:
        long_from = min(long_from, context_length * 3 // 4)
    floor = config.rollover_floor_tokens
    if floor == _STANDARD_FLOOR:  # it fits the standard limit of 10,000. A larger chat keeps the same share
        floor = max(floor, long_from * 28 // 100)
    elif online:
        floor = floor * long_from // usual  # the user chose it for the chats on this computer
    return long_from, min(floor, long_from * 2 // 3)


def context_budget(config: HarnessConfig, context_length: int | None, session: SessionInfo | None = None) -> ContextBudget:
    """Share out the whole window of the model: the room for the answer, and the parts of the chat limit."""
    long_from, floor = chat_limits(config, context_length, session)
    if session is not None and session.provider == ProviderType.OPENAI_COMPAT:
        model = _online_model(config, session)
        if model or session.active_model_id.startswith(PREFIX) or session.online_context_length:
            context_length = _online_context(session, context_length, model)
    return split(long_from, floor, context_length, thoughts_kept=session is not None and keeps_all_thoughts(session))


def strategy_of(config: HarnessConfig, session: SessionInfo) -> AutoStrategy:
    """How a chat shortens itself: its own choice, or the one in the settings.

    With "Remind me first" or "Do nothing" there, the way that was chosen before is no choice any more.
    """
    usual: AutoStrategy = config.auto_rollover_strategy if config.rollover_mode == RolloverMode.AUTO else "archive"
    return session.auto_rollover_strategy or usual


# What the model of a chat sums up by itself. A chat that is being summed up now is never summed up again inside
# that, and when a summary did not bring a message under the limit, the rest of that message only uses the archive
_SUMMING_UP: set[str] = set()
_SUMMED_UP: dict[str, tuple[int, bool]] = {}


# How a summary was written, as the screen and the usage numbers call it
_OUTCOMES: dict[str, Literal["rollover", "fast_compress", "compress"]] = {"": "rollover", "fast": "fast_compress", "llm": "compress"}
_KINDS = {"": "archive", "fast": "fast_compress", "llm": "smart_compress"}


def _with_summary(reason: str, used: str, fallback: str) -> str:
    """Say who wrote the summary, and why it was not the model."""
    if used == "llm":
        return f"The model wrote the summary. {reason}".strip()
    if not fallback:
        return reason
    why = fallback.removeprefix("Used fast 0-LLM summary").strip(" .()") or "no summary"
    instead = "the app wrote a short one itself" if used else "the messages were only archived"
    return f"{reason} Smart compress did not finish ({why}), so {instead}."


def _may_sum_up(session_id: str, turn: int | None, adapter: BaseProviderAdapter | None) -> bool:
    if adapter is None or session_id in _SUMMING_UP:
        return False
    last = _SUMMED_UP.get(session_id)
    return last is None or last[0] != (turn if turn is not None else -1) or last[1]


class ChunkArchiver:
    """Deterministic <10ms rollover and /checkpoint context compression manager."""

    def __init__(self, *, config: HarnessConfig, store: SessionStore) -> None:
        self.config = config
        self.store = store

    async def resolve_context(self, session: SessionInfo, context_length: int | None) -> int | None:
        """Resolve once before a turn or command. Local engines can change size on every load."""
        if session.provider != ProviderType.OPENAI_COMPAT:
            return context_length
        model = _online_model(self.config, session)
        if not (model or session.online_context_length or session.active_model_id.startswith(PREFIX)):
            return context_length
        capacity = _online_context(session, context_length, model)
        # Remember what the service reported even if a client requested a smaller window.
        remember = model.context_length if model and model.context_length and model.context_length > 512 else capacity
        if remember and remember != session.online_context_length:
            await self.store.remember_online_contexts({session.active_model_id: remember})
            session.online_context_length = remember
        return capacity

    async def _manual(
        self, *, session: SessionInfo, layout: WorkspaceLayout, context_length: int | None,
        all_turns: bool, keep_recent_turns: int | None, protect_turn_index: int | None = None,
        preserve_handoff_note: bool = False, mode: Literal["archive", "fast", "llm"] = "archive",
        focus: str = "", adapter: BaseProviderAdapter | None = None, cancel_event: asyncio.Event | None = None,
    ) -> tuple[RolloverOutcome, list[StoredMessage]]:
        """Choose a suffix of complete steps using the prompt the model will actually see."""
        context_length = await self.resolve_context(session, context_length)
        long_from, floor = chat_limits(self.config, context_length, session)
        goal = min(6_000, floor)
        rows = await self.store.get_active_turns(session.id)
        chunks = await self.store.list_archive_chunks(session.id)
        before, breakdown = self._measure(
            session, rows, chunks, handoff_block=session.active_handoff_note,
            active_turn_index=protect_turn_index, long_from=long_from,
        )
        keep = self.config.rollover_keep_recent_turns if keep_recent_turns is None else keep_recent_turns
        units, minimum = _manual_units(rows, all_turns, keep, protect_turn_index)
        if not rows or (not focus.strip() and (not units or (not minimum and before <= goal))):
            note = _kept_reason(goal, before, breakdown, len(rows))
            return RolloverOutcome(
                triggered=False, reason=note or "No older messages to put away.", kept_reason=note,
                before_tokens=before, after_tokens=before, context_breakdown=breakdown,
                manifest=self._manifest(session, chunks, long_from),
            ), []

        raw = await self.store.get_active_turns(session.id, use_compact=False)
        eligible = {r.id for unit in units for r in unit}
        # Leave the latest exchange out of the summary. It stays in the prompt, in chronological order.
        source = [r for r in raw if r.id in eligible] or raw
        # Make one summary before choosing the cut so its actual length counts against the goal.
        summary, fallback = "", ""
        used: Literal["", "fast", "llm"] = ""
        took: list[SummaryUse] = []
        if mode == "fast":
            summary = build_fast_summary(
                source, previous_summary=session.compressed_summary, focus=focus, chat_only=session.chat_only,
            )
            used = "fast"
        elif mode == "llm":
            summary, used, fallback = await synthesize_summary_llm(
                adapter, model_id=session.active_model_id, turns=source, previous_summary=session.compressed_summary,
                focus=focus, chat_only=session.chat_only,
                timeout_s=120.0 if session.provider == ProviderType.OPENAI_COMPAT else 180.0,
                context_length=context_length, detailed=bool(adapter and adapter.is_away(session.active_model_id)),
                session_id=session.id, cancel_event=cancel_event, used=took,
            )

        if used:  # the requirements of the task, word for word, survive every compression
            summary = self._with_requirements(summary, session, layout, context_length)
        handoff = session.active_handoff_note if preserve_handoff_note else ""
        # Project the largest possible file listing once. Re-scanning every tool output at
        # every binary search step is expensive, especially with a long run of file reads.
        seq = await self.store.next_archive_sequence(session.id, kind="rollover")
        preview = self._rollover_record(session, layout, source, seq, manual=True)
        preview.line_count = 9_999_999  # allow for the digits before we write the file

        def split(count: int) -> tuple[list[StoredMessage], list[StoredMessage]]:
            gone = {r.id for unit in units[:count] for r in unit}
            return [r for r in raw if r.id in gone], [r for r in rows if r.id not in gone]

        def size_of(remaining: list[list[StoredMessage]]) -> int:
            moved, kept = split(len(units) - len(remaining))
            projected = chunks
            if moved:
                # Include the new manifest and the user's words in the budget, without writing trial chunks.
                preview.said = [(r.turn_index, r.message.content) for r in moved if r.message.role == "user" and not r.message.name]
                projected = [*chunks, preview]
            return self._estimate_active_tokens(
                session, kept, projected, handoff_block=handoff, compressed_summary=summary or None,
                active_turn_index=protect_turn_index, long_from=long_from,
            )

        count = _how_many_go(units, [], size_of, goal, fewest=minimum)
        moved, kept = split(count)
        saved = None
        if moved:
            saved = await self._put_away(
                session, layout, moved, manual=True, with_last_answer=not any(_is_answer(r.message) for r in kept),
            )
            chunks = await self.store.list_archive_chunks(session.id)
        changes: dict[str, Any] = {"active_handoff_note": handoff, "last_prefix_hash": "", "last_prefix_len": 0}
        if used:
            changes.update(compressed_summary=summary, compressed_summary_mode=used, compressed_summary_updated_at=utc_now_iso())
        session = await self.store.update_session_settings(session.id, **changes)
        SessionStart.forget(layout, session.id)
        after, breakdown = self._measure(
            session, kept, chunks, handoff_block=handoff, active_turn_index=protect_turn_index, long_from=long_from,
        )
        await self.store.update_session_settings(session.id, last_prompt_tokens=after)
        note = _kept_reason(goal, after, breakdown, len(kept))
        label = {"fast": "The app wrote the summary.", "llm": "The model wrote the summary.", "": ""}[used]
        archive = f"Archived {len(moved)} messages to `{saved.chunk_name}`." if saved else ""
        done = RolloverOutcome(
            triggered=True, kind="compress" if used == "llm" else "fast_compress" if used else "rollover",
            reason=" ".join(p for p in (label, archive, fallback, note) if p), kept_reason=note,
            archived_messages=len(moved), turn_start=saved.turn_start if saved else None,
            turn_end=saved.turn_end if saved else None, chunk=saved, before_tokens=before, after_tokens=after,
            manifest=self._manifest(session, chunks, long_from), summary=summary, summary_mode=used,
            fallback_note=fallback, stopped=fallback == STOPPED, context_breakdown=breakdown,
        )
        kind = {"llm": "smart_compress", "fast": "fast_compress", "": "archive"}[used]
        return await self.note(session, done, kind, automatic=False, took=took), moved

    def _with_requirements(self, summary: str, session: SessionInfo, layout: WorkspaceLayout, context_length: int | None) -> str:
        """Put the requirements below a summary. In a small window only as many as have room, and where the others are."""
        path = RuleBook.path_of(layout, session.id)
        budget = context_budget(self.config, context_length, session)
        rest = f"- The others are in `{_shown(path)}`. Read them before you finish"
        return keep_requirements(summary, whole_lines(RuleBook.load(path).card(), budget.limit(budget.requirements), rest))

    def _estimate_active_tokens(
        self,
        session: SessionInfo,
        active_turns: list[StoredMessage],
        chunks: list[ArchiveChunkRecord],
        *,
        handoff_block: str = "",
        compressed_summary: str | None = None,
        active_turn_index: int | None = None,
        long_from: int | None = None,
    ) -> int:
        """Return how many tokens a question with these messages has."""
        return self._measure(
            session,
            active_turns,
            chunks,
            handoff_block=handoff_block,
            compressed_summary=compressed_summary,
            active_turn_index=active_turn_index,
            long_from=long_from,
        )[0]

    def _measure(
        self,
        session: SessionInfo,
        active_turns: list[StoredMessage],
        chunks: list[ArchiveChunkRecord],
        *,
        handoff_block: str = "",
        compressed_summary: str | None = None,
        active_turn_index: int | None = None,
        long_from: int | None = None,
    ) -> tuple[int, ContextBreakdown | None]:
        """Return how many tokens a question with these messages has, and what they are for."""
        long_from = long_from or self.config.soft_token_cap
        layout = WorkspaceLayout(Path(session.workspace_root), self.config.global_config_dir)
        basis = PromptAssembler.basis(self.config, layout, session)
        if compressed_summary is not None:
            basis = {**basis, "compressed_summary": compressed_summary}
        manifest = build_archive_manifest(chunks, chat_only=session.chat_only, long_from=long_from)

        def _count(turns: list[StoredMessage]) -> tuple[int, ContextBreakdown | None]:
            assembled = PromptAssembler.assemble(
                **basis,
                active_messages=[r.message for r in turns],
                archive_manifest=manifest,
                handoff_block=handoff_block,
                thought_letters=letters_for(session, long_from),
            )
            size = token_scale.correct(session.id, session.active_model_id, assembled.estimated_tokens)
            return size, scale_context_breakdown(assembled.breakdown, size, long_from)

        tokens, breakdown = _count(active_turns)
        if session.preserve_thinking and active_turns:
            trimmed, trimmed_count = trim_stale_thinking_turns(
                active_turns,
                active_turn_index=active_turn_index,
                before_tokens=tokens,
                soft_token_cap=long_from,
            )
            if trimmed_count:
                tokens, breakdown = _count(trimmed)
        return tokens, breakdown

    @staticmethod
    def _rollover_record(
        session: SessionInfo, layout: WorkspaceLayout, rows: list[StoredMessage], seq: int, *, manual: bool = False,
    ) -> ArchiveChunkRecord:
        start, end = rows[0].turn_index, rows[-1].turn_index
        name = f"chunk_{seq:03d}_t{start:03d}-t{end:03d}.md"
        meta = extract_chunk_metadata(rows)
        if manual:
            meta["manual"] = True
        return ArchiveChunkRecord(
            session_id=session.id, chunk_name=name, kind="rollover", turn_start=start, turn_end=end,
            file_path=str(layout.session_paths(session.id).archive_dir / name),
            line_count=0, summary=meta["topic"][:72], metadata=meta,
        )

    @staticmethod
    def _write_chunk(
        record: ArchiveChunkRecord, rows: list[StoredMessage], *, note: str = "",
    ) -> list[tuple[int, int, str, str]]:
        md_text, fts_rows = format_turns_markdown(
            rows, kind="checkpoint" if record.kind == "checkpoint" else "rollover",
            chunk_name=record.chunk_name, turn_start=record.turn_start, turn_end=record.turn_end,
            metadata=record.metadata, note=note,
        )
        Path(record.file_path).write_text(md_text, encoding="utf-8")
        record.line_count = len(md_text.splitlines())
        return fts_rows

    def _update_handoff_for_checkpoint(
        self,
        layout: WorkspaceLayout,
        record: ArchiveChunkRecord,
        note: str,
    ) -> None:
        layout.ensure_initialized()
        existing = (
            layout.handoff_path.read_text(encoding="utf-8")
            if layout.handoff_path.exists()
            else "# Workspace Model Handoff\n"
        )
        marker = "\n## Last saved step\n"
        # Notes of an earlier version have the older heading, which this one replaces
        base = existing.split(marker, 1)[0].split("\n## Latest Subtask Checkpoint\n", 1)[0].rstrip()
        meta = record.metadata or {}
        lines = [
            base,
            marker.strip("\n"),
            f"- **Saved messages:** `{record.file_path}` (Turns {record.turn_start}-{record.turn_end}, {record.line_count} lines)",
            f"- **Summary:** {record.summary}",
        ]
        if note.strip():
            lines.append(f"- **Checkpoint Note:** {SecretScrubber.scrub(note.strip())}")
        if meta.get("files"):
            lines.append(f"- **Files:** {', '.join(meta['files'])}")
        if meta.get("errors"):
            lines.append(f"- **Captured Errors:** {' | '.join(meta['errors'])}")
        lines.append("")
        layout.handoff_path.write_text("\n".join(lines), encoding="utf-8")

    async def _offload_oversized_messages(
        self,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        only: set[int],
        protect_latest_user_id: int | None = None,
        long_from: int = 0,
    ) -> tuple[int, ArchiveChunkRecord | None]:
        """Leave only the start and the end of very long messages in the chat. The whole text goes to the disk.

        What is very long depends on the chat. A message of the user is only shortened when it takes a
        quarter of the chat, such as a pasted log, because it is mostly the task.
        """
        raw_turns = await self.store.get_active_turns(session.id, use_compact=False)
        compact_turns = await self.store.get_active_turns(session.id, use_compact=True)
        already_compacted = {
            c.id for r, c in zip(raw_turns, compact_turns, strict=False) if r.message.content != c.message.content
        }

        offloaded = 0
        last_saved: ArchiveChunkRecord | None = None
        paths = layout.session_paths(session.id)
        paths.archive_dir.mkdir(parents=True, exist_ok=True)

        for row in raw_turns:
            if row.id not in only or row.id in already_compacted or row.id == protect_latest_user_id:
                continue
            body = without_animations(row.message.content or "")
            share = long_from // (4 if row.message.role == "user" else 20)
            if estimate_tokens(body) < max(OVERSIZED_MSG_TOKENS, share):
                continue
            seq = await self.store.next_archive_sequence(session.id, kind="offload")
            chunk_name = f"large_{seq:03d}_t{row.turn_index:03d}_m{row.id}.md"
            meta = extract_chunk_metadata([row])
            md_text, fts_rows = format_turns_markdown(
                [row],
                kind="rollover",
                chunk_name=chunk_name,
                turn_start=row.turn_index,
                turn_end=row.turn_index,
                metadata=meta,
                note="Oversized message offloaded cleanly",
            )
            chunk_path = paths.archive_dir / chunk_name
            chunk_path.write_text(md_text, encoding="utf-8")
            line_count = len(md_text.splitlines())
            record = ArchiveChunkRecord(
                session_id=session.id,
                chunk_name=chunk_name,
                kind="offload",
                turn_start=row.turn_index,
                turn_end=row.turn_index,
                file_path=str(chunk_path),
                line_count=line_count,
                summary=f"Offloaded {row.message.role} message ({line_count}L)",
                metadata=meta,
            )
            last_saved = await self.store.save_archive_chunk(record)
            await self.store.index_archive_lines(
                session.id, last_saved.chunk_name, last_saved.file_path, fts_rows
            )
            content_start = next((ln_no for ln_no, _, r_tag, _ in fts_rows if r_tag != "meta"), 1)
            stub = compact_oversized_text(
                body,
                chunk_rel_path=_shown(chunk_path),
                start_line=content_start,
                end_line=line_count,
            )
            await self.store.set_message_compact_content(session.id, row.id, stub)
            offloaded += 1

        return offloaded, last_saved

    async def archive_turns(
        self,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        force: bool = False,
        all_turns: bool = False,
        protect_turn_index: int | None = None,
        keep_recent_turns: int | None = None,
        preserve_handoff_note: bool = False,
        context_length: int | None = None,
    ) -> tuple[RolloverOutcome, list[StoredMessage]]:
        """Losslessly archive older (or all) turns + offload oversized messages.

        Returns `(outcome, raw_turns_affected)` so callers like `/fast-compress` and `/compress`
        can summarize the exact turns that were moved out of hot context.
        """
        if force:
            return await self._manual(
                session=session, layout=layout, context_length=context_length, all_turns=all_turns,
                keep_recent_turns=keep_recent_turns, protect_turn_index=protect_turn_index,
                preserve_handoff_note=preserve_handoff_note,
            )
        long_from, floor = chat_limits(self.config, context_length, session)
        active_turns = await self.store.get_active_turns(session.id, use_compact=True)
        raw_active_turns = await self.store.get_active_turns(session.id, use_compact=False)
        raw_by_id = {r.id: r for r in raw_active_turns}
        chunks = await self.store.list_archive_chunks(session.id)
        before_tokens = self._estimate_active_tokens(
            session,
            active_turns,
            chunks,
            handoff_block=session.active_handoff_note,
            active_turn_index=protect_turn_index,
            long_from=long_from,
        )

        if not active_turns:
            return (
                RolloverOutcome(
                    triggered=False,
                    kind="none",
                    reason="No active messages to archive.",
                    before_tokens=before_tokens,
                    after_tokens=before_tokens,
                    manifest=self._manifest(session, chunks, long_from),
                ),
                [],
            )

        if before_tokens <= long_from:
            return (
                RolloverOutcome(
                    triggered=False,
                    kind="none",
                    reason="Hot prompt is within soft token cap.",
                    before_tokens=before_tokens,
                    after_tokens=before_tokens,
                    manifest=self._manifest(session, chunks, long_from),
                ),
                [],
            )

        if session.rollover_mode == RolloverMode.OFF:
            return (
                RolloverOutcome(
                    triggered=False,
                    kind="none",
                    reason="Auto-rollover is OFF.",
                    before_tokens=before_tokens,
                    after_tokens=before_tokens,
                    manifest=self._manifest(session, chunks, long_from),
                ),
                [],
            )

        if session.rollover_mode == RolloverMode.ASK:
            return (
                RolloverOutcome(
                    triggered=False,
                    kind="suggested",
                    reason=(
                        f"The chat has about {before_tokens:,} tokens, more than the limit of {long_from:,}. "
                        "Shorten it with /archive, /compress fast or /compress."
                    ),
                    before_tokens=before_tokens,
                    after_tokens=before_tokens,
                    manifest=self._manifest(session, chunks, long_from),
                ),
                [],
            )

        groups = group_turns(active_turns)
        keep_n = (
            0
            if all_turns
            else (
                keep_recent_turns
                if keep_recent_turns is not None
                else self.config.rollover_keep_recent_turns
            )
        )

        def size_of(kept: list[tuple[int, list[StoredMessage]]]) -> int:
            return self._estimate_active_tokens(
                session,
                [r for _, ms in kept for r in ms],
                chunks,
                handoff_block=session.active_handoff_note,
                active_turn_index=protect_turn_index,
                long_from=long_from,
            )

        # The message that is being answered always stays
        current = [] if protect_turn_index is None else [g for g in groups if g[0] >= protect_turn_index]
        older = groups[: len(groups) - len(current)]
        if all_turns:
            recent_n = 0
        elif current:
            recent_n = max(0, keep_n - len(current)) if len(older) > keep_n else 0
        else:
            recent_n = min(keep_n, len(older) - 1) if len(older) > 1 else 1
        rest, recent = older[: len(older) - recent_n], older[len(older) - recent_n :]
        # By itself, the app only goes as far as it has to
        away = len(rest) if all_turns else _how_many_go(rest, [*recent, *current], size_of, floor, fewest=1)
        going: list[tuple[int, list[StoredMessage]]] = rest[:away]
        kept = [*rest[away:], *recent, *current]

        # What stays can still be too long. Then very long messages go first, and only their start stays
        offloaded_count = 0
        offloaded_chunk: ArchiveChunkRecord | None = None
        if kept and (not going or size_of(kept) > floor):
            offloaded_count, offloaded_chunk = await self._offload_oversized_messages(
                session=session,
                layout=layout,
                only={r.id for _, ms in kept for r in ms},
                protect_latest_user_id=next(
                    (r.id for _, ms in reversed(current) for r in reversed(ms) if r.message.role == "user"), None
                ),
                long_from=long_from,
            )
            if offloaded_count:
                shorter = {r.id: r for r in await self.store.get_active_turns(session.id, use_compact=True)}
                kept = [(t, [shorter.get(r.id, r) for r in ms]) for t, ms in kept]
        # Then whole messages, the oldest first. One message can hold fifty steps and be the whole chat
        away = _how_many_go(kept[: len(kept) - len(current)], current, size_of, floor)
        going, kept = [*going, *kept[:away]], kept[away:]

        archived_raw = [raw_by_id.get(r.id, r) for _, ms in going for r in ms]
        saved_chunk: ArchiveChunkRecord | None = None
        t_start: int | None = None
        t_end: int | None = None
        if archived_raw:
            t_start = archived_raw[0].turn_index
            t_end = archived_raw[-1].turn_index
            stays = any(_is_answer(r.message) for _, ms in kept for r in ms)
            saved_chunk = await self._put_away(session, layout, archived_raw, with_last_answer=not stays)

        if not archived_raw and offloaded_count == 0:
            return (
                RolloverOutcome(
                    triggered=False,
                    kind="none",
                    reason="Too few completed older turns to archive safely.",
                    before_tokens=before_tokens,
                    after_tokens=before_tokens,
                    manifest=self._manifest(session, chunks, long_from),
                ),
                [],
            )

        update_kwargs: dict[str, Any] = {
            "last_prefix_hash": "",
            "last_prefix_len": 0,
        }
        if not preserve_handoff_note:
            update_kwargs["active_handoff_note"] = ""
        await self.store.update_session_settings(session.id, **update_kwargs)
        SessionStart.forget(layout, session.id)

        new_active = await self.store.get_active_turns(session.id, use_compact=True)
        new_chunks = await self.store.list_archive_chunks(session.id)
        after_tokens, breakdown = self._measure(
            session,
            new_active,
            new_chunks,
            handoff_block=session.active_handoff_note if preserve_handoff_note else "",
            active_turn_index=protect_turn_index,
            long_from=long_from,
        )
        reason_parts: list[str] = []
        if saved_chunk is not None and t_start is not None and t_end is not None:
            reason_parts.append(f"Archived turns {t_start}-{t_end} to `{saved_chunk.chunk_name}`.")
        if offloaded_count:
            reason_parts.append(f"Offloaded {offloaded_count} oversized message(s) to disk.")
        await self.store.update_session_settings(session.id, last_prompt_tokens=after_tokens)
        return (
            RolloverOutcome(
                triggered=True,
                kind="rollover",
                reason=" ".join(reason_parts),
                archived_messages=len(archived_raw),
                offloaded_messages=offloaded_count,
                turn_start=t_start,
                turn_end=t_end,
                before_tokens=before_tokens,
                after_tokens=after_tokens,
                chunk=saved_chunk or offloaded_chunk,
                manifest=self._manifest(session, new_chunks, long_from),
                context_breakdown=breakdown,
            ),
            archived_raw or raw_active_turns,
        )

    async def will_sum_up(
        self, session: SessionInfo, adapter: BaseProviderAdapter | None, turn_index: int, *, steps: bool = False, context_length: int | None = None
    ) -> bool:
        """Whether the model is asked for a summary now, which can take minutes, so that the screen can say it before.

        It sums up the messages before `turn_index`, or with `steps` the first steps of that message itself.
        """
        smart = session.rollover_mode == RolloverMode.AUTO and strategy_of(self.config, session) == "smart_compress"
        if not smart or not _may_sum_up(session.id, turn_index, adapter):
            return False
        rows = await self.store.get_active_turns(session.id, use_compact=True)
        if steps:
            return sum(r.turn_index == turn_index and r.message.role == "assistant" for r in rows) > _LAST_STEPS
        if not any(r.turn_index < turn_index for r in rows):
            return False
        long_from, _ = chat_limits(self.config, context_length, session)
        size = self._estimate_active_tokens(
            session, rows, await self.store.list_archive_chunks(session.id), handoff_block=session.active_handoff_note,
            active_turn_index=turn_index, long_from=long_from,
        )
        return size > long_from

    async def put_away_steps(
        self, *, session: SessionInfo, layout: WorkspaceLayout, turn_index: int, context_length: int | None = None, report: str = "",
        adapter: BaseProviderAdapter | None = None, cancel_event: asyncio.Event | None = None,
    ) -> RolloverOutcome:
        """Take the oldest steps out of a message that is still being answered.

        One message can have sixty steps, and each of them can write a whole file. What the user wrote stays,
        with a few lines about what was done, because the model cannot see it any more. With Fast Compress the app
        adds a summary of these steps, and with Smart Compress the model writes it. With a `report`, all steps go,
        and it stands in their place.
        """
        long_from, floor = chat_limits(self.config, context_length, session)
        rows = await self.store.get_active_turns(session.id, use_compact=True)
        chunks = await self.store.list_archive_chunks(session.id)
        asked = next((r for r in rows if r.turn_index == turn_index and r.message.role == "user"), None)
        steps: list[list[StoredMessage]] = []  # what the model wrote, with the results of its calls
        for row in rows:
            if row.turn_index != turn_index:
                continue
            if row.message.role == "assistant":
                steps.append([row])
            elif steps:
                steps[-1].append(row)

        def size(without: set[int]) -> int:
            left = [r for r in rows if r.id not in without]
            return self._estimate_active_tokens(
                session, left, chunks, handoff_block=session.active_handoff_note, active_turn_index=turn_index, long_from=long_from
            )

        before = size(set())
        older = steps if report else steps[:-_LAST_STEPS]
        away = len(older) if report else _how_many_go(older, [], lambda kept: size({r.id for step in older[: len(older) - len(kept)] for r in step}), floor, fewest=1)
        gone = {r.id for step in older[:away] for r in step}
        if asked is None or not gone:
            return RolloverOutcome(triggered=False, before_tokens=before, after_tokens=before)
        raw = await self.store.get_active_turns(session.id, use_compact=False)
        going = [r for r in raw if r.id in gone]
        saved = await self._put_away(session, layout, going)

        everything = await self.store.get_all_messages(session.id, include_archived=True)
        still_here = {r.id for r in rows} - gone
        all_gone = [r for r in everything if r.turn_index == turn_index and r.id not in still_here]
        listed = f"- The list of these steps is in `{_shown(Path(saved.file_path))}`"
        plain = f"{report}\n{listed}" if report else "\n".join([_STEPS_HEAD, *steps_done(all_gone), listed])
        before_it, _, note_before = asked.message.skill_note.partition(_STEPS_HEAD)
        summary = "" if report else note_before.partition(_STEPS_SUMMARY)[2].strip()  # of the steps that went before

        async def say(summed_up: str) -> None:
            note = f"{plain}\n{_STEPS_SUMMARY}\n{summed_up}" if summed_up else plain
            await self.store.set_note(asked.id, f"{before_it.rstrip()}\n\n{note}".strip(), asked.message.sources)

        # First without a new summary: whatever ends the work on it, the model knows what was put away
        await say(summary)
        strategy = "archive" if report else strategy_of(self.config, session)
        used: Literal["", "fast", "llm"] = ""
        fallback = ""
        took: list[SummaryUse] = []
        if strategy == "fast_compress":
            summary, used = card_of_steps(all_gone), "fast"
        elif strategy == "smart_compress" and _may_sum_up(session.id, turn_index, adapter):
            assert adapter is not None
            card, mode, fallback = await self._ask_for_summary(
                session, adapter, [asked, *going], took, previous=summary, context_length=context_length, cancel_event=cancel_event
            )
            if mode == "llm" or fallback != STOPPED:
                summary, used = card, mode
        if used:
            await say(summary)
        await self.store.update_session_settings(session.id, last_prefix_hash="", last_prefix_len=0)

        chunks = await self.store.list_archive_chunks(session.id)
        after, breakdown = self._measure(
            session,
            await self.store.get_active_turns(session.id, use_compact=True),
            chunks,
            handoff_block=session.active_handoff_note,
            active_turn_index=turn_index,
            long_from=long_from,
        )
        await self.store.update_session_settings(session.id, last_prompt_tokens=after)
        if used == "llm" or fallback:
            # One that made little room would be asked for again after the next step or two
            _SUMMED_UP[session.id] = (turn_index, used == "llm" and after <= long_from * 3 // 5)
        reason = f"Put {len(gone)} earlier messages of this answer into `{saved.chunk_name}`."
        done = RolloverOutcome(
            triggered=True,
            kind=_OUTCOMES[used],
            reason=_with_summary(reason, used, fallback),
            summary=summary if used else "",
            summary_mode=used,
            fallback_note=fallback,
            stopped=fallback == STOPPED,
            archived_messages=len(gone),
            turn_start=turn_index,
            turn_end=turn_index,
            before_tokens=before,
            after_tokens=after,
            chunk=saved,
            manifest=self._manifest(session, chunks, long_from),
            context_breakdown=breakdown,
        )
        return await self.note(session, done, _KINDS[used], automatic=True, took=took)

    async def _ask_for_summary(
        self, session: SessionInfo, adapter: BaseProviderAdapter, turns: list[StoredMessage], took: list[SummaryUse], *, previous: str,
        context_length: int | None, cancel_event: asyncio.Event | None,
    ) -> tuple[str, Literal["llm", "fast"], str]:
        """Let the model of the chat sum up, once. When it does not, this returns the card that the app wrote, and why."""
        _SUMMING_UP.add(session.id)
        try:
            return await synthesize_summary_llm(
                adapter, model_id=session.active_model_id, turns=turns, previous_summary=previous,
                chat_only=session.chat_only, timeout_s=120.0 if session.provider == ProviderType.OPENAI_COMPAT else 180.0,
                context_length=context_length, detailed=adapter.is_away(session.active_model_id),
                session_id=session.id, cancel_event=cancel_event, may_load=True, used=took,
            )
        finally:
            _SUMMING_UP.discard(session.id)

    @staticmethod
    def _manifest(session: SessionInfo, chunks: list[ArchiveChunkRecord], long_from: int) -> str:
        return build_archive_manifest(chunks, chat_only=session.chat_only, long_from=long_from)

    async def _put_away(
        self, session: SessionInfo, layout: WorkspaceLayout, rows: list[StoredMessage], *, with_last_answer: bool = False, manual: bool = False
    ) -> ArchiveChunkRecord:
        """Write messages to the disk, make them searchable, and take them out of the chat."""
        seq = await self.store.next_archive_sequence(session.id, kind="rollover")
        t_start, t_end = rows[0].turn_index, rows[-1].turn_index
        record = self._rollover_record(session, layout, rows, seq, manual=manual)
        fts_rows = self._write_chunk(record, rows)
        if with_last_answer:
            answer = next((without_animations(r.message.content).strip() for r in reversed(rows) if _is_answer(r.message)), "")
            record.metadata["last_answer"] = SecretScrubber.scrub(answer)[:6_000]
        saved = await self.store.save_archive_chunk(record)
        await self.store.index_archive_lines(session.id, saved.chunk_name, saved.file_path, fts_rows)
        await self.store.mark_messages_archived(session.id, [r.id for r in rows])
        TranscriptLogger.append_marker(
            layout.session_paths(session.id).transcript_path,
            "rollover",
            {"chunk_name": saved.chunk_name, "turn_start": t_start, "turn_end": t_end, "archived_messages": len(rows)},
        )
        return saved

    async def fast_compress(
        self,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        focus: str = "",
        all_turns: bool = False,
        keep_recent_turns: int | None = None,
        protect_turn_index: int | None = None,
        preserve_handoff_note: bool = False,
        context_length: int | None = None,
        by_itself: bool = False,
    ) -> RolloverOutcome:
        """Option A (`/fast-compress`): 0-LLM deterministic State Card + lossless archive.

        When the app does it `by_itself`, it only goes as far as the user has set. The command puts all away that it can.
        """
        if not by_itself:
            outcome, _ = await self._manual(
                session=session, layout=layout, context_length=context_length, all_turns=all_turns,
                keep_recent_turns=keep_recent_turns, protect_turn_index=protect_turn_index,
                preserve_handoff_note=preserve_handoff_note, mode="fast", focus=focus,
            )
            return outcome
        long_from, _ = chat_limits(self.config, context_length, session)
        raw_before = await self.store.get_active_turns(session.id, use_compact=False)
        if not raw_before and not session.compressed_summary:
            chunks = await self.store.list_archive_chunks(session.id)
            toks = self._estimate_active_tokens(session, [], chunks, long_from=long_from)
            return RolloverOutcome(
                triggered=False,
                kind="none",
                reason="No active messages to compress.",
                before_tokens=toks,
                after_tokens=toks,
                manifest=self._manifest(session, chunks, long_from),
            )

        chunks_before = await self.store.list_archive_chunks(session.id)
        active_compact_before = await self.store.get_active_turns(session.id, use_compact=True)
        before_tokens = self._estimate_active_tokens(
            session,
            active_compact_before,
            chunks_before,
            handoff_block=session.active_handoff_note,
            active_turn_index=protect_turn_index,
            long_from=long_from,
        )

        arch_out, affected_turns = await self.archive_turns(
            session=session,
            layout=layout,
            force=False,
            all_turns=all_turns,
            protect_turn_index=protect_turn_index,
            keep_recent_turns=keep_recent_turns,
            preserve_handoff_note=preserve_handoff_note,
            context_length=context_length,
        )
        if not arch_out.triggered and not focus.strip():
            return arch_out  # a summary of what is still in the chat would only make it longer
        if not arch_out.archived_messages and session.compressed_summary and not focus.strip():
            # Only long messages were shortened, and their whole text is on the disk. The summary would say the same again
            return await self.note(session, arch_out, "archive", automatic=True)
        turns_to_summarize = affected_turns or raw_before
        summary = build_fast_summary(
            turns_to_summarize,
            previous_summary=session.compressed_summary,
            focus=focus,
            chat_only=session.chat_only,
        )
        summary = self._with_requirements(summary, session, layout, context_length)
        now_iso = utc_now_iso()
        updated_session = await self.store.update_session_settings(
            session.id,
            compressed_summary=summary,
            compressed_summary_mode="fast",
            compressed_summary_updated_at=now_iso,
            last_prefix_hash="",
            last_prefix_len=0,
        )
        SessionStart.forget(layout, session.id)
        new_active = await self.store.get_active_turns(session.id, use_compact=True)
        new_chunks = await self.store.list_archive_chunks(session.id)
        after_tokens, breakdown = self._measure(
            updated_session,
            new_active,
            new_chunks,
            handoff_block=updated_session.active_handoff_note if preserve_handoff_note else "",
            compressed_summary=summary,
            active_turn_index=protect_turn_index,
            long_from=long_from,
        )
        manifest = self._manifest(session, new_chunks, long_from)
        base_reason = arch_out.reason if arch_out.triggered else "Built 0-LLM State Card for active chat."
        await self.store.update_session_settings(session.id, last_prompt_tokens=after_tokens)
        done = RolloverOutcome(
            triggered=True,
            kind="fast_compress",
            reason=f"Fast-compressed session (0 LLM). {base_reason}".strip(),
            archived_messages=arch_out.archived_messages,
            offloaded_messages=arch_out.offloaded_messages,
            turn_start=arch_out.turn_start,
            turn_end=arch_out.turn_end,
            before_tokens=before_tokens,
            after_tokens=after_tokens,
            chunk=arch_out.chunk,
            manifest=manifest,
            summary=summary,
            summary_mode="fast",
            context_breakdown=breakdown,
        )
        return await self.note(session, done, "fast_compress", automatic=True)

    async def llm_compress(
        self,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        adapter: BaseProviderAdapter | None,
        focus: str = "",
        all_turns: bool = False,
        keep_recent_turns: int | None = None,
        context_length: int | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> RolloverOutcome:
        """Option B (`/compress`): 2-Stage Hybrid low-budget LLM summary + lossless archive."""
        outcome, _ = await self._manual(
            session=session, layout=layout, context_length=context_length, all_turns=all_turns,
            keep_recent_turns=keep_recent_turns, mode="llm", focus=focus, adapter=adapter, cancel_event=cancel_event,
        )
        return outcome

    async def compress_turns(
        self,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        force: bool = False,
        protect_turn_index: int | None = None,
        keep_recent_turns: int | None = None,
        preserve_handoff_note: bool = False,
        context_length: int | None = None,
        adapter: BaseProviderAdapter | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> RolloverOutcome:
        """Archive oldest active turn groups down toward `rollover_floor_tokens` (~2.8k).

        When triggered automatically (`force=False`), the chat's choice of how to shorten counts: Fast Compress also
        updates the deterministic 0-LLM State Card, and Smart Compress has the `adapter` of the chat sum the archived
        messages up. Archive and Fast Compress never ask a model.
        """
        strategy = strategy_of(self.config, session)
        if not force and strategy != "archive" and session.rollover_mode == RolloverMode.AUTO:
            long_from, _ = chat_limits(self.config, context_length, session)
            active_turns = await self.store.get_active_turns(session.id, use_compact=True)
            chunks = await self.store.list_archive_chunks(session.id)
            est = self._estimate_active_tokens(
                session,
                active_turns,
                chunks,
                handoff_block=session.active_handoff_note,
                active_turn_index=protect_turn_index,
                long_from=long_from,
            )
            ways = dict(
                session=session,
                layout=layout,
                keep_recent_turns=keep_recent_turns,
                protect_turn_index=protect_turn_index,
                preserve_handoff_note=preserve_handoff_note,
                context_length=context_length,
            )
            if active_turns and est > long_from:
                if strategy == "smart_compress" and _may_sum_up(session.id, protect_turn_index, adapter):
                    assert adapter is not None
                    return await self._sum_up_by_itself(**ways, adapter=adapter, cancel_event=cancel_event, long_from=long_from)
                if strategy == "fast_compress":
                    return await self.fast_compress(**ways, by_itself=True)
        outcome, _ = await self.archive_turns(
            session=session,
            layout=layout,
            force=force,
            protect_turn_index=protect_turn_index,
            keep_recent_turns=keep_recent_turns,
            preserve_handoff_note=preserve_handoff_note,
            context_length=context_length,
        )
        return outcome if force else await self.note(session, outcome, "archive", automatic=True)

    async def _sum_up_by_itself(
        self,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        adapter: BaseProviderAdapter,
        cancel_event: asyncio.Event | None,
        keep_recent_turns: int | None,
        protect_turn_index: int | None,
        preserve_handoff_note: bool,
        context_length: int | None,
        long_from: int,
    ) -> RolloverOutcome:
        """Automatic Smart Compress: the older messages go to the archive first, then the model of the chat sums them up.

        Only messages that were just put away are summed up, together with the summary before. When the model fails,
        the card that the app wrote takes its place, or the next summaries would never hear of these messages. When
        the user stops it, everything stays in the archive and the summary before stays as it was.
        """
        arch_out, moved = await self.archive_turns(
            session=session,
            layout=layout,
            protect_turn_index=protect_turn_index,
            keep_recent_turns=keep_recent_turns,
            preserve_handoff_note=preserve_handoff_note,
            context_length=context_length,
        )
        if not arch_out.archived_messages:  # nothing new to sum up
            return await self.note(session, arch_out, "archive", automatic=True)
        took: list[SummaryUse] = []
        summary, used, fallback = await self._ask_for_summary(
            session, adapter, moved, took, previous=session.compressed_summary, context_length=context_length, cancel_event=cancel_event
        )
        turn = protect_turn_index if protect_turn_index is not None else -1
        if fallback == STOPPED:
            _SUMMED_UP[session.id] = (turn, False)
            arch_out.reason = _with_summary(arch_out.reason, "", fallback)
            arch_out.fallback_note, arch_out.stopped = fallback, True
            return await self.note(session, arch_out, "archive", automatic=True, took=took)
        summary = self._with_requirements(summary, session, layout, context_length)
        updated = await self.store.update_session_settings(
            session.id, compressed_summary=summary, compressed_summary_mode=used,
            compressed_summary_updated_at=utc_now_iso(), last_prefix_hash="", last_prefix_len=0,
        )
        SessionStart.forget(layout, session.id)
        chunks = await self.store.list_archive_chunks(session.id)
        after, breakdown = self._measure(
            updated, await self.store.get_active_turns(session.id, use_compact=True), chunks,
            handoff_block=updated.active_handoff_note if preserve_handoff_note else "",
            active_turn_index=protect_turn_index, long_from=long_from,
        )
        await self.store.update_session_settings(session.id, last_prompt_tokens=after)
        _SUMMED_UP[session.id] = (turn, used == "llm" and after <= long_from)
        outcome = arch_out.model_copy(
            update={
                "kind": _OUTCOMES[used], "reason": _with_summary(arch_out.reason, used, fallback), "fallback_note": fallback,
                "after_tokens": after, "summary": summary, "summary_mode": used, "context_breakdown": breakdown,
                "manifest": self._manifest(session, chunks, long_from),
            }
        )
        return await self.note(session, outcome, _KINDS[used], automatic=True, took=took)

    async def note(
        self, session: SessionInfo, outcome: RolloverOutcome, kind: str, *, automatic: bool, took: list[SummaryUse] | None = None
    ) -> RolloverOutcome:
        """Record how the chat was shortened, and its size before and after, for the usage numbers."""
        outcome.automatic = automatic
        if outcome.triggered:
            await self.store.add_shortening(
                session.id, kind=kind, tokens_before=outcome.before_tokens, tokens_after=outcome.after_tokens,
                automatic=automatic, chunk_name=outcome.chunk.chunk_name if outcome.chunk else "",
                summary_use=took[0] if took else None,
            )
        return outcome

    async def checkpoint(
        self,
        *,
        session: SessionInfo,
        layout: WorkspaceLayout,
        note: str = "",
        context_length: int | None = None,
    ) -> RolloverOutcome:
        """Archive completed subtask turns cleanly into `task_NNN.md` and reset hot prompt."""
        context_length = await self.resolve_context(session, context_length)
        long_from, _ = chat_limits(self.config, context_length, session)
        active_turns = await self.store.get_active_turns(session.id)
        chunks = await self.store.list_archive_chunks(session.id)
        before_tokens = self._estimate_active_tokens(
            session,
            active_turns,
            chunks,
            handoff_block=session.active_handoff_note,
            long_from=long_from,
        )

        if not active_turns and not (chunks and session.compressed_summary):
            return RolloverOutcome(
                triggered=False,
                kind="none",
                reason="No active turns to checkpoint.",
                before_tokens=before_tokens,
                after_tokens=before_tokens,
                manifest=self._manifest(session, chunks, long_from),
            )

        seq = await self.store.next_archive_sequence(session.id, kind="checkpoint")
        # After /compress all the messages are already on disk. A checkpoint still
        # marks the end of this task so neither its summary nor its user text carries over.
        t_start = active_turns[0].turn_index if active_turns else chunks[-1].turn_end
        t_end = active_turns[-1].turn_index if active_turns else t_start
        chunk_name = f"task_{seq:03d}_t{t_start:03d}-t{t_end:03d}.md"

        raw = await self.store.get_active_turns(session.id, use_compact=False)
        meta = extract_chunk_metadata(raw)
        topic = meta["topic"]
        record = ArchiveChunkRecord(
            session_id=session.id, chunk_name=chunk_name, kind="checkpoint", turn_start=t_start, turn_end=t_end,
            file_path=str(layout.session_paths(session.id).archive_dir / chunk_name), line_count=0,
            summary=f"{SecretScrubber.scrub(note.strip())[:72]} ({topic[:40]})" if note.strip() else topic[:72],
            metadata=meta,
        )
        fts_rows = self._write_chunk(record, raw, note=note)
        saved = await self.store.save_archive_chunk(record)
        await self.store.index_archive_lines(
            session.id, saved.chunk_name, saved.file_path, fts_rows
        )
        await self.store.mark_messages_archived(session.id, [r.id for r in active_turns])
        self._update_handoff_for_checkpoint(layout, saved, note)
        session = await self.store.update_session_settings(
            session.id,
            active_handoff_note="",
            compressed_summary="",
            compressed_summary_mode="",
            compressed_summary_updated_at="",
            last_prefix_hash="",
            last_prefix_len=0,
        )

        SessionStart.forget(layout, session.id)
        paths = layout.session_paths(session.id)
        TranscriptLogger.append_marker(
            paths.transcript_path,
            "checkpoint",
            {
                "chunk_name": saved.chunk_name,
                "turn_start": t_start,
                "turn_end": t_end,
                "note": note,
            },
        )

        new_chunks = await self.store.list_archive_chunks(session.id)
        after_tokens, breakdown = self._measure(session, [], new_chunks, long_from=long_from)
        manifest = self._manifest(session, new_chunks, long_from)
        await self.store.update_session_settings(session.id, last_prompt_tokens=after_tokens)
        return RolloverOutcome(
            triggered=True,
            kind="checkpoint",
            reason=f"Checkpointed turns {t_start}-{t_end} into `{saved.chunk_name}`.",
            archived_messages=len(active_turns),
            turn_start=t_start,
            turn_end=t_end,
            before_tokens=before_tokens,
            after_tokens=after_tokens,
            chunk=saved,
            manifest=manifest,
            context_breakdown=breakdown,
        )


def trim_stale_thinking_turns(
    turns: list[StoredMessage],
    *,
    active_turn_index: int | None,
    before_tokens: int,
    soft_token_cap: int,
    threshold_ratio: float = 0.80,
) -> tuple[list[StoredMessage], int]:
    """Strip thinking traces from older completed turns once hot prompt nears soft cap."""
    trigger_tokens = int(soft_token_cap * threshold_ratio)
    if before_tokens <= trigger_tokens or not turns:
        return turns, 0
    cutoff_turn = (
        active_turn_index
        if active_turn_index is not None
        else max(r.turn_index for r in turns)
    )
    trimmed_count = 0
    out: list[StoredMessage] = []
    for row in turns:
        if (
            row.turn_index < cutoff_turn
            and row.message.role == "assistant"
            and row.message.thinking.strip()
        ):
            out.append(
                row.model_copy(
                    update={"message": row.message.model_copy(update={"thinking": ""})}
                )
            )
            trimmed_count += 1
        else:
            out.append(row)
    return (out if trimmed_count else turns), trimmed_count


def _prune_key(index: int, msg: ChatMessage) -> str:
    return msg.tool_call_id or f"idx_{index}"


def apply_pruned_tool_stubs(
    messages: list[ChatMessage],
    pruned_stubs: dict[str, str],
) -> list[ChatMessage]:
    """Return message list with previously pruned tool results swapped for compact stubs.

    A result that repeats an earlier one points back to it first, so a stub for the earlier one does not
    bring the whole text back in the later one.
    """
    messages = same_results(messages)
    if not pruned_stubs:
        return messages
    out: list[ChatMessage] = []
    for idx, msg in enumerate(messages):
        if msg.role == "tool":
            key = _prune_key(idx, msg)
            stub = pruned_stubs.get(key)
            if stub is not None:
                out.append(msg.model_copy(update={"content": stub}))
                continue
        out.append(msg)
    return out


def prune_intra_turn_tool_outputs(
    *,
    messages: list[ChatMessage],
    pruned_stubs: dict[str, str],
    scratch_dir: Path,
    turn_index: int,
    before_tokens: int,
    soft_token_cap: int,
    target_floor_tokens: int,
    keep_recent_tools: int = 2,
) -> tuple[list[ChatMessage], RolloverOutcome | None]:
    """Offload older oversized tool results within an active multi-step turn to scratch."""
    if before_tokens <= soft_token_cap:
        return messages, None

    tool_indices = [i for i, m in enumerate(messages) if m.role == "tool"]
    if len(tool_indices) <= keep_recent_tools:
        return messages, None

    protect_from = tool_indices[-keep_recent_tools]
    candidates: list[int] = []
    for i in tool_indices:
        if i >= protect_from:
            break
        key = _prune_key(i, messages[i])
        if key not in pruned_stubs and len(messages[i].content or "") > 350:
            candidates.append(i)

    if not candidates:
        return messages, None

    scratch_path = scratch_dir / f"turn_{turn_index:03d}_tool_cache.md"
    scratch_path.parent.mkdir(parents=True, exist_ok=True)
    existing_lines = (
        len(scratch_path.read_text(encoding="utf-8").splitlines())
        if scratch_path.exists()
        else 0
    )
    cursor_line = existing_lines + 1
    appended_blocks: list[str] = []
    est_tokens = before_tokens
    pruned_count = 0

    for i in candidates:
        msg = messages[i]
        raw_body = SecretScrubber.scrub(msg.content or "")
        raw_lines = raw_body.splitlines() or [""]
        header = f"## {msg.name or 'tool'} ({_prune_key(i, msg)})"
        block_lines = [header, *raw_lines, ""]
        content_start = cursor_line + 1
        content_end = content_start + len(raw_lines) - 1
        cursor_line += len(block_lines)
        appended_blocks.append("\n".join(block_lines))

        stub = (
            f"[Pruned {msg.name or 'tool'} ({len(raw_body):,} chars, {len(raw_lines)}L) "
            f"-> {_shown(scratch_path)} lines {content_start}-{content_end}; read it if needed]"
        )
        key = _prune_key(i, msg)
        pruned_stubs[key] = stub
        pruned_count += 1
        saved_tok = max(0, estimate_tokens(msg.content) - estimate_tokens(stub))
        est_tokens = max(0, est_tokens - saved_tok)
        if est_tokens <= target_floor_tokens:
            break

    if not pruned_count:
        return messages, None

    with scratch_path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(appended_blocks))

    updated_msgs = apply_pruned_tool_stubs(messages, pruned_stubs)
    outcome = RolloverOutcome(
        triggered=True,
        kind="rollover",
        reason=(
            f"Pruned {pruned_count} earlier tool output(s) in current turn to `{scratch_path.name}`."
        ),
        archived_messages=pruned_count,
        turn_start=turn_index,
        turn_end=turn_index,
        before_tokens=before_tokens,
        after_tokens=est_tokens,
    )
    return updated_msgs, outcome
