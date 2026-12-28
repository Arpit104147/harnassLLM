"""A thought that is so long that it fills the whole answer is not the end of the message.

Seen with Sarvam 105B: it wrote a whole program in its thoughts, 15,072 tokens, and the app stopped without a changed file.
"""

import pytest

from harnass.config import ProviderType
from harnass.engine.kept_thoughts import end_of_thought
from harnass.engine.turn import ending
from harnass.models import ACT_NOW
from harnass.providers._streaming import build_anthropic_payload
from harnass.providers.base import ProviderRequest, ProviderStreamChunk
from harnass.providers.cloud_services import BY_ID
from tests.fakes.project import Project
from test_cloud_services import StandIn, ask, nothing_known  # noqa: F401 (the last one is used by its name)
from test_stopping_turns import _Engine, _tool_call

PLAN = "First I look at the shop.\n\n" + "Hm, or in another way?\n" * 40 + "\nNow the last version:\n\ndef invoice(order):\n    return order\n"
TOO_LONG = [ProviderStreamChunk(thinking_delta=PLAN), ProviderStreamChunk(finish_reason="length")]
WRITE = [_tool_call("edit", "c1", path="a.txt", new="x = 1\n")]
READ = [_tool_call("read", "c2", path="a.txt")]
DONE = [ProviderStreamChunk(content_delta="It is done.")]


async def _say(shop: Project, *steps: list) -> tuple[_Engine, list]:
    engine = _Engine(*steps)
    shop.loop.adapter = engine
    return engine, [e async for e in shop.loop.run_turn(session=shop.session, user_text="Add invoices", engine_context_length=32_768)]


def _thinks(engine: _Engine) -> list[bool]:
    """For each question: whether the model may think as it likes."""
    return ["thinking_budget_tokens" not in r.extra_body for r in engine.requests]


async def test_the_model_goes_on_with_the_end_of_its_thought(shop: Project) -> None:
    await shop.store.update_session_settings(shop.session.id, reasoning_level="on")
    engine, events = await _say(shop, TOO_LONG, WRITE, READ, DONE)
    assert (events[-1].type, events[-1].data["content"]) == ("done", "It is done.")
    assert (shop.root / "a.txt").read_text() == "x = 1\n"
    asked = engine.requests[1].messages[-1]
    assert asked["role"] == "user" and "def invoice(order):\n    return order" in asked["content"]
    assert asked["content"].endswith("Then the next one.")  # what it shall do now is the last thing it reads
    # It thinks only shortly for the one step in which it begins to work, and then as the user has chosen
    assert _thinks(engine) == [True, False, True, True]
    assert engine.requests[1].extra_body["chat_template_kwargs"] == {"enable_thinking": False}
    saved = await shop.store.get_active_messages(shop.session.id)
    assert [m.name for m in saved if m.role == "user"] == [None, ACT_NOW]


async def test_the_second_time_it_thinks_shortly_until_the_end(shop: Project) -> None:
    await shop.store.update_session_settings(shop.session.id, reasoning_level="on")
    engine, events = await _say(shop, TOO_LONG, WRITE, TOO_LONG, READ, READ, DONE)
    assert events[-1].data["content"] == "It is done."
    assert _thinks(engine) == [True, False, True, False, False, False]


async def test_a_model_that_cannot_think_less_is_not_asked_again_and_again(shop: Project) -> None:
    engine, events = await _say(shop, TOO_LONG, TOO_LONG, TOO_LONG)
    assert len(engine.requests) == 2  # each one can cost money, and some minutes on a slow computer
    assert events[-1].data["stopped_by"] == "only_thought"


async def test_the_own_engine_keeps_what_it_has_read(shop: Project) -> None:
    """With some models, "do not think" stands at the very beginning of the prompt. The engine can end a thought itself."""
    await shop.store.update_session_settings(shop.session.id, provider=ProviderType.LLAMA_CPP, reasoning_level="on")
    shop.session = await shop.store.get_session(shop.session.id)
    engine, _ = await _say(shop, TOO_LONG, DONE)
    assert [r.extra_body.get("thinking_budget_tokens") for r in engine.requests] == [None, 64]
    assert engine.requests[1].extra_body["chat_template_kwargs"] == {"enable_thinking": True}


