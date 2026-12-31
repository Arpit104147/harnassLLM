"""Asking the model: keeping the chat short enough, putting the prompt together, and listening to the answer."""

from __future__ import annotations

import os
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing
from typing import Any

from harnass.config import ProviderType, ReasoningMode, RolloverMode
from harnass.engine import reasoning_budget, token_scale
from harnass.engine.context_budget import split
from harnass.engine.archive import (
    apply_pruned_tool_stubs,
    build_archive_manifest,
    prune_intra_turn_tool_outputs,
    trim_stale_thinking_turns,
)
from harnass.engine.dialects import SHORT_THOUGHT, ModelDialectRegistry
from harnass.engine.kept_thoughts import letters_for
from harnass.engine.memory_notes import memory_event
from harnass.engine.parser import StreamSegmenter, take_written_calls, what_is_written
from harnass.engine.prompt import AssembledPrompt, PromptAssembler, estimate_tokens
from harnass.engine.repeats import Brake
from harnass.engine.stopping import until_cancelled
from harnass.engine.tool_schemas import constrained
from harnass.engine.turn.opening import look_in_files, look_up_earlier
from harnass.engine.turn.state import Reply, Then, Turn
from harnass.models import JOB_CHECK, ChatMessage, StreamEvent, ToolCall, ToolExecutionResult
from harnass.providers.base import ProviderError, ProviderRequest, ProviderStreamChunk
from harnass.storage import TranscriptLogger

# Tokens per second each model last read prompts with, to estimate the next wait
READ_SPEED: dict[str, float] = {}

# Said before the model writes a summary, because nothing else is to be seen for a minute or two
_SUMS_UP = StreamEvent(
    type="status", data={"stage": "waiting", "label": "The model is summarizing older messages. Stop leaves them in the archive"}
)
_MAX_BROKEN_OFF = 5
_TELL_EVERY_S = 0.4  # how often the screen hears how far a file is


