"""The order in which a message is worked on."""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import aclosing

from harnass.engine.turn import answer, asking, ending, opening, tools
from harnass.engine.turn.state import Then, Turn
from harnass.models import StreamEvent

# A phase tells what happens as events, or just does its work when there is nothing to tell
Phase = Callable[[Turn], AsyncIterator[StreamEvent] | Awaitable[None]]

_BEGINNING: tuple[Phase, ...] = (
    opening.open_session,
    opening.find_context,
    opening.take_files,
    opening.check_facts,
    opening.choose,
    opening.save_question,
)
_STEP: tuple[Phase, ...] = (
    asking.stop_if_wanted,
    asking.shorten_chat,
    asking.assemble,
    asking.make_request,
    asking.make_sure_it_fits,
    asking.ask_model,
    answer.read_answer,
    answer.save_answer,
)
# A model that calls a tool goes on working. One that calls none wants to be finished
_WITH_CALLS: tuple[Phase, ...] = (tools.run_tools, tools.note_changes, tools.keep_results)
_WITHOUT_CALLS: tuple[Phase, ...] = (
    ending.wake_up,
    ending.run_checks,
    ending.ask_for_review,
    ending.compare_with_task,
    ending.look_again,
    ending.try_small_mistakes,
    ending.finish,
)


async def run(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Yield what happens, until the model is done, the user stops it or a limit is reached."""
    for phase in _phases(turn):
        work = phase(turn)
        if inspect.isawaitable(work):
            await work
            continue
        async with aclosing(work) as events:  # type: ignore[type-var]
            async for event in events:
                yield event


def _phases(turn: Turn) -> Iterator[Phase]:
    """Every phase in its order. What comes next is decided when the phase before it is done."""
    yield from _BEGINNING
    while turn.step < turn.last_step:
        turn.step += 1
        turn.then = Then.GO_ON
        for phase in _step(turn):
            yield phase
            if turn.then is not Then.GO_ON:
                break
        if turn.then is Then.END:
            return
    yield ending.out_of_steps


def _step(turn: Turn) -> Iterator[Phase]:
    yield from _STEP
    yield from _WITH_CALLS if turn.parsed.tool_calls else _WITHOUT_CALLS
