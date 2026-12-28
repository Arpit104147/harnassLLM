"""A model that thought for long before a step still knows its plan in the next ones.

Seen with Sarvam 105B: it planned the same job five times from the beginning, for 1.38 of the 1.90 rupees that the run cost.
"""

import pytest

from harnass.engine.kept_thoughts import MOST, letters_for, with_thoughts
from harnass.models import ChatMessage, StoredMessage, ToolCall
from harnass.providers.base import ProviderStreamChunk
from tests.fakes.project import Project
from test_stopping_turns import _Engine, _tool_call

PLAN = "Now I know the shop.\n\n" + "\n\n".join(f"{n}. A part of the plan, which says what has to change." for n in range(400))
END = "399. A part of the plan, which says what has to change."
NOTE = "\n\n[Before this step you thought for long. "


def _thinks(call: str, thought: str = PLAN) -> list[ProviderStreamChunk]:
    return [ProviderStreamChunk(thinking_delta=thought), _tool_call("read", call, path="a.txt")]


def _step(call: str, thought: str = "", results: int = 1) -> list[ChatMessage]:
    calls = [ToolCall(id=f"{call}{n}", name="read") for n in range(results)]
    said = ChatMessage(role="assistant", content="", thinking=thought, tool_calls=calls)
    return [said, *(ChatMessage(role="tool", content=f"result {c.id}", tool_call_id=c.id, name="read") for c in calls)]


async def test_the_next_steps_know_the_plan(shop: Project) -> None:
    (shop.root / "a.txt").write_text("x = 1\n")
    engine = shop.loop.adapter = _Engine(_thinks("c1"), _thinks("c2", "Hm."), [ProviderStreamChunk(content_delta="Done.")])
    events = [e async for e in shop.loop.run_turn(session=shop.session, user_text="Add invoices", engine_context_length=32_768)]
    assert events[-1].data["content"] == "Done."
    first, second, third = (r.messages for r in engine.requests)
    result = second[-1]
    assert result["role"] == "tool" and "x = 1" in result["content"].split(NOTE)[0]  # first what the tool said
    assert END in result["content"] and "Now I know the shop." not in result["content"]
    assert result["content"].endswith("Go on from there, with the result above.]")
    # What was read once stays the same to the letter, so that nobody has to read or pay it again
    assert second[: len(first)] == first and third[: len(second)] == second
    assert NOTE not in third[-1]["content"]  # a short thought is quickly thought again
    warm = [e.data["kv_status"] for e in events if e.type == "status" and e.data.get("stage") == "prefill"]
    assert warm[1:] == ["Warm", "Warm"]
    # Neither the screen nor the saved chat shows it as something that the tool said
    assert not any(NOTE.strip() in m.content for m in await shop.store.get_active_messages(shop.session.id))
    assert not any(NOTE.strip() in e.data["output"] for e in events if e.type == "tool_result")


async def test_a_model_that_gets_all_its_thoughts_gets_no_part_of_them(shop: Project) -> None:
    shop.session = await shop.store.update_session_settings(shop.session.id, preserve_thinking=True)
    engine = shop.loop.adapter = _Engine(_thinks("c1"), [ProviderStreamChunk(content_delta="Done.")])
    [e async for e in shop.loop.run_turn(session=shop.session, user_text="Add invoices", engine_context_length=32_768)]
    said, result = engine.requests[1].messages[-2:]
    assert said["reasoning_content"] == PLAN and NOTE not in result["content"]


@pytest.mark.parametrize(
    ("model", "keeps", "long_from", "letters"),
    [
        ("qwen", False, 10_000, 3_333),
        ("qwen", False, 1_000_000, MOST),
        ("qwen", True, 10_000, 0),
        ("cloud/sarvam/sarvam-105b", False, 40_000, 13_333),
        ("cloud/sarvam/sarvam-105b", True, 40_000, 13_333),  # the switch is only for models on this computer
        ("cloud/deepseek/deepseek-flash", False, 40_000, 0),  # this service wants every thought back as it was
        ("cloud/anthropic/claude", False, 40_000, 0),
    ],
)
def test_how_much_goes_back(shop: Project, model: str, keeps: bool, long_from: int, letters: int) -> None:
    session = shop.session.model_copy(update={"active_model_id": model, "preserve_thinking": keeps})
    assert letters_for(session, long_from) == letters


def test_it_stands_behind_the_last_result_of_its_step() -> None:
    talk = [ChatMessage(role="user", content="Add invoices"), *_step("a", PLAN, results=3), *_step("b")]
    with_plan = with_thoughts(talk, 3_000)
    assert [NOTE in m.content for m in with_plan] == [False, False, False, False, True, False, False]
    assert with_plan[4].content.startswith("result a2" + NOTE) and NOTE not in talk[4].content
    assert with_thoughts(talk, 0) == talk
    assert "This was all of it" in with_thoughts(talk, 100_000)[4].content
    alone = [talk[0], ChatMessage(role="assistant", content="Done.", thinking=PLAN)]
    assert with_thoughts(alone, 3_000) == alone  # what came out of this thought is the answer


def test_who_thinks_for_long_every_time_does_not_fill_the_chat() -> None:
    talk = [ChatMessage(role="user", content="Add invoices"), *(m for n in "abcde" for m in _step(n, PLAN))]
    talk += [ChatMessage(role="user", content="And a report"), *_step("f", PLAN)]
    assert [m.content[7] for m in with_thoughts(talk, 3_000) if NOTE in m.content] == ["a", "b", "c", "f"]


def test_the_size_of_a_chat_counts_it(shop: Project) -> None:
    def size(thought: str) -> int:
        talk = [ChatMessage(role="user", content="Add invoices"), *_step("a", thought)]
        rows = [StoredMessage(id=n, session_id="s", turn_index=1, message=m) for n, m in enumerate(talk)]
        return shop.loop.archiver._estimate_active_tokens(shop.session, rows, [], long_from=30_000)

    assert 2_000 < size(PLAN) - size("Hm.") < 4_000
