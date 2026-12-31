"""Deterministic 0-LLM State Card (`/fast-compress`) and 2-Stage Hybrid LLM `/compress`.

Stage 1 (`build_pre_shrink_digest` + `build_fast_summary`) runs in <20 ms with 0 LLM tokens:
  - strips thinking traces and conversational filler
  - collapses tool results to 1-line outcomes and tracks resolved vs. unresolved errors
  - reduces long code blocks to signatures
  - scores key sentences via pure-stdlib TF-IDF + decision/number/focus boosts
  - merges rolling summaries cleanly without losing earlier goals or non-superseded constraints

Stage 2 (`synthesize_summary_llm`) runs ONE low-budget LLM pass over Stage 1's pre-shrunk digest
(`reasoning_mode=FAST`, `temperature=0.1`, `max_tokens=450`, `tools=[]`, `cache_prompt=False`)
and automatically falls back to Stage 1 if no model is loaded, offline, or times out.
"""

from __future__ import annotations

import asyncio
import math
import re
import time
from collections import Counter
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, Literal

from harnass.config import ReasoningMode
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.old_animations import without_animations
from harnass.engine.prompt import estimate_tokens
from harnass.engine.tool_schemas import tool_name
from harnass.models import (
    ACT_NOW,
    AGENTS_RESULT,
    CRAFT_REVIEW,
    FRESH_START,
    JOB_CHECK,
    JOB_GOAL,
    JOB_TASK,
    TEST_CHECK,
    StoredMessage,
    SummaryUse,
)
from harnass.providers.base import BaseProviderAdapter, ProviderError, ProviderRequest
from harnass.scrubber import SecretScrubber
from harnass.storage.transcript import words_of


OVERSIZED_MSG_TOKENS = 1_500

_DECISION_RE = re.compile(
    r"\b(?:must|never|always|don't|do not|instead|prefer|decided|agreed|constraint|"
    r"important|rule|avoid|keep|enforce|require|ensure|switch(?:ed)? to|use only|port|deadline|version)\b",
    re.IGNORECASE,
)
_CODE_FENCE_RE = re.compile(r"(`{3,}|~{3,})([^\n`~]*)\n([\s\S]*?)\n\1", re.MULTILINE)
_SIG_LINE_RE = re.compile(
    r"^\s*(?:async\s+def|def|class|function|export\s+(?:default\s+)?(?:async\s+)?(?:function|class|interface|type|const)|"
    r"interface|struct|enum|fn|pub\s+fn|CREATE\s+TABLE)\s+([A-Za-z_][A-Za-z0-9_]*)",
)
_FILLER_RE = re.compile(
    r"^(?:sure|certainly|of course|let me (?:check|look|read|inspect|run)|"
    r"i(?:'ll| will) (?:check|look|read|inspect|now)|here(?:'s| is) (?:the|what)|"
    r"great question|happy to help)[!.,:\s]*$",
    re.IGNORECASE,
)
# How a model talks to itself while it works. That is no decision
_THINKS_ALOUD = re.compile(
    r"(?:let me|let's|actually|wait|hmm|so\b|but\b|now\b|first\b|then\b|next\b|also\b|maybe|perhaps|i(?:'ll|'d| will| need| should| think| can| could)\b)",
    re.IGNORECASE,
)
_THINK_TAG_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_STOPWORDS = frozenset(
    """
    a about above after again all also am an and any are as at be because been before being below
    between both but by can could did do does doing down during each few for from further get got
    had has have having he her here hers herself him himself his how i if in into is it its itself
    just let like make me more most my myself no nor not now of off on once only or other our ours
    ourselves out over own same she should so some such than that the their theirs them themselves
    then there these they this those through to too under until up very was we were what when where
    which while who whom why will with would you your yours yourself yourselves
    """.split()
)
_INTERNAL_NAMES = frozenset({ACT_NOW, JOB_TASK, JOB_CHECK, JOB_GOAL, TEST_CHECK, CRAFT_REVIEW, FRESH_START})

_SUMMARY_SECTIONS = (
    "Goal",
    "Decisions & Constraints",
    "Key Facts / Code State",
    "Open / Next",
)


#: Begins the requirements below a summary, as `RuleBook.card` writes them
REQUIREMENTS_HEAD = "Requirements of the user (their words, with status):"


