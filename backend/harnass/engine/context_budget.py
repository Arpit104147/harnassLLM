"""One budget for everything that goes into a question to the model.

What the model can hold is shared out once: the answer and its thinking get their room first, and the rest is the
chat limit. Within the chat limit, the instructions, skills, found code, memory, the requirements of the user, the state
of the task, the latest messages and the results of the tools that stay each have a share. The parts of the app that
fill the prompt ask here how much they may take, so that no part takes the room of another.
"""

from __future__ import annotations

from dataclasses import dataclass

MEMORY_TOKENS = 250  # what the user asked to remember, as `memory.MAX_MEMORY_TOKENS`
SKILL_TOKENS = 350  # one skill that goes into the message whole
RETRIEVED_TOKENS = 1_500  # passages of files and code that were found for the question
STATE_TOKENS = 1_000  # requirements, and the list of what is done and what is still open
THOUGHT_LETTERS = 16_000  # the end of a long thought that goes back to the model, about 4,000 tokens
ANSWER_ROOM = 512  # less room for an answer is no use
TEMPLATE_ROOM = 128  # what the chat template of the engine adds


@dataclass(frozen=True)
class ContextBudget:
    """How the window of the model is shared out, in tokens (and letters for kept thoughts)."""

    window: int | None  # what the model can hold, when it is known
    chat: int  # from here on the chat is long and is shortened
    floor: int  # how short it gets then
    reserved_output: int  # the answer and its thinking
    system: int
    skills: int
    retrieved_code: int
    memory: int
    requirements: int
    task_state: int
    recent_turns: int
    kept_tool_results: int
    kept_thought_letters: int

    def room_for_answer(self, prompt_tokens: int) -> int | None:
        """How long the answer may be after a prompt of this size, or None when the window is not known."""
        if not self.window:
            return None
        return max(ANSWER_ROOM, self.window - prompt_tokens - TEMPLATE_ROOM)

    def fits(self, prompt_tokens: int) -> bool:
        """Whether a prompt of this size still leaves the model room for a useful answer."""
        return not self.window or prompt_tokens + ANSWER_ROOM + TEMPLATE_ROOM <= self.window


def split(chat: int, floor: int, window: int | None = None, *, thoughts_kept: bool = False) -> ContextBudget:
    """Share out the window of a model. `chat` and `floor` come from `archive.chat_limits`, which knows the settings.

    The shares that are fixed today stay as they are, and only become smaller where the chat itself is small.
    """
    window = window if isinstance(window, int) and window > 512 else None
    chat, floor = max(0, chat), max(0, min(floor, chat))
    reserved = window - chat if window and window > chat else chat // 3
    memory = min(MEMORY_TOKENS, chat // 20)
    skills = min(SKILL_TOKENS, chat // 10)
    retrieved = min(RETRIEVED_TOKENS, (window or chat) * 15 // 100, chat // 4)
    requirements = min(STATE_TOKENS, chat // 20)
    task_state = min(STATE_TOKENS, chat // 20)
    letters = 0 if thoughts_kept else min(THOUGHT_LETTERS, chat // 3)
    fixed = memory + skills + retrieved + requirements + task_state + letters // 4
    system = min(max(0, chat - floor - fixed), chat // 8)
    kept_tools = max(0, chat - floor - fixed - system)
    return ContextBudget(
        window=window, chat=chat, floor=floor, reserved_output=reserved, system=system, skills=skills,
        retrieved_code=retrieved, memory=memory, requirements=requirements, task_state=task_state,
        recent_turns=floor, kept_tool_results=kept_tools, kept_thought_letters=letters,
    )
