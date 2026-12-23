"""What the app puts away in a long chat can be found again, by the model of that chat only."""

from collections.abc import AsyncIterator

import pytest

from harnass.engine.archive import ChunkArchiver
from harnass.models import ChatMessage, LoadedModelInfo, SessionInfo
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


async def _recall(shop: Project, query: str) -> str:
    result = await shop.call("recall", query=query)
    assert result.ok
    return result.output


class _LooksItUp(BaseProviderAdapter):
    """Says OK to everything. Once it has `recall`, it uses that for the question about the port."""

    def __init__(self) -> None:
        self.requests: list[ProviderRequest] = []

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None) -> AsyncIterator[ProviderStreamChunk]:
        self.requests.append(request)
        last = request.messages[-1]
        if request.tools and last["role"] == "user" and "Which port" in last["content"]:
            call = '<tool_call>{"name":"recall","arguments":{"query":"test server port"}}</tool_call>'
            yield ProviderStreamChunk(content_delta=call)
        else:
            yield ProviderStreamChunk(content_delta="OK.")


async def test_a_long_chat_can_look_up_its_earlier_messages(shop: Project) -> None:
    model = shop.loop.adapter = _LooksItUp()
    shop.cfg.soft_token_cap, shop.cfg.rollover_floor_tokens = 1_500, 600
    chat = await shop.store.update_session_settings(shop.session.id, chat_only=True)
    for text in (HIDDEN, f"About tea. {LONG}", f"About roses. {LONG}", f"About chess. {LONG}", "Which port was it?"):
        chat = await shop.store.get_session(chat.id) or chat
        events = [e async for e in shop.loop.run_turn(session=chat, user_text=text)]
        assert events[-1].type == "done"

    assert model.requests[0].tools == []  # a short chat stays as light as it was
    asked, answered = model.requests[-2:]
    assert [t["function"]["name"] for t in asked.tools] == ["recall"]
    system = asked.messages[0]["content"]
    assert "- About my holiday." in system and "48151" not in system and "path=" not in system
    assert "port 48151" in answered.messages[-1]["content"]


async def test_recall_shows_who_said_what_with_the_lines_after_it(shop: Project) -> None:
    await _put_away(
        shop,
        shop.session,
        ("Which tea is best?", "Darjeeling."),
        ("My address is:\nMain Street 5\nSpringfield", "Noted."),
        ("And the address of the shop?", "The shop's address is Park Lane 9."),
    )
    found = await _recall(shop, "address")
    assert found.startswith("[The user, message 2] My address is:\nMain Street 5\nSpringfield")
    assert "[You, message 3] The shop's address is Park Lane 9." in found
    assert "Darjeeling" not in found
    assert "Nothing found" in await _recall(shop, "volcano")


@pytest.mark.parametrize(
    ("text", "query"),
    [("Die Größe ist 42.", "Größe"), ("Zoë moved to Kraków.", "Kraków"), ("Мой город Казань.", "город"), (HIDDEN, "server's port?")],
)
async def test_recall_knows_words_of_other_languages(shop: Project, text: str, query: str) -> None:
    await _put_away(shop, shop.session, (text, "Good."))
    assert "[The user, message 1]" in await _recall(shop, query)


async def test_recall_never_shows_another_chat(shop: Project) -> None:
    other = await shop.store.create_session(
        workspace_root=shop.root, provider=shop.session.provider, active_model_id="m"
    )
    await _put_away(shop, other, ("My secret plan is a boat.", "Nice."))
    await _put_away(shop, shop.session, ("I like trains.", "Me too."))
    assert "Nothing found" in await _recall(shop, "secret plan")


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
