"""Helps a model that goes in circles.

First the app tells it what it did, what came back each time and what is wrong with that. A model sees its steps one by one,
and often does not notice that they repeat. If that does not help, it begins once more: its wrong attempts go away, because
a small model copies what stands in front of it, and only the report about them stays. Only then the message ends.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncIterator
from enum import Enum

from harnass.config import TerminalMode
from harnass.engine.kept_thoughts import end_of_thought
from harnass.engine.progress import CIRCLING_STEPS, Done
from harnass.engine.turn.state import Turn
from harnass.models import FRESH_START, StreamEvent
from harnass.scrubber import SecretScrubber

_SAME_STEP = 2  # so many steps in a row without anything new: with the first one, the same was done three times
_SAME_CHANGE, _CHANGED_ENOUGH = 3, 5  # how often one change is made
_NO_CHANGE = 60  # steps without the change that was asked for
_MOST_STEPS, _THOUGHT, _CHECKED = 6, 400, 700


class Circle(Enum):
    """How a model gets nowhere, in the words for the user."""

    SAME_STEP = "The last steps brought nothing new."
    SAME_ERROR = "The same call failed three times with the same error."
    KNOWN_ERROR = "An error came back that was there before."
    SAME_CHANGE = "The same change was made three times."
    NO_CHANGE = f"{_NO_CHANGE} steps went by without a change."
    SAME_LINES = "The model wrote the same lines again and again."


_ADVICE = {
    Circle.SAME_STEP: "You have these results already, and asking again brings nothing new.",
    Circle.SAME_ERROR: "As long as nothing else changes, the error stays the same. "
    "Read what it says word by word, and look at the place that it names before you try again.",
    Circle.KNOWN_ERROR: "All these ways failed, so the cause is somewhere else. Read the code that this place uses. What is needed "
    "here may have to come from another place, for example as an argument.",
    Circle.SAME_CHANGE: "You make a change, take it back and make it again. Run the code once and read what it says, "
    "before you change this place again.",
    Circle.NO_CHANGE: "You know enough by now.",
    Circle.SAME_LINES: "Write every line once, and work in small steps.",
}


def look(turn: Turn, *, came_back: bool, known_error: bool) -> tuple[Circle, bool] | None:
    """Say which circle this step belongs to, and whether words do not help any more. Nothing if it gets somewhere."""
    progress = turn.progress
    if came_back:
        return Circle.SAME_ERROR, turn.warned
    if turn.attempts.hopeless:
        return Circle.KNOWN_ERROR, True
    if known_error:
        return Circle.KNOWN_ERROR, False
    if progress.nothing_new >= (CIRCLING_STEPS if turn.began_again or not helps(turn) else CIRCLING_STEPS - 1):
        return Circle.SAME_STEP, True
    if progress.nothing_new == _SAME_STEP:
        return Circle.SAME_STEP, False
    if progress.same_change in (_SAME_CHANGE, _CHANGED_ENOUGH):
        return Circle.SAME_CHANGE, progress.same_change == _CHANGED_ENOUGH
    # As long as every step finds something new, it is no circle, however long it takes
    if turn.must_act and progress.steps_without_edit and progress.steps_without_edit % _NO_CHANGE == 0:
        return Circle.NO_CHANGE, False
    return None


def helps(turn: Turn) -> bool:
    """Whether the app says something. In Chat there is hardly anything to repeat."""
    return turn.config.help_when_stuck and not turn.session.chat_only


def _in_one_line(text: str) -> str:
    return " ".join(text.split())


def _steps(done: list[Done]) -> list[str]:
    """The last steps, each one once and with how often it was made."""
    often = Counter(done)
    last = list(dict.fromkeys(reversed(done)))[:_MOST_STEPS]
    return [f"- {one.what}{f' ({often[one]} times)' if often[one] > 1 else ''} -> {one.came}" for one in reversed(last)]


def report(turn: Turn, circle: Circle) -> str:
    """What the model did, what it thought, what is wrong with it, and what it should do now."""
    can_change = not turn.plan_mode and turn.session.terminal_mode != TerminalMode.BASIC
    lines = [circle.value]
    if turn.progress.done:
        lines += ["What you did last, and what came back:", *_steps(turn.progress.done)]
    if ways := turn.attempts.ways():
        lines += ["What you changed and what failed after it. Do not try these again:", *ways]
    thought = "" if circle is Circle.SAME_LINES else end_of_thought(turn.parsed.thinking, _THOUGHT) or turn.parsed.content[-_THOUGHT:]
    if thought := _in_one_line(thought):
        lines.append(f'What you thought last: "{thought}"')
    if turn.last_check:
        lines.append(f"What the app found in your work, and what is still open: {_in_one_line(turn.last_check[:_CHECKED])}")
    changed = ", ".join(sorted(turn.craft_changed_files)[:12])
    lines.append(f"Files you changed for this message: {changed}." if changed else "You have not changed a file for this message yet.")
    now = "Make the change" if can_change and not changed else "Go on with the work" if can_change else "Go on"
    lines.append(
        f"What is wrong: {_ADVICE[circle]}\nSay in one sentence what your mistake was. Then do something else than before. "
        f"{now}, or give your answer if there is nothing left to do."
    )
    return SecretScrubber.scrub("\n".join(lines))


def tell(turn: Turn, circle: Circle) -> tuple[str, StreamEvent]:
    """The report for the model, and the event that shows it to the user."""
    text = report(turn, circle)
    return f"[The app looked at your work. {text}]", shown(circle, text)


def shown(circle: Circle, text: str) -> StreamEvent:
    """The line in the chat, with what the model was told behind it. After a reload, `timeline.ts` makes the same one."""
    return StreamEvent(type="report", data={"for_user": f"{circle.value} The app told the model what went wrong.", "detail": text})


def may_begin_again(turn: Turn) -> bool:
    """Whether the model gets a fresh start. A long job has its own, for each try of a task."""
    return helps(turn) and not turn.began_again and not turn.in_job and turn.step < turn.very_last_step


async def begin_again(turn: Turn, circle: Circle) -> AsyncIterator[StreamEvent]:
    """Put all steps of this message away, and let the model begin again with the report behind the question."""
    text = report(turn, circle)
    for_user = f"{circle.value} The model begins again with a report, without its wrong attempts."
    # It goes away together with the steps, so the model does not see it twice. In the chat it stays
    await turn.tell_model(FRESH_START, f"{for_user}\n\n{text}")
    away = await turn.archiver.put_away_steps(
        session=turn.session, layout=turn.ws_layout, turn_index=turn.index, context_length=turn.context_length,
        report=f"[THIS IS A FRESH START. The app put away all steps you made for this message. Your changes are still in the files.\n{text}]",
    )  # fmt: skip
    if not away.triggered:
        return
    turn.began_again, turn.warned = True, False
    turn.forget_prefix()
    turn.progress.begin_again()
    turn.attempts.begin_again()
    turn.failures.clear()
    turn.recent_errors.clear()
    turn.looped_before = turn.only_thought = False
    turn.work_again()
    yield StreamEvent(type="report", data={"for_user": for_user, "detail": text})
