"""Before the end: a model that calls no tool wants to be finished. The app looks whether it really is."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any

from harnass.config import TerminalMode
from harnass.engine import chat_grounding, doc_lookup, doc_text
from harnass.engine.turn.state import Then, Turn
from harnass.models import ACT_NOW, CRAFT_REVIEW, TEST_CHECK, VERIFY_EDIT, StreamEvent

_ACT_NOW_TEXT = (
    "[If you have not made this change yet, make it now with edit. A description does not reach the files. "
    "If it is made or nothing has to change, say so in one sentence.]"
)
_WROTE_THE_SAME_TEXT = (
    "You wrote the same lines again and again, so the app stopped you. "
    "Make the next call now, or give a short answer if everything is done."
)
_ONLY_THOUGHT_TEXT = "You only thought, and gave no answer and made no call. Make the next call now, or give the answer."
_VERIFY_EDIT_TEXT = (
    "[Verify changes] You edited code files without running a check after your last edit. "
    "Use `run` once to verify they compile, import, or execute cleanly before finishing."
)
_CRAFT_REVIEW_TEXT = (
    "[Code craft review] Look over the files you just changed once for: "
    "(1) duplicated logic or missed helper reuse, (2) oversized functions or deep nesting, "
    "(3) naming and repo conventions, (4) leftover stubs or unhandled errors. "
    "Fix any clear issue now, or confirm cleanly in one sentence if everything looks idiomatic."
)
_CRAFT_REVIEW_MIN_FILES = 2
_CRAFT_REVIEW_MIN_LINES = 40


async def _say_and_go_on(turn: Turn, kind: str, text: str) -> StreamEvent:
    """Tell the model something and ask it again. The event begins a new paragraph on the screen."""
    await turn.tell_model(kind, text)
    turn.then = Then.NEXT_STEP
    return StreamEvent(type="content_delta", data={"delta": "\n\n"})


async def wake_up(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Get a model going again that repeated itself, only thought, or only described the change."""
    said, looped = turn.parsed.content.strip(), turn.reply.looped
    steps_left = turn.step < turn.last_step
    if looped and said and not (turn.session.chat_only or turn.looped_before) and steps_left:
        # In the middle of some work, it can go on when somebody tells it
        turn.looped_before = True
        yield await _say_and_go_on(turn, ACT_NOW, _WROTE_THE_SAME_TEXT)
        return
    if looped and (said or turn.only_thought or not steps_left):
        yield await turn.end_because("repeats", turn.parsed.content)
        return
    if turn.parsed.thinking.strip() and not (said or turn.cut_off and not looped):
        # Otherwise the message would just end, and the user would not know why
        if not turn.only_thought and steps_left:
            turn.only_thought = True
            await _say_and_go_on(turn, ACT_NOW, _ONLY_THOUGHT_TEXT)  # nothing was shown yet, so no new paragraph
            return
        if not turn.in_job and not turn.progress.changed_files:
            yield await turn.end_because("only_thought")
            return
    if turn.must_act and not turn.progress.changed_files and "```" in turn.parsed.content:
        # Small models often explain the right change and stop there, or say "I will do it now"
        turn.must_act = False
        yield await _say_and_go_on(turn, ACT_NOW, _ACT_NOW_TEXT)