async def test_a_thought_that_goes_round_in_circles_is_kept_short_too(shop: Project) -> None:
    await shop.store.update_session_settings(shop.session.id, reasoning_level="on")
    circle = [ProviderStreamChunk(thinking_delta="Wait, I should check the discount again.\n") for _ in range(400)]
    engine, events = await _say(shop, circle, DONE)
    assert events[-1].data["content"] == "It is done." and _thinks(engine)[1] is False
    assert "check the discount" not in engine.requests[1].messages[-1]["content"]  # that would only start it again


async def test_in_chat_the_user_gets_an_answer(shop: Project) -> None:
    await shop.store.update_session_settings(shop.session.id, chat_only=True, reasoning_level="on")
    shop.session = await shop.store.get_session(shop.session.id)
    engine, events = await _say(shop, TOO_LONG, [ProviderStreamChunk(content_delta="It is 42.")])
    assert events[-1].data["content"] == "It is 42."
    assert engine.requests[1].messages[-1]["content"].endswith("Give the answer now.")


async def test_after_a_question_it_is_not_told_to_write_files(shop: Project) -> None:
    engine, _ = await _say(shop, TOO_LONG, DONE)
    assert engine.requests[1].messages[-1]["content"].endswith("for example the first file. Then the next one.")
    shop.loop.adapter = engine = _Engine(TOO_LONG, DONE)
    [e async for e in shop.loop.run_turn(session=shop.session, user_text="How does this shop count the discount?")]
    assert engine.requests[1].messages[-1]["content"].endswith("Make the next call now, or give the answer.")
    shop.loop.adapter = engine = _Engine(TOO_LONG, DONE)
    [e async for e in shop.loop.run_turn(session=shop.session, user_text="Add invoices", plan_mode=True)]
    assert engine.requests[1].messages[-1]["content"].endswith("Give the answer now.")


async def test_in_a_full_chat_it_does_not_go_on_by_itself(shop: Project) -> None:
    """There is no room to go on. With Continue, the user begins a new message, and older ones are put away first."""
    thought = [ProviderStreamChunk(thinking_delta=PLAN, prompt_tokens=7_500), ProviderStreamChunk(finish_reason="length")]
    shop.loop.adapter = engine = _Engine(thought)
    events = [e async for e in shop.loop.run_turn(session=shop.session, user_text="Add invoices", engine_context_length=8_192)]
    assert len(engine.requests) == 1 and events[-1].data["stopped_by"] == "only_thought"
    # A short thought was no question of room, there it is asked once more as always
    shop.loop.adapter = engine = _Engine([ProviderStreamChunk(thinking_delta="Hm.", prompt_tokens=7_500)], DONE)
    events = [e async for e in shop.loop.run_turn(session=shop.session, user_text="Add invoices", engine_context_length=8_192)]
    assert len(engine.requests) == 2 and events[-1].data["content"] == "It is done."


@pytest.mark.parametrize(("room", "most"), [(3_000, 1_000), (28_000, 9_333), (124_000, 16_000), (None, 6_000)])
def test_the_end_fits_the_model(room: int | None, most: int) -> None:
    lines = [f"Line {i} of a long plan." for i in range(3_000)]
    end = end_of_thought("\n\n".join(lines), ending._letters(room))
    assert most * 0.9 < len(end) <= most
    assert end.startswith("Line ") and end.endswith("Line 2999 of a long plan.")  # whole lines
    assert end_of_thought("Short.", ending._letters(room)) == "Short."


async def test_a_service_gets_no_empty_message() -> None:
    """Claude and some others refuse a message without any text. The model has said nothing in that step."""
    talk = [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": ""}, {"role": "user", "content": "Go on"}]
    request = ProviderRequest(model_id="m", messages=talk)
    assert [m["content"] for m in build_anthropic_payload(request)["messages"]] == ["Hi", "(no answer)", "Go on"]
    stand = StandIn()
    await ask(stand.connect(BY_ID["mistral"]), messages=talk)
    assert [m["content"] for m in stand.bodies[0]["messages"]] == ["Hi", "(no answer)", "Go on"]