def whole_lines(text: str, most: int | None, rest: str = "") -> str:
    """The lines of a list that fit into so many tokens, each of them whole, and `rest` in the place of the others.

    The first line is the heading, which is nothing alone. Without a limit, all of them stay.
    """
    if most is None or estimate_tokens(text) <= most:
        return text
    left, kept = most - estimate_tokens(rest), []
    for line in text.splitlines():
        left -= estimate_tokens(line) + 1
        if left < 0:
            break
        kept.append(line)
    return "\n".join([*kept, rest] if rest else kept) if len(kept) > 1 or rest else ""


def drop_requirements(summary: str) -> str:
    """A summary without its requirements, which are added again fresh after each compression."""
    at = summary.find(REQUIREMENTS_HEAD)
    return summary if at < 0 else summary[:at].rstrip()


def keep_requirements(summary: str, card: str) -> str:
    """Put the requirements, word for word with their status, below a summary. A model writing it could drop some."""
    summary = drop_requirements(summary)
    return f"{summary}\n\n{card}".strip() if card.strip() else summary


def compact_oversized_text(
    raw_text: str,
    *,
    chunk_rel_path: str,
    start_line: int,
    end_line: int,
    head_lines: int = 10,
    tail_lines: int = 6,
) -> str:
    """Build a compact head + tail + archive line-range stub for an oversized message."""
    scrubbed = SecretScrubber.scrub(raw_text or "")
    all_lines = scrubbed.splitlines()
    total_lines = len(all_lines)
    est_tok = estimate_tokens(scrubbed)
    non_empty = [ln.rstrip()[:180] for ln in all_lines if ln.strip()]

    if len(non_empty) <= head_lines + tail_lines:
        head = non_empty[:head_lines]
        tail: list[str] = []
    else:
        head = non_empty[:head_lines]
        tail = non_empty[-tail_lines:]

    parts: list[str] = []
    if head:
        parts.extend(head)
    parts.append(
        f"\n[... Offloaded long message ({total_lines} lines, ~{est_tok:,} tokens) "
        f"-> `{chunk_rel_path}` lines {start_line}-{end_line}; search/read or ask about any detail ...]\n"
    )
    if tail:
        parts.extend(tail)
    return "\n".join(parts).strip()


def _collapse_code_blocks(text: str) -> str:
    """Replace long fenced code blocks (>10 lines) with language + top symbol signatures."""

    def _repl(match: re.Match[str]) -> str:
        lang = (match.group(2) or "").strip().split()[0] if (match.group(2) or "").strip() else "code"
        body = match.group(3) or ""
        lines = body.splitlines()
        if len(lines) <= 10:
            return match.group(0)
        sigs: list[str] = []
        for ln in lines:
            m = _SIG_LINE_RE.match(ln)
            if m and m.group(1) not in sigs and len(sigs) < 8:
                sigs.append(m.group(1))
        sig_note = f"; symbols: {', '.join(sigs)}" if sigs else ""
        preview = next((ln.strip()[:90] for ln in lines if ln.strip()), "")
        return f"[{lang} block: {len(lines)} lines{sig_note}" + (f" | `{preview}`]" if preview else "]")

    return _CODE_FENCE_RE.sub(_repl, text)


def _norm_tokens(text: str) -> set[str]:
    return {w.lower() for w in words_of(text) if len(w) > 2 and w.lower() not in _STOPWORDS}


def _is_near_duplicate(candidate: str, existing: list[str], threshold: float = 0.62) -> bool:
    cand_toks = _norm_tokens(candidate)
    if not cand_toks:
        return True
    for item in existing:
        it_toks = _norm_tokens(item)
        if not it_toks:
            continue
        overlap = len(cand_toks & it_toks) / max(1, min(len(cand_toks), len(it_toks)))
        if overlap >= threshold:
            return True
    return False


def _parse_previous_summary(previous_summary: str) -> dict[str, list[str]]:
    """Parse an existing 4-section summary card so rolling compressions merge cleanly."""
    sections: dict[str, list[str]] = {name: [] for name in _SUMMARY_SECTIONS}
    if not previous_summary.strip():
        return sections
    current = ""
    for raw_ln in previous_summary.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        header_check = ln.lstrip("#*- ").rstrip(":").strip().lower()
        matched_sec = ""
        for sec in _SUMMARY_SECTIONS:
            if header_check == sec.lower() or header_check.startswith(sec.lower() + ":"):
                matched_sec = sec
                rest = ln.split(":", 1)[1].strip() if ":" in ln else ""
                if rest and not rest.startswith("#"):
                    sections[sec].append(rest.lstrip("-* ").strip())
                break
        if matched_sec:
            current = matched_sec
            continue
        if current:
            item = ln.lstrip("-*• ").strip()
            if item and item.lower() not in ("none", "none.", "n/a"):
                sections[current].append(item)
    return sections