async def stop_if_wanted(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Begin no other step when the user has pressed Stop."""
    if turn.stop_wanted:
        await turn.save(
            ChatMessage(
                role="assistant", name="stream_aborted", content="[Aborted by user]", model_id=turn.session.active_model_id
            )
        )
        yield turn.end_stopped()


async def shorten_chat(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Put old messages away when the chat has become too long, and say at the first step what was found for the question."""
    if not turn.in_job and await turn.archiver.will_sum_up(
        turn.session, turn.adapter, turn.index, context_length=turn.context_length
    ):
        yield _SUMS_UP
    turn.rollover = await turn.archiver.compress_turns(
        session=turn.session,
        layout=turn.ws_layout,
        force=False,
        # In a job, the task stays in sight until it is done. Long outputs are shortened below
        protect_turn_index=0 if turn.in_job else turn.index,
        preserve_handoff_note=turn.model_switched,
        context_length=turn.context_length,
        # Only for Smart Compress, which has the model of this chat sum up what was put away
        adapter=turn.adapter,
        cancel_event=turn.cancel,
    )
    if turn.rollover.triggered:
        turn.forget_prefix()
        turn.session = await turn.store.get_session(turn.session.id) or turn.session
        turn.basis = PromptAssembler.basis(turn.config, turn.ws_layout, turn.session)
        turn.pending_handoff = turn.session.active_handoff_note
        yield StreamEvent(type="rollover", data=turn.rollover.model_dump())
    elif turn.rollover.kind == "suggested" and not turn.reminded:  # also when it gets long in the middle of a message
        turn.reminded = True
        yield StreamEvent(type="rollover", data=turn.rollover.model_dump())

    if turn.step == 1 and turn.rollover.triggered:  # this message itself made the chat too long
        turn.earlier = await look_up_earlier(turn)
        # A file that was whole in an older message may be out of sight now
        rows_now = await turn.store.get_all_messages(turn.session.id, include_archived=True)
        turn.from_files, turn.sources = await look_in_files(turn, [r for r in rows_now if r.id != turn.user_message_id])
        await turn.store.set_note(turn.user_message_id, turn.note_for_question(), turn.sources)
    if turn.step == 1 and (turn.sources or turn.attached):
        # Also the files, because only now is it settled how the model gets them
        seen = {"attachments": [a.model_dump() for a in turn.attached], "sources": [s.model_dump() for s in turn.sources]}
        yield StreamEvent(type="files", data=seen)
    if turn.step == 1 and turn.memory_notes:
        yield memory_event(turn.user_message_id, turn.memory_notes, of="question")
    if turn.step == 1 and turn.earlier:
        # Shown like a step of the model, so that the user sees what was added
        look_up = ToolCall(id="earlier", name="recall")
        found = ToolExecutionResult(
            tool_call_id=look_up.id, tool_name=look_up.name, ok=True, output=turn.earlier
        )
        yield StreamEvent(type="tool_call", data=look_up.model_dump())
        yield StreamEvent(type="tool_result", data=found.model_dump())


def _put_together(turn: Turn, messages: list[ChatMessage], archive_manifest: str) -> AssembledPrompt:
    return PromptAssembler.assemble(
        **turn.basis,
        space_instructions=turn.space_instructions,
        pinned_memory_block=turn.pinned_memory_block,
        data_enabled=turn.data_enabled,
        servers_enabled=turn.servers_enabled,
        active_messages=messages,
        archive_manifest=archive_manifest,
        handoff_block=turn.pending_handoff,
        injected_skill_note=turn.pending_skill_note,
        thought_letters=letters_for(turn.session, turn.long_from),
        previous_prefix_len=turn.prev_prefix_len,
        last_prompt_path=turn.paths.last_prompt_path,
    )


def _size(turn: Turn, prompt: AssembledPrompt) -> int:
    """Return the size as the model counts it, as far as that is known."""
    return token_scale.correct(
        turn.session.id, turn.session.active_model_id, prompt.estimated_tokens
    )


async def assemble(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Put the prompt together, and shorten what this turn itself has added when it became too much."""
    archive_manifest = turn.rollover.manifest or build_archive_manifest(
        await turn.store.list_archive_chunks(turn.session.id), chat_only=turn.session.chat_only, long_from=turn.long_from
    )
    if turn.in_job:  # the message itself says what was done before
        archive_manifest = ""

    active_turns = await turn.store.get_active_turns(turn.session.id)
    active_messages = apply_pruned_tool_stubs(
        [r.message for r in active_turns],
        turn.pruned_tool_stubs,
    )
    turn.assembled = _put_together(turn, active_messages, archive_manifest)
    if turn.session.preserve_thinking:
        trimmed_turns, trimmed_thinking_count = trim_stale_thinking_turns(
            active_turns,
            active_turn_index=turn.index,
            before_tokens=_size(turn, turn.assembled),
            soft_token_cap=turn.long_from,
        )
        if trimmed_thinking_count:
            active_turns = trimmed_turns
            active_messages = apply_pruned_tool_stubs(
                [r.message for r in active_turns],
                turn.pruned_tool_stubs,
            )
            turn.assembled = _put_together(turn, active_messages, archive_manifest)
    if turn.session.rollover_mode == RolloverMode.AUTO and turn.step >= 3 and _size(turn, turn.assembled) > turn.long_from:
        async with aclosing(_shorten_this_turn(turn, active_messages, archive_manifest)) as events:
            async for event in events:
                yield event
    # Only inject turn-specific notes on step 1 of this turn
    turn.pending_skill_note = ""


def _results_that_stay(turn: Turn, messages: list[ChatMessage]) -> int:
    """How many of the newest results stay whole: two, or in a small window only the newest when both take too much."""
    newest = [estimate_tokens(m.content or "") for m in messages if m.role == "tool"][-2:]
    most = turn.budget.limit(turn.budget.kept_tool_results)
    return 1 if most is not None and sum(newest) > most else 2


async def _shorten_this_turn(
    turn: Turn, active_messages: list[ChatMessage], archive_manifest: str
) -> AsyncIterator[StreamEvent]:
    """Shorten long outputs of tools first, and put whole steps away when that was not enough."""
    pruned_msgs, prune_outcome = prune_intra_turn_tool_outputs(
        messages=active_messages,
        pruned_stubs=turn.pruned_tool_stubs,
        scratch_dir=turn.ws_layout.scratch_dir,
        turn_index=turn.index,
        before_tokens=_size(turn, turn.assembled),
        soft_token_cap=turn.long_from,
        target_floor_tokens=turn.shorten_to,
        keep_recent_tools=_results_that_stay(turn, active_messages),
    )
    if prune_outcome is not None:
        turn.forget_prefix()
        turn.assembled = _put_together(turn, pruned_msgs, archive_manifest)
        prune_outcome.after_tokens = _size(turn, turn.assembled)
        TranscriptLogger.append_marker(
            turn.paths.transcript_path,
            "intra_turn_prune",
            {
                "turn_index": turn.index,
                "pruned_outputs": prune_outcome.archived_messages,
                "before_tokens": prune_outcome.before_tokens,
                "after_tokens": prune_outcome.after_tokens,
            },
        )
        await turn.archiver.note(turn.session, prune_outcome, "archive", automatic=True)
        yield StreamEvent(type="rollover", data=prune_outcome.model_dump())
    if _size(turn, turn.assembled) > turn.long_from:  # what the model wrote itself can be the largest part
        if await turn.archiver.will_sum_up(turn.session, turn.adapter, turn.index, steps=True):
            yield _SUMS_UP
        fewer = await turn.archiver.put_away_steps(
            session=turn.session, layout=turn.ws_layout, turn_index=turn.index, context_length=turn.context_length,
            adapter=turn.adapter, cancel_event=turn.cancel,
        )
        if fewer.triggered:
            turn.forget_prefix()
            archive_manifest = "" if turn.in_job else fewer.manifest
            left = [r.message for r in await turn.store.get_active_turns(turn.session.id)]
            turn.assembled = _put_together(turn, apply_pruned_tool_stubs(left, turn.pruned_tool_stubs), archive_manifest)
            yield StreamEvent(type="rollover", data=fewer.model_dump())


def _asked_before(turn: Turn) -> str:
    """The last work the user asked for, before messages such as "continue" and questions in between."""
    from harnass.engine.verification import Size, size_of  # not on import: it would import the tools too early

    asked = (m.content for m in reversed(turn.prior_messages) if m.role == "user" and not m.name)
    return next((text for text in asked if not reasoning_budget.goes_on(text) and size_of(text)[0] != Size.QUESTION), "")


async def _advise(turn: Turn) -> reasoning_budget.Advice:
    """How much the app suggests the model thinks for this message. Asks no model."""
    from harnass.engine import verification  # not on import: it would import the tools too early

    session, config = turn.session, turn.config
    model, task = session.active_model_id, turn.about or turn.user_text
    online = turn.adapter.is_away(model)
    repairs = turn.name == JOB_CHECK
    goes_on = repairs or reasoning_budget.goes_on(task)
    if turn.step == 1:
        turn.failed_before = reasoning_budget.failed_before(session.id) + int(repairs) if goes_on else 0
    if online and repairs and config.repair_max_cost and turn.budget_left is None:  # read once in a message
        spent = sum((await turn.store.cloud_spending(session_id=session.id)).costs.values())
        turn.budget_left = max(0.0, config.repair_max_cost - reasoning_budget.spent_on_repair(session.id, task, spent))
    errors = turn.failed_before + sum(turn.failures.values()) + int(turn.repair_asked)
    reasoning_budget.note_failures(session.id, errors)
    checks = verification.decide(config.verification_level, task, context_length=turn.context_length, online=online)
    facts = reasoning_budget.Facts(
        task=task,
        before=_asked_before(turn) if goes_on and not repairs else "",
        levels=tuple(ModelDialectRegistry.get_profile(model).reasoning_levels),
        context_length=turn.context_length,
        write_speed=None if online else reasoning_budget.speed_of(model),
        errors=errors,
        checks=checks.level.value,
        online=online,
        budget_left=turn.budget_left,
        budget=config.repair_max_cost or None,
        plain_server=config.plain_server,
        max_output_tokens=config.max_output_tokens,
    )
    return reasoning_budget.advise(facts)


def _how_much_to_think(turn: Turn) -> dict[str, Any]:
    """The fields that say how much the model may think in this step."""
    session, level = turn.session, turn.session.reasoning_level or None
    if turn.reasoning_auto and turn.advice is not None:
        level = turn.advice.effort or None  # empty: the model has no choice, so its usual one
    if turn.thinks_shortly and session.provider != ProviderType.LLAMA_CPP:
        level = "off"
    turn.effective_level = ModelDialectRegistry.resolve_reasoning_level(session.active_model_id, session.reasoning_mode, level)
    fields = ModelDialectRegistry.build_reasoning_extra_body(
        session.active_model_id, session.reasoning_mode, reasoning_level=level, preserve_thinking=session.preserve_thinking
    )
    if turn.thinks_shortly:
        # The built-in engine ends a thought by itself. So the prompt stays as it is, and nothing has to be read again
        fields["thinking_budget_tokens"] = SHORT_THOUGHT
    return fields


async def make_request(turn: Turn) -> None:
    """Decide how the model is asked: how much it thinks, how freely it writes, and how long the answer may be."""
    if not turn.prev_prefix_hash or turn.prev_prefix_len == 0:
        turn.kv_status = "Cold"
    elif turn.model_switched and turn.step == 1:
        turn.kv_status = "Re-prefilled"
    elif turn.assembled.kv_hit_check_hash == turn.prev_prefix_hash:
        turn.kv_status = "Warm"
    else:
        turn.kv_status = "Re-prefilled"

    session = turn.session
    advice = await _advise(turn)
    # Only where the user picked Auto, or left it unset and allowed it. A picked effort always counts
    auto = reasoning_budget.is_auto(
        session.reasoning_level,
        thinking_mode=session.reasoning_mode == ReasoningMode.THINK,
        adaptive_unset=turn.config.adaptive_reasoning,
    ) or reasoning_budget.is_auto(turn.config.reasoning_effort)  # `--effort auto` of a headless run
    if not auto:
        turn.advice = advice
    elif turn.advice is None or not turn.reasoning_auto:  # one effort for the whole message
        turn.advice = reasoning_budget.stay_with(session.id, session.active_model_id, advice)
    turn.reasoning_auto = auto
    most = turn.advice.max_tokens if turn.reasoning_auto else turn.config.max_output_tokens
    turn.request = ProviderRequest(
        model_id=turn.session.active_model_id,
        messages=turn.assembled.messages,
        tools=turn.assembled.tools,
        max_tokens=most,
        reasoning_mode=turn.session.reasoning_mode,
        dialect=turn.dialect,
        use_anthropic_endpoint=turn.config.prefer_anthropic_endpoint,
        cache_prompt=turn.config.cache_prompt,
        extra_body=_how_much_to_think(turn),
        chat_id=turn.session.id,
    )
    _keep_calls_to_schema(turn)
    if turn.session.chat_only:
        # An answer that has to keep to something is written with less freedom
        grounded = _keeps_to_something(turn)
        turn.request.temperature, turn.request.top_p = (0.2, 0.9) if grounded else (None, None)

    exact_size = await turn.adapter.count_tokens(turn.request)
    if exact_size is not None:
        token_scale.learn(
            turn.session.id, turn.session.active_model_id, turn.assembled.estimated_tokens, exact_size
        )
    turn.prompt_size = exact_size or _size(turn, turn.assembled)
    headroom = split(turn.long_from, turn.shorten_to, turn.context_length).room_for_answer(turn.prompt_size)
    if headroom is not None:
        turn.request.max_tokens = min(turn.request.max_tokens, headroom)
        turn.request.room = headroom


def _keep_calls_to_schema(turn: Turn) -> None:
    """With the setting on, an engine that makes a grammar of the tools allows no argument they do not name."""
    adapter, request = turn.adapter, turn.request
    if (
        turn.config.constrained_tool_calls == "auto"
        and request.tools
        and getattr(adapter, "keeps_calls_to_schema", False)
        and not adapter.is_away(request.model_id)
    ):
        request.tools = constrained(request.tools)
        request.extra_body |= adapter.constrained_fields


async def make_sure_it_fits(turn: Turn) -> AsyncIterator[StreamEvent]:
    """A chat that is not shortened by itself can outgrow the model. Then say so, instead of asking in vain."""
    if turn.session.rollover_mode == RolloverMode.AUTO:
        return
    budget = split(turn.long_from, turn.shorten_to, turn.context_length)
    if budget.fits(turn.prompt_size):
        return
    choice = "Do nothing" if turn.session.rollover_mode == RolloverMode.OFF else "Remind me first"
    full = await turn.end_with_error(
        f"The chat no longer fits into what the model can hold: about {turn.prompt_size:,} of {budget.window:,} tokens,"
        f" and the answer needs room too. 'When a chat gets long' is set to {choice}, so nothing was shortened."
        " Archive or compress the chat, or start the next task fresh."
    )
    full.data["context_full"] = True  # so that a long job asks, and does not count it as a failed try
    yield full


def _keeps_to_something(turn: Turn) -> bool:
    return bool(
        turn.in_plain_chat
        and (
            turn.calc_check is not None
            or turn.sources
            or any(a.kind != "image" for a in turn.attached)
            or turn.web_outputs
            or (turn.session.web_enabled and turn.web_note)
        )
    )


async def ask_model(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Ask the model, and pass on what it writes while it writes."""
    segmenter = StreamSegmenter(dialect=turn.dialect)
    # A warm cache means the engine only reads what was added since its last answer
    warm = turn.kv_status == "Warm"
    reply = turn.reply = Reply(
        away=turn.adapter.is_away(turn.session.active_model_id),
        unread_tokens=turn.assembled.tokens_from(turn.prev_prefix_len) if warm else turn.assembled.estimated_tokens,
        # In a plan and in Chat mode, a call in a code block is only an example
        calls_as_code=not turn.session.chat_only and not turn.plan_mode,
    )
    read_speed = READ_SPEED.get(turn.session.active_model_id)
    prefill_label = (
        f"Processing prompt (~{turn.prompt_size:,} tok · KV {turn.kv_status}) · waiting for model"
        if turn.step == 1
        else f"Analyzing tool output (step {turn.step} · ~{turn.prompt_size:,} tok · KV {turn.kv_status})"
    )
    yield StreamEvent(
        type="status",
        data={
            "stage": "prefill",
            "label": prefill_label,
            "step": turn.step,
            "prompt_tokens": turn.prompt_size,
            # What a service on the internet keeps in its memory is not known here
            "kv_status": None if reply.away else turn.kv_status,
            "model_id": turn.session.active_model_id,
            "expected_seconds": round(reply.unread_tokens / read_speed, 1) if read_speed else None,
            "user_message_id": turn.user_message_id,
        },
    )

    try:
        async with aclosing(_listen(turn, reply, segmenter)) as events:
            async for event in events:
                yield event
    except ProviderError as exc:
        can_ask_again = turn.broken_off < _MAX_BROKEN_OFF and turn.step < turn.last_step and not turn.stop_wanted
        if exc.passing and reply.away and can_ask_again:
            # Half an answer is no use, and nothing of it was carried out. So the same question again
            turn.broken_off += 1
            if reply.shown:
                yield StreamEvent(type="content_recalled", data={"text": reply.shown})
            label = "The connection broke off in the middle of the answer. Asking again"
            yield StreamEvent(type="status", data={"stage": "waiting", "label": label})
            turn.then = Then.NEXT_STEP
            return
        partial = reply.read(turn.dialect)
        yield await turn.end_with_error(str(exc), partial.content, partial.thinking)
        return

    rem_vis, rem_think = segmenter.flush()
    if rem_think:
        yield StreamEvent(type="thinking_delta", data={"delta": rem_think})
    if rem_vis:
        yield StreamEvent(type="content_delta", data={"delta": rem_vis})


async def _listen(turn: Turn, reply: Reply, segmenter: StreamSegmenter) -> AsyncIterator[StreamEvent]:
    """Pass on what the engine sends, until the answer is whole, the user stops it, or it repeats itself."""
    brake, told_at = Brake(), 0.0
    stream = turn.adapter.stream_chat(turn.request, turn.cancel)
    async with aclosing(until_cancelled(stream, turn.cancel)) as chunks:
        async for chunk in chunks:
            if turn.stop_wanted:
                break
            if chunk.waiting:
                yield StreamEvent(type="status", data={"stage": "waiting", "label": chunk.waiting})
                reply.t_start = time.perf_counter()  # waiting for the internet is not part of the answer
                continue
            for event in _news_of_the_engine(chunk, reply):
                yield event
            reply.take_numbers(chunk)
            if (
                chunk.tool_call_deltas and brake.loops_in_call(chunk.tool_call_deltas)
                or chunk.content_delta and brake.loops("answer", chunk.content_delta)
                or chunk.thinking_delta and brake.loops("thinking", chunk.thinking_delta)
            ):
                reply.looped = True
            if chunk.tool_call_deltas:
                reply.tool_deltas.extend(chunk.tool_call_deltas)
                if (now := time.perf_counter()) - told_at >= _TELL_EVERY_S:
                    told_at = now
                    yield StreamEvent(type="tool_writing", data=what_is_written(reply.tool_deltas))
            if chunk.thinking_delta:
                reply.api_thinking_parts.append(chunk.thinking_delta)
                yield StreamEvent(type="thinking_delta", data={"delta": chunk.thinking_delta})
            if chunk.content_delta:
                reply.raw_content_parts.append(chunk.content_delta)
                visible, thought = segmenter.feed(chunk.content_delta)
                if recalled := segmenter.take_recalled():
                    reply.shown = ""
                    yield StreamEvent(type="content_recalled", data={"text": recalled})
                if thought:
                    yield StreamEvent(type="thinking_delta", data={"delta": thought})
                if visible:
                    reply.shown += visible
                    yield StreamEvent(type="content_delta", data={"delta": visible})
                if reply.calls_as_code and "`" in visible and not reply.tool_deltas:
                    called, rest = take_written_calls(reply.shown)
                    if called:  # what comes now would be guesses about the result
                        kept = os.path.commonprefix([reply.shown, rest])
                        yield StreamEvent(type="content_recalled", data={"text": reply.shown.removeprefix(kept)})
                        break
            if reply.looped:
                break


def _news_of_the_engine(chunk: ProviderStreamChunk, reply: Reply) -> Iterator[StreamEvent]:
    """Say how far the engine is with loading the model and with reading the prompt."""
    if loading := chunk.load_progress:
        yield StreamEvent(type="model_loading", data={"model": loading.model, "fraction": loading.fraction})
        reply.t_start = time.perf_counter()  # loading is not part of the answer
    if progress := chunk.prompt_progress:
        yield StreamEvent(
            type="prompt_progress",
            data={"fraction": round(progress.fraction, 3), "seconds_left": progress.seconds_left},
        )
