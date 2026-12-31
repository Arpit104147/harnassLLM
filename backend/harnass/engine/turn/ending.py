"""Before the end: a model that calls no tool wants to be finished. The app looks whether it really is."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import aclosing
from pathlib import Path
from typing import Any

from harnass.config import TerminalMode
from harnass.engine import chat_grounding, doc_lookup, doc_text
from harnass.engine.kept_thoughts import MOST, end_of_thought
from harnass.engine.rule_check import Note
from harnass.engine.skill_choice import orders_change
from harnass.engine.turn import stuck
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
_THOUGHT_TOO_LONG = "Your thinking became so long that it was cut off, and nothing came after it."
_END_OF_THOUGHT = "This was the end of it:\n\n<your_thinking>\n{end}\n</your_thinking>"
_BEGIN_TO_WORK = "Do not plan it all again. Make the next call now, one small step, for example the first file. Then the next one."
_BEGIN_TO_ANSWER = "Do not think it all through again. Give the answer now."
_BEGIN = "Do not think it all through again. Make the next call now, or give the answer."
_ROOM_TO_GO_ON = 1_000  # tokens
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
_REPAIR_TEXT = "Change the code so that this test passes. Do not change the task or the project's tests."
_TASK_LETTERS = 1_500  # of the user's message, for the second look


async def _say_and_go_on(turn: Turn, kind: str, text: str) -> StreamEvent:
    """Tell the model something and ask it again. The event begins a new paragraph on the screen."""
    await turn.tell_model(kind, text)
    turn.then = Then.NEXT_STEP
    return StreamEvent(type="content_delta", data={"delta": "\n\n"})


def _letters(room: int | None) -> int:
    """How much of its thought a model gets back that was cut off: about a tenth of the tokens left."""
    return 6_000 if room is None else min(MOST, room // 3)


def _can_go_on(turn: Turn) -> bool:
    """Whether it helps to ask again after a thought that was too long. Not if the model was told to think shortly already."""
    return not turn.thinks_shortly and (turn.room is None or turn.room > _ROOM_TO_GO_ON)


def _after_a_long_thought(turn: Turn) -> str:
    """Tell the model to begin. The end of its thought goes along, because the work in it would be lost."""
    end = end_of_thought(turn.parsed.thinking, _letters(turn.room))
    if turn.session.chat_only or turn.plan_mode:
        now = _BEGIN_TO_ANSWER
    else:
        now = _BEGIN_TO_WORK if turn.in_job or orders_change(turn.user_text) else _BEGIN
    return f"{_THOUGHT_TOO_LONG} {_END_OF_THOUGHT.format(end=end)}\n\n{now}"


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
        if steps_left and stuck.may_begin_again(turn):
            async with aclosing(stuck.begin_again(turn, stuck.Circle.SAME_LINES)) as events:
                async for event in events:
                    yield event
            if turn.began_again:
                return
        yield await turn.end_because("repeats", turn.parsed.content)
        return
    if turn.parsed.thinking.strip() and not said:
        # Otherwise the message would just end, and the user would not know why
        too_long = turn.cut_off and not looped
        if steps_left and (_can_go_on(turn) if too_long else not turn.only_thought):
            if turn.cut_off:  # the next thought would become as long. After the second time, this holds until the end
                turn.think_shortly_to = turn.very_last_step if turn.think_shortly_to else turn.step + 1
            turn.only_thought = turn.only_thought or not too_long
            text = _after_a_long_thought(turn) if too_long else _ONLY_THOUGHT_TEXT
            await _say_and_go_on(turn, ACT_NOW, text)  # nothing was shown yet, so no new paragraph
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
    if turn.checking and turn.progress.changed_files:
        await turn.checking.look_again()
    if turn.checking and turn.checking.ready and turn.progress.changed_files:
        yield StreamEvent(type="status", data={"stage": "tests", "label": "Running the tests"})
        verdict = await turn.checking.after()
        turn.unverified_code_files.clear()
        if turn.finishing:
            turn.finishing.note_tests(turn.checking.last)
        if turn.stop_wanted:
            yield turn.end_stopped()
            return
        turn.tests_good = verdict.good
        seen = {"good": verdict.good, "outcome": verdict.outcome.value, "for_user": verdict.for_user}
        ended = turn.checking.last.status.value if turn.checking.last else ""
        await turn.store.add_check_result(
            turn.session.id, turn.index, outcome=verdict.outcome.value, good=verdict.good, status=ended
        )
        yield StreamEvent(type="test_check", data=seen)
        if verdict.good:
            turn.last_check = ""
            why_not = "" if verdict.outcome.value == "passed" else "the project's tests did not all run and pass."
            async with aclosing(_mutation(turn, why_not)) as events:
                async for event in events:
                    yield event
            if turn.stop_wanted:
                yield turn.end_stopped()
                return
        elif not turn.repair_asked and turn.step < turn.very_last_step:
            turn.repair_asked = True
            await turn.tell_model(TEST_CHECK, f"{verdict.for_user}\n\n{verdict.for_model}")
            turn.work_again()
            return
    elif turn.checking and not turn.checking.ready and turn.progress.changed_files:
        async with aclosing(_mutation(turn, "the project has no tests that the app can run.")) as events:
            async for event in events:
                yield event
    if turn.finishing:
        async with aclosing(_look(turn, turn.finishing.look())) as events:
            async for event in events:
                yield event


async def _mutation(turn: Turn, why_not: str = "") -> AsyncIterator[StreamEvent]:
    """Mutation testing, where the settings ask for it at this level: after tests that pass. Else say why not, once."""
    from harnass.engine import mutation, verification  # they need the checks, which need the tools

    checking = turn.checking
    if turn.finishing is None or checking is None or not verification.mutation_wanted(turn.config):
        return
    runs = mutation.terminal_tests(checking.terminal, checking.session)
    async with aclosing(turn.finishing.mutate(checking.command or "", runs, why_not)) as events:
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
    turn.last_check = ""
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


async def look_again(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Once at the end of an answer that changed code: a fresh look, whose mistakes count only if a test proves them."""
    from harnass.engine import second_look  # it needs the tools, which need the loop

    reviewer = turn.loop.reviewer
    if reviewer is None or turn.finishing is None:
        return
    cancel = turn.cancel or asyncio.Event()
    if turn.proven:  # after the one repair: did it work?
        proofs, turn.proven = turn.proven, []
        yield StreamEvent(type="status", data={"stage": "tests", "label": "Running the test of the second look"})
        results = [await reviewer.run_one(turn.session, p.placed, p.mistake.test, cancel) for p in proofs]
        if turn.stop_wanted:
            yield turn.end_stopped()
            return
        repaired = all(result.ok for result in results)
        if repaired and turn.config.memory_enabled and turn.session.workspace_root:
            from harnass.engine.memory import project_of, remember_fixes

            fixes = [(p.mistake.file, p.mistake.what) for p in proofs]
            place, project = turn.session.workspace_root, project_of(turn.session.workspace_root, turn.session.worktree_base_root)
            await remember_fixes(turn.store, project, fixes, session_id=turn.session.id, files_root=Path(place))
        said = second_look.repair_text(proofs)[0]
        end = "and it is repaired" if repaired else "which is not repaired"
        yield StreamEvent(type="test_check", data={"good": repaired, "for_user": f"{said}, {end}."})
        return
    if (
        turn.second_looked
        or turn.in_job
        or turn.plan_mode
        or turn.session.chat_only
        or not turn.config.second_look
        or os.environ.get(second_look.OFF_ENV)
        or turn.tests_good is False
        or turn.step >= turn.very_last_step
    ):
        return
    turn.second_looked = True
    diff = second_look.diff_of(turn.finishing.edits())
    if not diff:
        return
    root = Path(turn.session.workspace_root)
    command = await reviewer.command(turn.session, turn.checking)
    runner = second_look.find_runner(command, root) if command else None
    sample = await asyncio.to_thread(second_look.find_sample, root, runner) if runner else None
    if runner is None or sample is None:
        return
    yield StreamEvent(type="status", data={"stage": "tests", "label": "Looking over the answer again"})
    look = await reviewer.look(
        turn.adapter,
        turn.session,
        task=turn.user_text.strip()[:_TASK_LETTERS],
        diff=diff,
        runner=runner,
        sample=sample,
        cancel=cancel,
        tests="all pass." if turn.tests_good else "",
        context_length=turn.context_length,
        ask_rules=True,
    )
    if turn.stop_wanted:
        yield turn.end_stopped()
        return
    if doubts := second_look.doubts_event(look.doubts):
        yield doubts
    if look.proofs:
        said, text = second_look.repair_text(look.proofs)
        turn.proven = look.proofs
        yield await turn.give_back(Note(said, f"{text}\n\n{_REPAIR_TEXT}"))
        turn.work_again()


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