def _collect_turn_signals(turns: list[StoredMessage], *, chat_only: bool = False) -> dict[str, Any]:
    """Extract files, commands, error resolution state, user goals, decisions, and candidate sentences."""
    first_goal = ""
    latest_goal = ""
    decisions: list[str] = []
    edited_files: list[str] = []
    read_files: list[str] = []
    commands: list[tuple[str, bool, str]] = []  # (cmd, ok, detail)
    unresolved_errors: dict[str, str] = {}  # target_key -> short error
    resolved_count = 0
    sentences: list[tuple[int, str, str]] = []  # (turn_idx, role, sentence)
    last_open_question = ""
    agents: list[str] = []  # what came of the agents of this chat, one line for each run

    call_targets: dict[str, tuple[str, str]] = {}  # tool_call_id -> (tool_name, target)

    for row in turns:
        msg = row.message
        if msg.name in _INTERNAL_NAMES:
            continue
        if msg.name == AGENTS_RESULT:  # nobody decided what agents say, so it is only a fact, and says whose it is
            from harnass.engine.agents_report import in_short  # not on import: it would import the tools too early

            agents.append(in_short(SecretScrubber.scrub(msg.content)))
            continue
        cleaned = SecretScrubber.scrub(without_animations(msg.content or "")).strip()
        cleaned = _collapse_code_blocks(cleaned)

        for tc in msg.tool_calls:
            tname = tc.name or "tool"
            args = tc.arguments or {}
            path = str(args.get("path") or args.get("file_path") or "").strip()
            cmd = " ".join(str(args.get("command") or args.get("query") or "").split())
            target = path or cmd[:72] or tname
            call_targets[tc.id] = (tname, target)
            if path:
                if tool_name(tname) == "edit":
                    if path not in edited_files:
                        edited_files.append(path)
                elif path not in read_files and path not in edited_files:
                    read_files.append(path)

        if msg.role == "tool":
            tname, target = call_targets.get(msg.tool_call_id or "", (msg.name or "tool", msg.name or "tool"))
            is_err = cleaned.startswith("ERROR:") or "Traceback (most recent call last)" in cleaned or "FAILED" in cleaned[:240]
            first_ln = next((ln.strip()[:140] for ln in cleaned.splitlines() if ln.strip()), "")
            if tname in ("run", "pty_run", "run_command"):
                commands.append((target[:72], not is_err, first_ln))
            if is_err:
                err_line = next(
                    (
                        ln.strip()[:140]
                        for ln in reversed(cleaned.splitlines())
                        if ln.strip() and any(k in ln for k in ("Error", "Exception", "ERROR", "FAILED", "error:"))
                    ),
                    first_ln,
                )
                unresolved_errors[target] = f"{tname} ({target[:48]}): {err_line}"
            else:
                if target in unresolved_errors:
                    unresolved_errors.pop(target, None)
                    resolved_count += 1
                if tname in ("run", "pty_run", "run_command") and any(
                    k in target.lower() for k in ("pytest", "vitest", "cargo test", "npm test", "go test")
                ):
                    if "passed" in cleaned.lower() or not is_err:
                        resolved_count += len(unresolved_errors)
                        unresolved_errors.clear()
            if chat_only and cleaned and not is_err:
                for ln in cleaned.splitlines()[:4]:
                    s = ln.strip()
                    if len(s) >= 20 and not s.startswith(("{", "[")):
                        sentences.append((row.turn_index, "tool", s[:200]))
            continue

        if not cleaned:
            continue

        if msg.role == "user":
            first_line = next((ln.strip() for ln in cleaned.splitlines() if ln.strip()), "")
            if first_line:
                if not first_goal:
                    first_goal = first_line[:180]
                if len(first_line) >= 12:
                    latest_goal = first_line[:180]
            if "?" in cleaned:
                q_line = next((ln.strip() for ln in reversed(cleaned.splitlines()) if "?" in ln), "")
                if q_line:
                    last_open_question = q_line[:160]

        for raw_ln in cleaned.splitlines():
            s = raw_ln.strip().lstrip("-*•> ").strip()
            if not s or len(s) < 10 or _FILLER_RE.match(s):
                continue
            if _DECISION_RE.search(s) and not s.endswith(":") and (msg.role == "user" or not _THINKS_ALOUD.match(s)):
                decisions.append(s[:180])
            for part in re.split(r"(?<=[.!?])\s+", s):
                p = part.strip()
                if 14 <= len(p) <= 240 and not _FILLER_RE.match(p):
                    sentences.append((row.turn_index, msg.role, p))

        if msg.role == "assistant" and "?" in cleaned.splitlines()[-1]:
            last_open_question = cleaned.splitlines()[-1].strip()[:160]
        elif msg.role == "assistant" and cleaned:
            # Earlier user question received an answer
            last_open_question = ""

    return {
        "first_goal": first_goal,
        "latest_goal": latest_goal,
        "decisions": decisions,
        "edited_files": edited_files,
        "read_files": read_files,
        "commands": commands,
        "unresolved_errors": list(unresolved_errors.values()),
        "resolved_count": resolved_count,
        "sentences": sentences,
        "last_open_question": last_open_question,
        "agents": [line for line in agents if line],
    }


