"""A model forgets what it has thought as soon as it has used a tool, because only what it says goes along.

In a real task, a model planned the whole job five times from the beginning, each time before one small step, and that
was three quarters of the cost. So it gets the end of a long thought back, together with the result of that step.
"""

from __future__ import annotations

from harnass.engine.context_budget import THOUGHT_LETTERS, split
from harnass.models import ChatMessage, SessionInfo
from harnass.providers.cloud_services import split_id

MOST = THOUGHT_LETTERS  # letters of one thought, about 4,000 tokens
_LONG = 2_000  # letters. What is shorter is quickly thought again
_AT_ONCE = 3  # so many whole thoughts for each message of the user. Who still thinks for long then is not helped by it
_NOTE = (
    "[Before this step you thought for long. This was {what} of it:\n\n<your_thinking>\n{end}\n</your_thinking>\n\n"
    "Do not think it all through again. Go on from there, with the result above.]"
)


def end_of_thought(thinking: str, most: int) -> str:
    """The last part of a long thought. It often holds the finished plan."""
    text = thinking.strip()
    if len(text) <= most:
        return text
    end = text[-most:]
    whole = (end.partition(gap)[2] for gap in ("\n\n", "\n"))  # not from the middle of a line, if that is possible
    return next((part.strip() for part in whole if len(part) >= most * 0.9), end)


def keeps_all_thoughts(session: SessionInfo) -> bool:
    """Whether the model gets all of its thoughts back anyway."""
    away = split_id(session.active_model_id)
    return away[0].keeps_thoughts if away else session.preserve_thinking


def letters_for(session: SessionInfo, long_from: int) -> int:
    """How much of a thought goes back: about a tenth of a long chat, or nothing when the model gets all of them anyway."""
    return split(long_from, 0, thoughts_kept=keeps_all_thoughts(session)).kept_thought_letters


def with_thoughts(messages: list[ChatMessage], most: int) -> list[ChatMessage]:
    """Add the ends of long thoughts, each behind the last result of its step.

    That depends on nothing but these messages. So the beginning of the prompt stays the same, and is not read again.
    """
    if most <= 0:
        return messages
    out, room = list(messages), 0
    for at, message in enumerate(messages):
        if message.role == "user":
            room = _AT_ONCE * most
        if not message.tool_calls or len(message.thinking.strip()) <= _LONG:
            continue
        last = at
        while last + 1 < len(messages) and messages[last + 1].role == "tool":
            last += 1
        end = end_of_thought(message.thinking, most)
        if last > at and 0 < len(end) <= room:
            room -= len(end)
            note = _NOTE.format(what="all" if end == message.thinking.strip() else "the end", end=end)
            out[last] = out[last].model_copy(update={"content": f"{out[last].content}\n\n{note}"})
    return out
