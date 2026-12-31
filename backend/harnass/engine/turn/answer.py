"""The answer of the model: what is in it, how long it took, and how it is saved."""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator
from typing import Any

from harnass.config import ProviderType
from harnass.engine import reasoning_budget, token_scale
from harnass.engine.prompt import AssembledPrompt, estimate_tokens, scale_context_breakdown
from harnass.engine.repeats import mend_call, without_repeats
from harnass.engine.tool_schemas import EDIT_TOOLS
from harnass.engine.turn.asking import READ_SPEED
from harnass.engine.turn.state import Turn
from harnass.engine.worklog import WorklogManager
from harnass.models import (
    AnswerTiming,
    ChatMessage,
    ReportedUsage,
    StepRecord,
    StreamEvent,
    TelemetrySnapshot,
    ToolCall,
)
from harnass.runtime.ram_use import current_bytes

# IDs made up by the inline tool-call parsers, which count from zero on every step
_PARSER_CALL_ID_RE = re.compile(r"call_(?:gemma_|qwen_xml_|glm_)?\d+")
_SERVERS = {
    ProviderType.LM_STUDIO: "LM Studio",
    ProviderType.UNSLOTH_STUDIO: "Unsloth Studio",
    ProviderType.OPENAI_COMPAT: "The server",
    ProviderType.LLAMA_CPP: "The built-in engine",
}