def _rank_sentences_tfidf(
    sentences: list[tuple[int, str, str]],
    *,
    focus: str = "",
    max_turn: int = 1,
    top_k: int = 8,
) -> list[str]:
    """Rank informative sentences with pure-stdlib TF-IDF + numeric/code/focus boosts."""
    if not sentences:
        return []
    focus_words = _norm_tokens(focus)
    doc_freq: Counter[str] = Counter()
    tokenized: list[list[str]] = []
    for _, _, text in sentences:
        toks = [w.lower() for w in words_of(text) if len(w) > 2 and w.lower() not in _STOPWORDS]
        tokenized.append(toks)
        for u in set(toks):
            doc_freq[u] += 1

    n_docs = len(sentences)
    scored: list[tuple[float, int, str]] = []
    for idx, ((turn_idx, role, text), toks) in enumerate(zip(sentences, tokenized, strict=False)):
        if not toks:
            continue
        tf = Counter(toks)
        # Sublinear TF-IDF normalized by sqrt(length) so long rambling lines don't dominate
        tfidf = sum(
            (1.0 + math.log(cnt)) * (math.log((n_docs + 1.0) / (doc_freq[t] + 1.0)) + 1.0)
            for t, cnt in tf.items()
        ) / math.sqrt(len(toks) + 3.0)

        boost = 1.0
        if "`" in text or "/" in text or "_" in text:
            boost += 0.25
        if re.search(r"\b\d+(?:\.\d+)?%?\b", text):
            boost += 0.20
        if _DECISION_RE.search(text):
            boost += 0.30
        if role == "user":
            boost += 0.10
        if focus_words and ( set(toks) & focus_words ):
            boost += 0.65 * (len(set(toks) & focus_words) / max(1, len(focus_words)))
        # Mild recency preference
        recency = 0.85 + 0.30 * (turn_idx / max(1, max_turn))
        scored.append((tfidf * boost * recency, idx, text))

    scored.sort(key=lambda item: -item[0])
    chosen: list[tuple[int, str]] = []
    chosen_texts: list[str] = []
    for _, orig_idx, text in scored:
        if len(chosen) >= top_k:
            break
        if _is_near_duplicate(text, chosen_texts):
            continue
        chosen.append((orig_idx, text))
        chosen_texts.append(text)
    chosen.sort(key=lambda item: item[0])
    return [text for _, text in chosen]


@dataclass
class _Row:
    """One message of a chat, as it is told to the model that sums the chat up."""

    head: str  # who, in which message, and what was called
    lines: list[str]
    marked: set[int]  # the lines that decide something, or that the user asked for
    matters: bool
    result: bool = False  # of a tool. A good one is only told when there is room

    def text(self, detail: int) -> str:
        """The message in `detail`: with 0 only its first line and three that decide something."""
        first, last, most = (4 * detail, 3 * detail, 4 * detail) if detail else (1, 0, 3)
        if len(self.lines) <= max(1, 10 * detail):
            body = " / ".join(ln[:180] for ln in self.lines)
        else:
            behind = len(self.lines) - last
            middle = [self.lines[i][:160] for i in range(first, behind) if i in self.marked][:most]
            body = " / ".join([*(ln[:160] for ln in self.lines[:first]), *middle, "...", *(ln[:160] for ln in self.lines[behind:])])
        return f"{self.head} {body}".strip()


