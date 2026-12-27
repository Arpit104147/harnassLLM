"""Some models write their next step into the thinking. It is carried out, and an empty answer is not the end."""

import json

import pytest

from harnass.engine.parser import parse_model_output
from harnass.models import ACT_NOW
from harnass.providers.base import ProviderError, ProviderStreamChunk
from tests.fakes.project import Project
from test_stopping_turns import _Engine, _tool_call

GLM = "<tool_call>run\n<arg_key>command</arg_key>\n<arg_value>cat > a.js << 'EOF'\nconst a = {\"b\": 1};\nEOF</arg_value>\n<arg_key>timeout</arg_key><arg_value>30</arg_value>\n</tool_call>"
WANTED = {"command": "cat > a.js << 'EOF'\nconst a = {\"b\": 1};\nEOF", "timeout": 30}


def test_the_way_glm_models_write_a_call() -> None:
    found = parse_model_output(f"I write the file now.\n{GLM}")
    assert [(c.name, c.arguments) for c in found.tool_calls] == [("run", WANTED)]
    assert found.content == "I write the file now."
    alone = parse_model_output("<tool_call>server_logs</tool_call>")
    assert [(c.name, c.arguments) for c in alone.tool_calls] == [("server_logs", {})]


@pytest.mark.parametrize(
    "call",
    [
        GLM,
        f"<tool_call>{json.dumps({'name': 'run', 'arguments': WANTED})}</tool_call>",
        "<|tool_call>call:run" + json.dumps(WANTED) + "<tool_call|>",
    ],
)
def test_a_call_at_the_end_of_the_thinking_counts(call: str) -> None:
    found = parse_model_output("", api_thinking=f"The file is broken, so I write it again.\n{call}\n")
    assert [(c.name, c.arguments) for c in found.tool_calls] == [("run", WANTED)]
    assert found.thinking == "The file is broken, so I write it again."


def test_two_calls_at_the_end_both_count() -> None:
    found = parse_model_output("", api_thinking=f"First this.\n{GLM}\n{GLM}")
    assert len(found.tool_calls) == 2 and found.thinking == "First this."


def test_a_call_the_model_only_thinks_about_does_not_count() -> None:
    assert not parse_model_output("", api_thinking=f"I could do this:\n{GLM}\nBut better not.").tool_calls
    assert not parse_model_output("The answer is 4.", api_thinking=f"Hm.\n{GLM}").tool_calls
    assert not parse_model_output("", api_thinking=GLM.removesuffix("</tool_call>")).tool_calls  # cut off


async def _say(shop: Project, *steps: list) -> tuple[_Engine, list]:
    engine = _Engine(*steps)
    shop.loop.adapter = engine
    return engine, [e async for e in shop.loop.run_turn(session=shop.session, user_text="Build it")]


async def test_the_step_is_carried_out(shop: Project) -> None:
    write = "<tool_call>edit<arg_key>path</arg_key><arg_value>a.txt</arg_value><arg_key>new</arg_key><arg_value>hello\n</arg_value></tool_call>"
    _, events = await _say(shop, [ProviderStreamChunk(thinking_delta=f"I write it.\n{write}")])
    assert (shop.root / "a.txt").read_text() == "hello\n"
    assert events[-1].data["content"] == "ok"


async def test_a_model_that_only_thought_is_asked_once_more(shop: Project) -> None:
    thought = [ProviderStreamChunk(thinking_delta="Hm, what now?")]
    engine, events = await _say(shop, thought, [ProviderStreamChunk(content_delta="Here is the answer.")])
    assert events[-1].data["content"] == "Here is the answer."
    asked = engine.requests[1].messages[-1]
    assert asked["role"] == "user" and "You only thought" in asked["content"]
    saved = await shop.store.get_active_messages(shop.session.id)
    assert [m.name for m in saved if m.role == "user"] == [None, ACT_NOW]


async def test_after_the_second_time_the_user_is_told(shop: Project) -> None:
    thought = [ProviderStreamChunk(thinking_delta="Hm, what now?")]
    _, events = await _say(shop, thought, thought)
    assert events[-1].data["stopped_by"] == "only_thought"
    assert events[-1].data["message"] == "Stopped, because the model only thought and gave no answer."


async def test_work_that_is_done_needs_no_last_word(shop: Project) -> None:
    thought = [ProviderStreamChunk(thinking_delta="All done.")]
    _, events = await _say(shop, [_tool_call("edit", "c1", path="a.txt", new="x\n")], thought, thought)
    assert events[-1].type == "done" and "stopped_by" not in events[-1].data


class _Cloud(_Engine):
    def is_away(self, model_id: str) -> bool:
        return True


async def test_an_answer_that_broke_off_is_asked_for_again(shop: Project) -> None:
    class Shaky(_Cloud):
        async def stream_chat(self, request, cancel_event=None):
            async for chunk in super().stream_chat(request, cancel_event):
                yield chunk
            if len(self.requests) < 3:
                raise ProviderError("The connection to Sarvam broke off (ReadError).", passing=True)

    engine = Shaky([ProviderStreamChunk(content_delta="Half an ans")], [_tool_call("edit", "c1", path="a.txt", new="half")], [ProviderStreamChunk(content_delta="A whole answer.")])
    shop.loop.adapter = engine
    events = [e async for e in shop.loop.run_turn(session=shop.session, user_text="Tell me")]
    assert events[-1].data["content"] == "A whole answer." and len(engine.requests) == 3
    assert [e.data["text"] for e in events if e.type == "content_recalled"] == ["Half an ans"]
    waits = [e.data["label"] for e in events if e.type == "status" and e.data["stage"] == "waiting"]
    assert waits == ["The connection broke off in the middle of the answer. Asking again"] * 2
    assert not (shop.root / "a.txt").exists()  # nothing of half an answer is carried out
    assert [m.role for m in await shop.store.get_active_messages(shop.session.id)] == ["user", "assistant"]


async def test_a_line_that_stays_broken_is_told_to_the_user(shop: Project) -> None:
    class Dead(_Cloud):
        async def stream_chat(self, request, cancel_event=None):
            self.requests.append(request)
            yield ProviderStreamChunk(waiting="No connection to Sarvam. Asking again in 2 s")
            raise ProviderError("The connection to Sarvam broke off (ConnectError).", passing=True)

    shop.loop.adapter = engine = Dead()
    events = [e async for e in shop.loop.run_turn(session=shop.session, user_text="Tell me")]
    assert events[-1].type == "error" and "The connection to Sarvam broke off" in events[-1].data["message"]
    assert len(engine.requests) == 6
