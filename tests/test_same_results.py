"""A long result that is exactly an earlier one is not sent to the model a second time."""

from pathlib import Path

from harnass.engine.archive import apply_pruned_tool_stubs
from harnass.engine.prompt import PromptAssembler, estimate_tokens
from harnass.engine.repeats import same_results
from harnass.models import ChatMessage, ToolCall

FILE = "\n".join(f"{n}:ab| line number {n} of the file, with some code in it" for n in range(1, 41))


def _chat(*results: tuple[str, str]) -> list[ChatMessage]:
    messages = [ChatMessage(role="user", content="fix it")]
    for n, (name, text) in enumerate(results):
        call = ToolCall(id=f"c{n}", name=name, arguments={"path": "a.py"})
        messages += [
            ChatMessage(role="assistant", tool_calls=[call]),
            ChatMessage(role="tool", name=name, tool_call_id=call.id, content=text),
        ]
    return messages


def _tool_texts(messages: list[dict]) -> list[str]:
    return [m["content"] for m in messages if m["role"] == "tool"]


def test_a_file_read_twice_is_sent_once(tmp_path: Path) -> None:
    chat = _chat(("read", FILE), ("run", "ok\n" * 300), ("read", FILE))
    once = PromptAssembler.assemble(workspace_root=tmp_path, active_messages=chat[:5])
    twice = PromptAssembler.assemble(workspace_root=tmp_path, active_messages=chat)

    first, ran, again = _tool_texts(twice.messages)
    assert first == FILE and ran == "ok\n" * 300  # nothing is lost: the whole text is still there, once
    assert again == "[Exactly the same text as the `read` result 2 results up. Nothing in it changed.]"
    # The second read with its call costs less than a quarter of the file
    assert twice.estimated_tokens - once.estimated_tokens < estimate_tokens(FILE) // 4
    # The earlier messages stay byte for byte the same, so an engine can reuse its cache
    assert twice.messages[: len(once.messages)] == once.messages


def test_only_long_equal_results_of_the_same_tool_are_shortened() -> None:
    chat = _chat(
        ("read", FILE),
        ("read", FILE + "\n41:cd| a new line"),  # the file changed
        ("search", FILE),  # another tool
        ("read", "short"),
        ("read", "short"),
        ("run", "ERROR: failed\n" + FILE),
        ("run", "ERROR: failed\n" + FILE),  # what the app says about a mistake stays whole
        ("read", FILE),
    )
    texts = [m.content for m in same_results(chat) if m.role == "tool"]
    assert texts[:7] == [m.content for m in chat if m.role == "tool"][:7]
    assert texts[7] == "[Exactly the same text as the `read` result 7 results up. Nothing in it changed.]"
    assert same_results(chat[:3]) == chat[:3]


def test_putting_the_first_away_does_not_bring_the_text_back_in_the_second() -> None:
    chat = _chat(("read", FILE), ("read", FILE))
    texts = [m.content for m in apply_pruned_tool_stubs(chat, {"c0": "[Pruned read -> cache lines 1-40]"}) if m.role == "tool"]
    assert texts == [
        "[Pruned read -> cache lines 1-40]",
        "[Exactly the same text as the `read` result just before. Nothing in it changed.]",
    ]