def _rows(turns: list[StoredMessage], focus_words: set[str]) -> list[_Row]:
    """Take the messages of a chat apart, without what the app itself has said."""
    calls: dict[str, tuple[str, str]] = {}
    for row in turns:
        for tc in row.message.tool_calls:
            args = tc.arguments or {}
            target = str(args.get("path") or args.get("file_path") or args.get("command") or args.get("query") or "")
            calls[tc.id] = (tc.name, target[:80])

    def matters(text: str) -> bool:
        return bool(_DECISION_RE.search(text)) or bool(focus_words and (_norm_tokens(text) & focus_words))

    rows: list[_Row] = []
    for idx, row in enumerate(turns):
        msg = row.message
        if msg.name in _INTERNAL_NAMES:
            continue
        cleaned = _collapse_code_blocks(SecretScrubber.scrub(without_animations(msg.content or "")).strip())
        at_an_end = idx < 2 or idx >= len(turns) - 4
        lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
        if msg.role == "tool":
            tname, target = calls.get(msg.tool_call_id or "", (msg.name or "tool", ""))
            is_err = cleaned.startswith("ERROR:") or "Traceback" in cleaned or "FAILED" in cleaned[:240]
            head = f"[t{row.turn_index} tool {tname} {target}] {'ERR' if is_err else 'OK'}:"
            rows.append(_Row(head, [lines[0][:140] if lines else "done"], set(), at_an_end or is_err, result=not is_err))
            continue
        head = f"[t{row.turn_index} {'U' if msg.role == 'user' else 'agents' if msg.name == AGENTS_RESULT else 'A'}]"
        if msg.tool_calls:
            short_calls = [
                f"{tc.name}({str((tc.arguments or {}).get('path') or (tc.arguments or {}).get('command') or '')[:48]})"
                for tc in msg.tool_calls[:4]
            ]
            head += f" [calls: {', '.join(short_calls)}]"
        elif not lines:
            continue
        marked = {i for i, ln in enumerate(lines) if matters(ln)}
        rows.append(_Row(head, lines, marked, at_an_end or bool(marked)))
    return rows


def _from_every_part(rows: list[_Row], cost: list[int], most: int) -> set[int]:
    """Choose messages from the whole chat. Each eighth of it gets its share, and the newest one three."""
    chosen = {i for i in (0, 1) if i < len(rows)}  # mostly the task
    size = math.ceil(len(rows) / 8)
    parts = [range(at, min(len(rows), at + size)) for at in range(0, len(rows), size)]
    share = (most - sum(cost[i] for i in chosen)) / (len(parts) + 2)
    room = 2 * share
    for part in reversed(parts):  # what one part leaves goes to the one before it
        room += share
        for i in sorted(part, key=lambda i: (not rows[i].matters, -i)):
            if i not in chosen and cost[i] <= room:
                chosen.add(i)
                room -= cost[i]
    return chosen


def build_pre_shrink_digest(
    turns: list[StoredMessage],
    *,
    focus: str = "",
    chat_only: bool = False,
    max_tokens: int = 1_800,
    detail: int = 1,
) -> str:
    """Stage 1 pre-shrink: turn raw multi-turn history into pure signal, at most `max_tokens`.

    The whole chat is in it, in short. What room is left goes to the newest messages, in up to so much `detail`.
    """
    rows = _rows(turns, _norm_tokens(focus))
    texts = ["" if row.result else row.text(0) for row in rows]
    cost = [estimate_tokens(text) + 1 if text else 0 for text in texts]
    if sum(cost) > max_tokens:
        chosen = _from_every_part(rows, cost, max_tokens)
        for i in range(len(rows)):
            if i not in chosen:
                texts[i], cost[i] = "", 0
    left = max_tokens - sum(cost)
    for i in reversed(range(len(rows))):
        if left < 20:
            break
        for level in (detail >> k for k in range(detail.bit_length())):  # such as 4, 2, 1
            longer = rows[i].text(level)
            more = estimate_tokens(longer) + 1 - cost[i]
            if more <= left:
                texts[i], left = longer, left - more
                break
    return "\n".join(text for text in texts if text)