async def run_checks(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Run the project's tests, and let the app look at the work itself."""
    if turn.checking and turn.checking.ready and turn.progress.changed_files:
        yield StreamEvent(type="status", data={"stage": "tests", "label": "Running the tests"})
        verdict = await turn.checking.after()
        turn.unverified_code_files.clear()
        if turn.stop_wanted:
            yield turn.end_stopped()
            return
        yield StreamEvent(type="test_check", data={"good": verdict.good, "for_user": verdict.for_user})
        if not verdict.good and not turn.repair_asked and turn.step < turn.very_last_step:
            turn.repair_asked = True
            await turn.tell_model(TEST_CHECK, f"{verdict.for_user}\n\n{verdict.for_model}")
            turn.work_again()
            return
    if turn.finishing:
        async with aclosing(_look(turn, turn.finishing.look())) as events:
            async for event in events:
                yield event


async def _look(turn: Turn, looks: AsyncIterator[Any]) -> AsyncIterator[StreamEvent]:
    """Pass on how a look at the work goes, and give the model back what was found."""
    found = None
    async with aclosing(looks) as seen:  # type: ignore[type-var]
        async for one in seen:
            if isinstance(one, StreamEvent):
                yield one
            else:
                found = one
    if turn.stop_wanted:
        yield turn.end_stopped()
        return
    turn.unverified_code_files -= turn.finishing.good_files
    if found:
        yield await turn.give_back(found)
        turn.work_again()


async def ask_for_review(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Ask the model once to try out what it changed, and once to read a larger change again."""
    if turn.in_job or turn.plan_mode or turn.session.chat_only or turn.step >= turn.last_step:
        return
    tested = turn.checking and turn.checking.ready
    can_run = turn.session.terminal_mode != TerminalMode.BASIC
    if turn.config.verify_after_edit and can_run and turn.unverified_code_files and not tested and not turn.verify_nudged:
        turn.verify_nudged = True
        yield StreamEvent(type="verify_nudge", data={"files": sorted(turn.unverified_code_files)})
        yield await _say_and_go_on(turn, VERIFY_EDIT, _VERIFY_EDIT_TEXT)
        return
    large = len(turn.craft_changed_files) >= _CRAFT_REVIEW_MIN_FILES or turn.craft_changed_lines >= _CRAFT_REVIEW_MIN_LINES
    if turn.config.code_craft_review and large and not turn.craft_reviewed:
        turn.craft_reviewed = True
        yield await _say_and_go_on(turn, CRAFT_REVIEW, _CRAFT_REVIEW_TEXT)


async def compare_with_task(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Compare the work with what the user asked for, rule by rule."""
    if not turn.finishing:
        return
    if turn.finishing.compares and turn.step < turn.very_last_step:
        looks = turn.finishing.compare(turn.adapter, turn.session, turn.context_length)
        async with aclosing(_look(turn, looks)) as events:
            async for event in events:
                yield event
        if turn.then is not Then.GO_ON:
            return
    if left_over := turn.finishing.left_over:
        yield await turn.end_because("rules_left", turn.parsed.content, left_over)


async def finish(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Nothing speaks against it: the answer is done."""
    done: dict[str, Any] = {
        "content": turn.parsed.content,
        "thinking": turn.parsed.thinking,
        "steps_executed": turn.step - 1,
        "cut_off": turn.cut_off,
    }
    if turn.in_plain_chat:
        grounding = chat_grounding.verify_chat_answer(
            turn.parsed.content,
            user_text=turn.user_text,
            sources=turn.sources,
            inline_doc_texts=[doc_text.in_message(a) for a in turn.attached if a.kind != "image" and a.use == "whole"],
            web_outputs=turn.web_outputs,
            calc_note=turn.calc_check.formatted if turn.calc_check else "",
            freshness_nudge=turn.freshness_nudge,
            doc_miss=doc_lookup.DOC_MISS_NOTE in turn.from_files,
        )
        if grounding is not None:
            done["grounding"] = grounding.model_dump()
    turn.then = Then.END
    yield StreamEvent(type="done", data=done)


async def out_of_steps(turn: Turn) -> AsyncIterator[StreamEvent]:
    """The limit is reached. Look once more, so that the user knows where it stands, and the model after "continue"."""
    if turn.finishing:
        async with aclosing(turn.finishing.look()) as looks:
            async for seen in looks:
                yield seen if isinstance(seen, StreamEvent) else await turn.give_back(seen)
    yield await turn.end_because("max_steps_per_turn")
