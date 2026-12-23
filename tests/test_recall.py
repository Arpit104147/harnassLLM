"""What the app puts away in a long chat comes back when a message needs it, and only in that chat."""

from collections.abc import AsyncIterator

import pytest

from harnass.engine.archive import ChunkArchiver
from harnass.engine.recall import find_earlier
from harnass.models import ChatMessage, LoadedModelInfo, SessionInfo, ToolCall
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from tests.fakes.project import Project


LONG = " ".join(f"Detail {i} is not needed later on." for i in range(1, 40))
HIDDEN = f"About my holiday. {LONG} My test server listens on port 48151. {LONG}"


async def _put_away(shop: Project, session: SessionInfo, *messages: tuple[str, str]) -> None:
    for number, (question, answer) in enumerate(messages, start=1):
        await shop.store.append_message(session.id, ChatMessage(role="user", content=question), number)
        await shop.store.append_message(session.id, ChatMessage(role="assistant", content=answer), number)
    outcome = await ChunkArchiver(config=shop.cfg, store=shop.store).checkpoint(
        session=session, layout=shop.layout
    )
    assert outcome.triggered


async def _found(shop: Project, message: str) -> str:
    return await find_earlier(shop.store, shop.session.id, message)


class _SaysOk(BaseProviderAdapter):
    def __init__(self) -> None:
        self.requests: list[ProviderRequest] = []

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None) -> AsyncIterator[ProviderStreamChunk]:
        self.requests.append(request)
        yield ProviderStreamChunk(content_delta="OK.")


async def test_a_long_chat_gets_what_was_said_before_with_the_question(shop: Project) -> None:
    model = shop.loop.adapter = _SaysOk()
    shop.cfg.soft_token_cap, shop.cfg.rollover_floor_tokens = 1_500, 600
    chat = await shop.store.update_session_settings(shop.session.id, chat_only=True)
    events = []
    for text in (HIDDEN, f"About tea. {LONG}", f"About roses. {LONG}", "Which port has my server?", "Thank you!"):
        chat = await shop.store.get_session(chat.id) or chat
        events.append([e async for e in shop.loop.run_turn(session=chat, user_text=text)])
        assert events[-1][-1].type == "done"

    asked, thanked = model.requests[-2:]
    assert not any(r.tools for r in model.requests)
    system = asked.messages[0]["content"]
    assert "- About my holiday." in system and "48151" not in system and "path=" not in system
    question = asked.messages[-1]["content"]
    assert question.startswith("[From earlier in this chat") and "port 48151" in question
    assert question.endswith("\n\nWhich port has my server?")
    shown = [e.data for e in events[3] if e.type == "tool_result"]
    assert [(r["tool_name"], r["ok"]) for r in shown] == [("recall", True)] and "port 48151" in shown[0]["output"]

    # What was sent stays as it was, so the engine does not read it again. Thanks need nothing
    assert thanked.messages[: len(asked.messages)] == asked.messages
    assert thanked.messages[-1]["content"] == "Thank you!"


async def test_the_skill_for_looking_things_up_is_only_used_if_the_app_found_nothing(shop: Project) -> None:
    model = shop.loop.adapter = _SaysOk()
    await _put_away(shop, shop.session, (HIDDEN, "Good."))
    skills = []
    for text in ("What did I tell you earlier about the test server?", "What did I tell you earlier about my boat?"):
        session = await shop.store.get_session(shop.session.id)
        events = [e async for e in shop.loop.run_turn(session=session, user_text=text)]
        skills.append([e.data["name"] for e in events if e.type == "skill_routed"])
    assert skills == [[], ["chat-recall"]]
    first, second = (r.messages[-1]["content"] for r in model.requests)
    assert "48151" in first and "48151" not in second


async def test_it_shows_who_said_what_with_the_lines_after_it(shop: Project) -> None:
    await _put_away(
        shop,
        shop.session,
        ("Which tea is best?", "Darjeeling."),
        ("My address is:\nMain Street 5\nSpringfield\n\nAnswer only with OK.", "OK."),
        ("And the address of the shop?", "The shop's address is Park Lane 9."),
    )
    found = await _found(shop, "What was my address again?")
    assert '- The user said: "My address is:\nMain Street 5\nSpringfield"' in found
    assert '- You said: "The shop\'s address is Park Lane 9."' in found
    assert "Darjeeling" not in found and "Answer only" not in found


@pytest.mark.parametrize(
    "message", ["Thanks!", "ok", "Write a poem about the sea.", "What is 17 times 23?", "Can you make it shorter?", LONG]
)
async def test_other_messages_stay_as_they_are(shop: Project, message: str) -> None:
    await _put_away(shop, shop.session, ("Which tea is best?", "Darjeeling."), ("My address is Main Street 5.", "OK."))
    assert await _found(shop, message) == ""


async def test_a_word_that_is_everywhere_is_no_sign(shop: Project) -> None:
    await _put_away(shop, shop.session, *[(f"The garden needs plant {i}.", "Good.") for i in range(9)])
    assert await _found(shop, "How big is the garden?") == ""
    assert "plant 7" in await _found(shop, "Does the garden need 7?")


@pytest.mark.parametrize(
    ("text", "question"),
    [
        ("Die Größe ist 42.", "Welche Größe war es?"),
        ("Zoë moved to Kraków.", "Is Kraków far?"),
        ("Мой город Казань.", "какой город"),
        (HIDDEN, "What was my server's port?"),
    ],
)
async def test_it_knows_words_of_other_languages(shop: Project, text: str, question: str) -> None:
    await _put_away(shop, shop.session, (text, "Good."))
    assert "- The user said:" in await _found(shop, question)


async def test_only_what_was_said_counts_not_files_or_steps(shop: Project) -> None:
    look = ToolCall(id="1", name="read", arguments={"path": "prices.py"})
    for message in (
        ChatMessage(role="user", content="The prices need the tax."),
        ChatMessage(role="assistant", content="Let me look at the prices and the tax.", tool_calls=[look]),
        ChatMessage(role="tool", content="prices = {}  # tax is missing", tool_call_id="1", name="read"),
        ChatMessage(role="assistant", content="The tax is now in the prices, 19 percent."),
    ):
        await shop.store.append_message(shop.session.id, message, 1)
    await ChunkArchiver(config=shop.cfg, store=shop.store).checkpoint(session=shop.session, layout=shop.layout)
    found = await _found(shop, "Which tax is in the prices?")
    assert "need the tax" in found and "19 percent" in found
    assert "Let me look" not in found and "missing" not in found


async def test_another_chat_stays_private(shop: Project) -> None:
    other = await shop.store.create_session(
        workspace_root=shop.root, provider=shop.session.provider, active_model_id="m"
    )
    await _put_away(shop, other, ("My secret plan is a boat.", "Nice."))
    await _put_away(shop, shop.session, ("I like trains.", "Me too."))
    assert await _found(shop, "What was the secret plan?") == ""


async def test_code_mode_finds_text_deep_inside_a_long_message(shop: Project) -> None:
    await _put_away(shop, shop.session, (HIDDEN, "Good."))
    folder = shop.layout.session_paths(shop.session.id).archive_dir
    result = await shop.call("search", pattern="test server port", path=str(folder.relative_to(shop.root)))
    assert "port 48151" in result.output

    # Words that are not there do not hide the line with the others
    result = await shop.call("search", pattern="port number of the server", path=str(folder.relative_to(shop.root)))
    assert "The closest ones:" in result.output and "port 48151" in result.output
    result = await shop.call("search", pattern="volcano", path=str(folder.relative_to(shop.root)))
    assert "no matches" in result.output