def build_fast_summary(
    turns: list[StoredMessage],
    *,
    previous_summary: str = "",
    focus: str = "",
    chat_only: bool = False,
    token_budget: int = 500,
) -> str:
    """Option A (`/fast-compress`): build a deterministic 0-LLM 4-section State Card (<20 ms)."""
    prev = _parse_previous_summary(drop_requirements(previous_summary))
    sig = _collect_turn_signals(turns, chat_only=chat_only) if turns else {
        "first_goal": "",
        "latest_goal": "",
        "decisions": [],
        "edited_files": [],
        "read_files": [],
        "commands": [],
        "unresolved_errors": [],
        "resolved_count": 0,
        "sentences": [],
        "last_open_question": "",
        "agents": [],
    }

    # 1. Goal (preserve original session goal + latest turn objective)
    goals: list[str] = []
    origin_goal = prev["Goal"][0] if prev["Goal"] else sig["first_goal"]
    for g in (origin_goal, sig["latest_goal"] or sig["first_goal"]):
        if g and not _is_near_duplicate(g, goals, threshold=0.55):
            goals.append(g)
    if focus.strip():
        focus_clean = SecretScrubber.scrub(focus.strip())[:120]
        if len(goals) >= 2:
            goals[1] = f"{goals[1]} (focus: {focus_clean})"
        else:
            goals.append(f"Focus requested: {focus_clean}")
    goals = goals[:2]

    # 2. Decisions & Constraints (newer supersedes older on near-duplicate overlap)
    decisions_rev: list[str] = []
    for d in reversed([*prev["Decisions & Constraints"], *sig["decisions"]]):
        if d and not _is_near_duplicate(d, decisions_rev, threshold=0.60) and len(decisions_rev) < 6:
            decisions_rev.append(d)
    decisions = list(reversed(decisions_rev))

    # 3. Key Facts / Code State
    facts: list[str] = []
    if sig["edited_files"]:
        facts.append(f"Edited files: {', '.join(sig['edited_files'][:8])}")
    elif not chat_only and sig["read_files"]:
        facts.append(f"Inspected files: {', '.join(sig['read_files'][:6])}")
    facts += sig["agents"][-2:]
    if sig["commands"]:
        latest_cmds: dict[str, str] = {}
        for cmd, ok, _ in sig["commands"]:
            latest_cmds[cmd] = "OK" if ok else "ERR"
        cmd_items = [f"`{c}` ({st})" for c, st in list(latest_cmds.items())[-4:]]
        facts.append(f"Commands run: {', '.join(cmd_items)}")
    if sig["resolved_count"] > 0 and not sig["unresolved_errors"]:
        facts.append(f"Resolved {sig['resolved_count']} earlier tool/test error(s).")

    max_turn = max((r.turn_index for r in turns), default=1)
    ranked = _rank_sentences_tfidf(sig["sentences"], focus=focus, max_turn=max_turn, top_k=6)
    existing_pool = [*goals, *decisions, *facts]
    for sent in [*ranked, *prev["Key Facts / Code State"]]:
        if len(facts) >= 7:
            break
        if sent and not _is_near_duplicate(sent, [*existing_pool, *facts], threshold=0.58):
            facts.append(sent)

    # 4. Open / Next
    open_items: list[str] = []
    for err in sig["unresolved_errors"][:3]:
        open_items.append(f"Unresolved error — {err}")
    if sig["last_open_question"]:
        open_items.append(f"Latest open question/prompt: {sig['last_open_question']}")
    if not open_items and not turns and prev["Open / Next"]:
        open_items.extend(prev["Open / Next"][:2])

    def _render(max_facts: int, max_decisions: int) -> str:
        blocks: list[str] = []
        blocks.append("Goal:\n" + "\n".join(f"- {g}" for g in (goals[:2] or ["Ongoing conversation"])))
        if decisions[:max_decisions]:
            blocks.append("Decisions & Constraints:\n" + "\n".join(f"- {d}" for d in decisions[:max_decisions]))
        if facts[:max_facts]:
            blocks.append("Key Facts / Code State:\n" + "\n".join(f"- {f}" for f in facts[:max_facts]))
        if open_items:
            blocks.append("Open / Next:\n" + "\n".join(f"- {o}" for o in open_items[:3]))
        else:
            blocks.append("Open / Next:\n- Ready for next instruction.")
        return "\n\n".join(blocks)

    rendered = _render(max_facts=6, max_decisions=6)
    for mf, md in ((5, 5), (4, 4), (3, 3), (2, 2)):
        if estimate_tokens(rendered) <= token_budget:
            break
        rendered = _render(max_facts=mf, max_decisions=md)
    return rendered


_WRITTEN_RE = re.compile(r"(?:cat|tee|printf|echo)\b[^|;&\n]*?>{1,2}\s*[\"']?([\w./~-]+)")