async def read_answer(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Read what the model wrote: its text, its thinking and its calls."""
    if turn.stop_wanted:
        await _save_what_there_is(turn)
        yield turn.end_stopped()
        return
    reply = turn.reply
    _measure(turn)
    _learn_sizes(turn)

    turn.mended = None
    if reply.looped:
        reply.finish_reason = "length"
        if reply.tool_deltas and (mended := mend_call(reply.tool_deltas, EDIT_TOOLS)):
            turn.mended = reply.tool_deltas = mended
            reply.finish_reason = "tool_calls"
        elif not reply.tool_deltas and reply.shown and (short := without_repeats(reply.shown)) != reply.shown:
            yield StreamEvent(type="content_recalled", data={"text": reply.shown[len(short) :]})
            reply.raw_content_parts = [without_repeats("".join(reply.raw_content_parts))]
    parsed = turn.parsed = reply.read(turn.dialect, calls_as_code=reply.calls_as_code)
    turn.cut_off = reply.finish_reason in ("length", "max_tokens")
    if not (parsed.content.strip() or parsed.thinking.strip() or parsed.tool_calls or turn.cut_off):
        server = _SERVERS.get(turn.session.provider, str(turn.session.provider))
        yield await turn.end_with_error(
            "The service refused to answer this. Its own rules decide that. Say it in other words, or take another model."
            if reply.finish_reason in ("content_filter", "refusal")
            else f"The model gave an empty answer. {server} may have crashed or restarted. Its log can say more."
        )
        return
    parsed.tool_calls = _with_unique_ids(parsed.tool_calls, turn=turn.index, step=turn.step, seen=turn.call_ids)
    thought = estimate_tokens(parsed.thinking) if parsed.thinking.strip() else 0
    turn.think_toks = thought if reply.usage_thinking is None else reply.usage_thinking


async def _save_what_there_is(turn: Turn) -> None:
    """Keep half an answer, because the user pressed Stop while it was written."""
    partial = turn.reply.read(turn.dialect)
    aborted = StepRecord(
        step_number=await turn.store.next_step_number(turn.session.id),
        model_id=turn.session.active_model_id,
        intent=turn.user_text[:120],
        action="generation",
        target=turn.session.active_model_id,
        status="ABORTED",
        error_snippet="Stream cancelled by user.",
    )
    await turn.store.append_step(turn.session.id, aborted)
    WorklogManager.append_step(turn.paths.worklog_path, turn.ws_layout.handoff_path, aborted, turn.recent_steps)
    await turn.save(
        ChatMessage(
            role="assistant",
            name="stream_aborted",
            content=partial.content.strip() or "[Aborted by user]",
            thinking=partial.thinking,
            thinking_tokens=estimate_tokens(partial.thinking) if partial.thinking.strip() else None,
            model_id=turn.session.active_model_id,
            timing=_measure(turn) if turn.reply.approx_out_chars else None,
        )
    )


def _effort_sent(turn: Turn) -> str:
    """The effort that went along with the question, which the app may have chosen by itself."""
    if not turn.config.plain_server:
        return turn.effective_level
    given = turn.config.reasoning_effort.strip()  # such a server is only told what `--effort` says
    return "" if reasoning_budget.is_auto(given) else given


def _measure(turn: Turn) -> AnswerTiming:
    """Sum up how long this reply took, from the engine's numbers if it sent any."""
    reply, now = turn.reply, time.perf_counter()
    first_ms = (reply.t_first_token - reply.t_start) * 1000 if reply.t_first_token else None
    timing = reply.timing = AnswerTiming(
        first_token_ms=first_ms, prompt_estimate=turn.assembled.estimated_tokens, effort=_effort_sent(turn),
        ram_mb=round(taken / 2**20, 1) if (taken := current_bytes()) else None,
    )
    usage = ReportedUsage(
        prompt_tokens=reply.usage_prompt,
        cached_tokens=reply.usage_cached,
        completion_tokens=reply.usage_completion,
        reasoning_tokens=reply.usage_thinking,
    )
    timing.usage = usage if usage.told() else None
    if (engine := reply.engine_timing) is not None:
        timing.read_tokens, timing.read_ms = engine.read_tokens, engine.read_ms
        timing.written_tokens, timing.write_ms = engine.written_tokens, engine.write_ms
        timing.guessed_tokens = engine.guessed_tokens
        timing.estimated = False
        return timing
    if reply.usage_prompt and reply.usage_cached is not None:
        timing.read_tokens = reply.usage_prompt - reply.usage_cached
    else:  # correct the app's own count by how far off it was for the whole prompt
        whole = reply.usage_prompt or turn.assembled.estimated_tokens
        timing.read_tokens = round(reply.unread_tokens * whole / max(1, turn.assembled.estimated_tokens))
    # Until a service on the internet answers, it mostly waits and not reads
    timing.read_ms = None if reply.away else first_ms
    timing.written_tokens = reply.usage_completion or reply.approx_out_chars // 4
    timing.write_ms = (now - reply.t_first_token) * 1000 if reply.t_first_token else None
    return timing


def _learn_sizes(turn: Turn) -> None:
    """Learn how the model counts, and how fast it reads, to say it better the next time."""
    reply, model = turn.reply, turn.session.active_model_id
    if reply.usage_prompt:
        token_scale.learn(turn.session.id, model, turn.assembled.estimated_tokens, reply.usage_prompt)
    turn.prompt_toks = reply.usage_prompt or turn.prompt_size
    if (reply.timing.read_ms or 0) > 200 and reply.unread_tokens >= 100:
        # In the app's own token count, because the next wait is estimated in it
        READ_SPEED[model] = reply.unread_tokens / reply.timing.read_ms * 1000
    if reply.timing.written_tokens >= 50 and not turn.adapter.is_away(model):
        reasoning_budget.note_speed(model, reply.timing.write_speed)


def _with_unique_ids(calls: list[ToolCall], *, turn: int, step: int, seen: set[str]) -> list[ToolCall]:
    """Give every call an ID that is unique in the chat, adding them to `seen`.

    Results, pruned-output stubs and the UI all look calls up by ID. When two steps share
    one, the model gets an old result in place of the new one.
    """
    unique: list[ToolCall] = []
    for idx, tc in enumerate(calls):
        if not tc.id or tc.id in seen or _PARSER_CALL_ID_RE.fullmatch(tc.id):
            tc = tc.model_copy(update={"id": f"call_t{turn}_s{step}_{idx}"})
        seen.add(tc.id)
        unique.append(tc)
    return unique


async def save_answer(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Save the answer, and note how much of the prompt the engine will not have to read again."""
    parsed, reply = turn.parsed, turn.reply
    await turn.save(
        ChatMessage(
            role="assistant",
            content=parsed.content,
            thinking=parsed.thinking,
            thinking_tokens=turn.think_toks if turn.think_toks > 0 else None,
            tool_calls=parsed.tool_calls,
            model_id=turn.session.active_model_id,
            name="cut_off" if turn.cut_off and not parsed.tool_calls and not reply.looped else None,
            timing=reply.timing,
            routed_skill=turn.emitted_skill,
        )
    )
    turn.emitted_skill = ""
    read_already = [*turn.assembled.messages, _as_the_engine_has_it(turn)]
    turn.prev_prefix_hash = AssembledPrompt.hash_prefix(read_already, turn.assembled.tools)
    turn.prev_prefix_len = len(read_already)
    turn.session = await turn.store.update_session_settings(
        turn.session.id,
        last_prompt_tokens=turn.prompt_toks,
        last_prefix_hash=turn.prev_prefix_hash,
        last_prefix_len=turn.prev_prefix_len,
    )
    context_limit = min(turn.long_from, turn.context_length) if turn.context_length else turn.long_from
    telemetry = TelemetrySnapshot(
        provider=turn.session.provider,
        active_model_id=turn.session.active_model_id,
        dialect=turn.dialect,
        timing=reply.timing,
        prompt_tokens=turn.prompt_toks,
        cached_tokens=reply.usage_cached,
        completion_tokens=reply.timing.written_tokens,
        thinking_tokens=turn.think_toks,
        hot_tokens_estimate=turn.prompt_toks,
        soft_token_cap=turn.long_from,
        engine_context_length=turn.context_length,
        kv_cache_status=turn.kv_status,
        reasoning_level=turn.effective_level,
        reasoning_suggested=turn.advice.suggested or turn.advice.effort if turn.advice else "",
        reasoning_why=turn.advice.why if turn.advice else "",
        reasoning_auto=turn.reasoning_auto,
        preserve_thinking=turn.session.preserve_thinking,
        context_breakdown=scale_context_breakdown(turn.assembled.breakdown, turn.prompt_toks, context_limit),
    )
    yield StreamEvent(type="telemetry", data=telemetry.model_dump())


def _as_the_engine_has_it(turn: Turn) -> dict[str, Any]:
    """Return the answer as it stands in the memory of the engine.

    With it, the next step can tell whether the beginning of its prompt stayed the same to the letter.
    """
    said: dict[str, Any] = {"role": "assistant", "content": turn.parsed.content}
    if turn.session.preserve_thinking and turn.parsed.thinking.strip():
        said["reasoning_content"] = turn.parsed.thinking
    if turn.parsed.tool_calls:
        said["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.name, "arguments": json.dumps(tc.arguments, ensure_ascii=False)},
            }
            for tc in turn.parsed.tool_calls
        ]
    return said
