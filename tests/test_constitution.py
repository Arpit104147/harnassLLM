"""Six short rules that every model gets, in every mode, once at the very beginning."""

from harnass.engine.constitution import CONSTITUTION
from harnass.engine.explore import EXPLORE_SYSTEM_PROMPT
from harnass.engine.prompt import CHAT_SYSTEM_PROMPT, SYSTEM_PROMPT, estimate_tokens


def test_every_mode_begins_with_it() -> None:
    for instructions in (CHAT_SYSTEM_PROMPT, SYSTEM_PROMPT, EXPLORE_SYSTEM_PROMPT):
        assert instructions.startswith(f"{CONSTITUTION}\n\n") and instructions.count(CONSTITUTION) == 1


def test_it_stays_short() -> None:
    assert len(CONSTITUTION.splitlines()) == 7 and estimate_tokens(CONSTITUTION) <= 110