def steps_done(rows: list[StoredMessage]) -> list[str]:
    """Say in a few lines what a model did in steps that it cannot see any more."""
    signals = _collect_turn_signals(rows)
    files = list(signals["edited_files"])
    for row in rows:
        for call in row.message.tool_calls:
            files += _WRITTEN_RE.findall(str((call.arguments or {}).get("command") or "").split("\n", 1)[0])
    lines = []
    if files := list(dict.fromkeys(files)):
        lines.append(f"- Files you wrote or changed: {', '.join(files[-30:])}")
    latest = {cmd: ok for cmd, ok, _ in signals["commands"] if not _WRITTEN_RE.match(cmd)}
    if latest:
        lines.append("- Commands: " + ", ".join(f"`{c}` ({'worked' if ok else 'failed'})" for c, ok in list(latest.items())[-6:]))
    lines += [f"- Still broken: {err}" for err in signals["unresolved_errors"][-3:]]
    return lines


def card_of_steps(rows: list[StoredMessage]) -> str:
    """The card of the app for steps of a message in progress, without what `steps_done` and the message itself say."""
    kept: list[str] = []
    for block in build_fast_summary(rows).split("\n\n"):
        head, *lines = block.splitlines()
        lines = [ln for ln in lines if not ln.startswith(("- Edited files:", "- Commands run:", "- Unresolved error", "- Ready for next"))]
        if lines and head not in ("Goal:", ""):
            kept.append("\n".join([head, *lines]))
    return "\n\n".join(kept)


def _clean_llm_summary(raw: str, *, max_tokens: int = 550) -> str:
    cleaned = _THINK_TAG_RE.sub("", raw or "").strip()
    cleaned = SecretScrubber.scrub(cleaned)
    # Strip markdown code fence wrapper if the model wrapped its whole answer
    if cleaned.startswith("```") and cleaned.endswith("```"):
        inner = "\n".join(cleaned.splitlines()[1:-1]).strip()
        if inner:
            cleaned = inner
    if not cleaned:
        return ""
    if estimate_tokens(cleaned) <= max_tokens:
        return cleaned
    out_lines: list[str] = []
    used = 0
    for ln in cleaned.splitlines():
        t = estimate_tokens(ln) + 1
        if used + t > max_tokens:
            break
        out_lines.append(ln)
        used += t
    return "\n".join(out_lines).strip()


def _size_of_summary(turns: list[StoredMessage], detailed: bool, context_length: int | None) -> tuple[int, int, int]:
    """How many tokens of a chat the model reads, how many words it may write, and how many tokens these take."""
    if not detailed:
        return 1_800, 320, 450
    whole = sum(estimate_tokens(row.message.content or "") for row in turns)
    read = min(60_000, max(12_000, whole // 20), context_length // 3) if context_length else 12_000
    return (read, 1_500, 2_700) if whole > 200_000 else (read, 900, 1_600)


STOPPED = "Used fast 0-LLM summary (stopped)."
_TO_LOAD_S = 300.0  # how much longer a summary may take when the model has to be loaded for it


async def synthesize_summary_llm(
    adapter: BaseProviderAdapter | None,
    *,
    model_id: str,
    turns: list[StoredMessage],
    previous_summary: str = "",
    focus: str = "",
    chat_only: bool = False,
    token_budget: int = 500,
    timeout_s: float = 45.0,
    session_id: str = "",
    detailed: bool = False,
    context_length: int | None = None,
    cancel_event: asyncio.Event | None = None,
    may_load: bool = False,
    used: list[SummaryUse] | None = None,
) -> tuple[str, Literal["llm", "fast"], str]:
    """Option B (`/compress`): Stage 1 pre-shrink -> 1 tiny no-thinking LLM synthesis pass.

    Returns `(summary_text, mode_used, fallback_note)`. Never raises on provider failure. `detailed` is for a
    model that reads fast, such as one at a service: it gets more to read and may write more. With `may_load`, the
    built-in engine loads the model first, because a question to the same model follows anyway. When a model was
    asked, `used` gets what that took.
    """
    fast_card = build_fast_summary(
        turns,
        previous_summary=previous_summary,
        focus=focus,
        chat_only=chat_only,
        token_budget=token_budget,
    )
    if adapter is None or not model_id.strip():
        return fast_card, "fast", "Used fast 0-LLM summary (no active model configured)."

    # Built-in llama.cpp: never trigger a cold model load just to summarize an idle session
    mgr = getattr(adapter, "manager", None)
    effective_model_id = model_id
    if mgr is not None and callable(getattr(mgr, "status", None)):
        status = mgr.status()
        there = getattr(status, "state", "") == "ready"
        if may_load:
            timeout_s += 0 if there and getattr(status, "model_id", "") == model_id else _TO_LOAD_S
        elif not there:
            return fast_card, "fast", "Used fast 0-LLM summary (no local model currently loaded)."
        elif getattr(status, "model_id", ""):
            effective_model_id = status.model_id
    else:
        try:
            healthy = await asyncio.wait_for(adapter.health_check(), timeout=3.0)
        except Exception:
            healthy = False
        if not healthy:
            return fast_card, "fast", "Used fast 0-LLM summary (model server unreachable)."

    read, words, write = _size_of_summary(turns, detailed, context_length)
    digest = build_pre_shrink_digest(turns, focus=focus, chat_only=chat_only, max_tokens=read, detail=4 if detailed else 1)
    if not digest.strip() and not previous_summary.strip():
        return fast_card, "fast", ""

    user_parts: list[str] = []
    previous_summary = drop_requirements(previous_summary)  # they come again below the new card
    if previous_summary.strip():
        user_parts.append(f"[PREVIOUS SUMMARY]\n{SecretScrubber.scrub(previous_summary.strip())}")
    if digest.strip():
        user_parts.append(f"[NEW TURNS DIGEST]\n{digest}")
    if focus.strip():
        user_parts.append(f"[USER FOCUS — MUST PRESERVE]\n{SecretScrubber.scrub(focus.strip())[:240]}")

    sys_instruction = (
        f"Compress this session into a concise, accurate handoff card under {words} words"
        " using ONLY these 4 headings:\n"
        "Goal:\nDecisions & Constraints:\nKey Facts / Code State:\nOpen / Next:\n"
        "Rules: Use short bullet points. Newer decisions supersede conflicting older ones. "
        "Preserve exact file paths, symbol names, ports, numbers, URLs, and unresolved errors. "
        "Drop resolved errors and small talk. Output no preamble. "
        "What the user wrote stays beside your card word for word, so do not repeat it: write what was done, "
        "what was decided and why, the state of the files, and what is still missing."
    )
    req = ProviderRequest(
        model_id=effective_model_id,
        messages=[
            {"role": "system", "content": sys_instruction},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ],
        tools=[],
        max_tokens=write,
        temperature=0.1,
        top_p=0.9,
        reasoning_mode=ReasoningMode.FAST,
        # A model that thinks first uses up its room and writes no summary at all
        extra_body=ModelDialectRegistry.build_reasoning_extra_body(
            effective_model_id, ReasoningMode.FAST, reasoning_level="off"
        ),
        dialect=ModelDialectRegistry.detect(effective_model_id),
        cache_prompt=False,
        session_id=session_id,
    )

    chunks: list[str] = []
    told: dict[str, int] = {}
    began = time.perf_counter()

    async def _collect() -> None:
        assert adapter is not None
        async with aclosing(adapter.stream_chat(req, cancel_event)) as pieces:
            async for piece in pieces:
                if piece.content_delta:
                    chunks.append(piece.content_delta)
                if piece.prompt_tokens is not None and piece.completion_tokens is not None:
                    told["read_tokens"], told["written_tokens"] = piece.prompt_tokens, piece.completion_tokens

    writing = asyncio.create_task(_collect())
    # While the model reads, nothing comes from it, so the button is listened to as well
    waiting = {writing, asyncio.create_task(cancel_event.wait())} if cancel_event else {writing}
    done, left = await asyncio.wait(waiting, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
    for task in left:
        task.cancel()
    await asyncio.gather(*left, return_exceptions=True)
    if used is not None:
        counted = told or {
            "read_tokens": sum(estimate_tokens(m["content"]) for m in req.messages),
            "written_tokens": estimate_tokens("".join(chunks)),
        }
        used.append(SummaryUse(**counted, ms=(time.perf_counter() - began) * 1000, estimated=not told))
    if cancel_event and cancel_event.is_set():
        return fast_card, "fast", STOPPED
    try:
        if writing not in done:
            raise TimeoutError
        writing.result()
    except (TimeoutError, ProviderError, OSError, RuntimeError) as exc:
        short_reason = str(exc).splitlines()[0][:80] if str(exc) else exc.__class__.__name__
        return fast_card, "fast", f"Used fast 0-LLM summary ({short_reason})."
    except Exception:
        return fast_card, "fast", "Used fast 0-LLM summary (model synthesis unavailable)."

    cleaned = _clean_llm_summary("".join(chunks), max_tokens=write + 100 if detailed else max(token_budget + 60, 550))
    if len(cleaned) < 24:
        return fast_card, "fast", "Used fast 0-LLM summary (model returned empty summary)."
    return cleaned, "llm", ""
