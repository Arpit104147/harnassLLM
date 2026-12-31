"""Adaptive reasoning budgets: a suggestion of how much the model thinks, used only where the app may choose."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType, ReasoningMode
from harnass.engine import reasoning_budget
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.loop import AgentLoop
from harnass.engine.reasoning_budget import Facts, advise, is_auto, on_scale
from harnass.engine.verification import Size, size_of
from harnass.models import JOB_CHECK, ChatMessage, CloudUse, LoadedModelInfo
from harnass.providers.base import BaseProviderAdapter, EngineTiming, ProviderRequest, ProviderStreamChunk
from harnass.providers.openai_compat import OpenAICompatAdapter
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout

_SLIDER = ("off", "low", "medium", "high", "xhigh", "max")
_BIG_JOB = (
    "Refactor the whole project: move the parser from src/parse.py into src/reader.py, update src/cli.py and "
    "tests/test_cli.py, and keep every command working."
)


# ------------------------------------------------------------------ the suggestion itself


@pytest.mark.parametrize(
    ("task", "size"),
    [
        ("What does this function do?", Size.QUESTION),
        ("hi", Size.QUESTION),
        ("Fix the typo in the README", Size.SMALL),
        ("Add a --verbose flag to the command line tool", Size.NORMAL),
        (_BIG_JOB, Size.BIG),
        ("Build it:\n- a\n- b\n- c\n- d\n- e", Size.BIG),
        # Short, and not small at all
        ("Rewrite the whole project in Rust", Size.BIG),
        ("Migrate the whole codebase to TypeScript", Size.BIG),
        ("Can you rewrite the whole project in Rust?", Size.BIG),
        ("Rename every file and change the whole build system to CMake", Size.BIG),
        ("Debug the race condition in scheduler.py", Size.NORMAL),
        ("Could you update the parser?", Size.NORMAL),
        ("Baue das ganze Projekt neu in Rust", Size.NORMAL),
        ("Change the comment system to support threads and moderation", Size.NORMAL),
        ("Add a comment to the parser", Size.SMALL),
        ("Rename the button", Size.SMALL),
        ("Rewrite this sentence", Size.SMALL),
        # A question stays one, whatever it is about
        ("What does the update function do?", Size.QUESTION),
        ("Explain the architecture of this app", Size.QUESTION),
        ("thanks!", Size.QUESTION),
    ],
)
def test_the_size_of_a_request_comes_from_its_words(task: str, size: Size) -> None:
    assert size_of(task)[0] == size


@pytest.mark.parametrize(
    "question",
    [
        "How do I exit vim?",
        "What is the capital of France?",
        "Where is the config file?",
        "Who won the race yesterday?",
        "Is Python slower than C?",
        "What is a proof of concept?",
        "Do I need proof of purchase to return it?",
        "How do I list files in a folder?",
        "Which port does the server use?",
        "Why is breakfast important?",
        "Why do leaves turn red in autumn?",
        "What is the security deposit for?",
        "When was Rust first released?",
        "Can I use tabs instead of spaces?",
        "What does HTTP 404 mean?",
        "Explain what a variable is",
        "Is there a dark mode?",
        "How do I break a long line in YAML?",
        "How do I approve a pull request?",
        "Which failures did the tests report?",
        "Tell me a joke",
    ],
)
def test_an_ordinary_short_question_stays_small(question: str) -> None:
    assert size_of(question)[0] == Size.QUESTION


@pytest.mark.parametrize(
    "question",
    [
        "Why does this test fail only on CI?",
        "Why does the app crash when I close the window?",
        "Why is my worker stuck after a few minutes?",
        "Why doesn't the cache work?",
        "Why did the migration break?",
        "The page hangs at 90%, why?",
        "How come the request times out behind the proxy?",
        "What causes the crash in line 40?",
        "Is there a race condition in this code?",
        "How can this deadlock happen?",
        "Explain how two threads can deadlock here",
        "Is this queue thread-safe?",
        "Where is the memory leak in this loop?",
        "Can you prove that the square root of 2 is irrational?",
        "Is there a proof that this loop ends?",
        "What is the time complexity of quicksort in the worst case?",
        "What is the big O of this lookup?",
        "Is graph coloring NP-hard?",
        "What about the security of this endpoint?",
        "Is this login form secure?",
        "Is this query open to SQL injection?",
        "Are there vulnerabilities in this function?",
    ],
)
def test_a_short_question_that_is_hard_gets_at_least_a_normal_effort(question: str) -> None:
    assert size_of(question) == (Size.NORMAL, "it is a hard question")
    assert advise(Facts(task=question, levels=_SLIDER)).effort == "medium"


def test_a_simple_ask_stays_low() -> None:
    advice = advise(Facts(task="What does this function do?", levels=_SLIDER))
    assert (advice.wanted, advice.effort, advice.suggested) == ("low", "low", "")
    assert advice.max_tokens == 3_072  # never more room than usual for a question


def test_a_big_job_gets_more() -> None:
    advice = advise(Facts(task=_BIG_JOB, levels=_SLIDER))
    assert advice.effort == "high"
    assert advice.max_tokens > 3_072
    assert advise(Facts(task="Add a --verbose flag to the command line tool", levels=_SLIDER)).effort == "medium"


def test_earlier_failures_raise_the_effort_and_deep_checks_not_for_a_question() -> None:
    normal = "Add a --verbose flag to the command line tool"
    assert advise(Facts(task=normal, levels=_SLIDER, errors=2)).effort == "high"
    assert advise(Facts(task="What is this?", levels=_SLIDER, errors=1, checks="extreme")).effort == "low"
    raised = advise(Facts(task="What is this?", levels=_SLIDER, errors=2))
    assert raised.effort == "medium" and "earlier tries failed" in raised.why


@pytest.mark.parametrize("message", ["continue", "yes", "yes, do it", "go on with the next phase", "ok, go ahead please", "Next step"])
def test_a_message_that_only_goes_on_is_as_big_as_the_work_before(message: str) -> None:
    assert advise(Facts(task=message, before=_BIG_JOB, levels=_SLIDER)).effort == "high"
    assert advise(Facts(task=message, before="Add a --verbose flag to the command line tool", levels=_SLIDER)).effort == "medium"
    assert advise(Facts(task=message, levels=_SLIDER)).size == "normal"  # it is not known, and never a small question


@pytest.mark.parametrize("message", ["thanks", "Next, add a button to the page", "What is next?", "Yesterday it worked"])
def test_other_messages_do_not_only_go_on(message: str) -> None:
    assert not reasoning_budget.goes_on(message)


def test_a_slow_computer_turns_thinking_off_where_it_is_only_on_or_off() -> None:
    for speed, effort in ((3.0, "off"), (7.0, "off"), (12.0, "on"), (None, "on")):
        assert advise(Facts(task=_BIG_JOB, levels=("off", "on"), write_speed=speed)).effort == effort


def test_a_slow_computer_or_a_small_context_keeps_it_lower() -> None:
    assert advise(Facts(task=_BIG_JOB, levels=_SLIDER, write_speed=3.0)).effort == "low"
    assert advise(Facts(task=_BIG_JOB, levels=_SLIDER, write_speed=7.0)).effort == "medium"
    assert advise(Facts(task=_BIG_JOB, levels=_SLIDER, context_length=8_192)).effort == "medium"


def test_an_online_model_is_never_raised_to_more_cost_by_itself() -> None:
    advice = advise(Facts(task=_BIG_JOB, levels=_SLIDER, online=True))
    assert (advice.effort, advice.suggested) == ("medium", "high")
    assert "Pick High under Effort" in advice.note
    assert advise(Facts(task=_BIG_JOB, levels=_SLIDER)).note == "Suggested, because it names 4 files."
    poor = advise(Facts(task=_BIG_JOB, levels=_SLIDER, online=True, budget_left=0.1))
    assert (poor.effort, poor.max_tokens, poor.suggested) == ("low", 3_072, "")


def test_the_effort_is_said_in_the_models_own_words() -> None:
    assert on_scale("medium", ("off", "low", "high", "xhigh")) == "low"  # never more than wanted
    assert on_scale("low", ("medium", "high")) == "medium"  # its least
    assert on_scale("high", ("off", "on")) == "on"
    assert on_scale("low", ("off", "on")) == "off"
    assert on_scale("high", ()) == ""
    assert on_scale("high", ("on",)) == ""


def test_a_provider_without_effort_control_only_gets_a_longer_answer() -> None:
    advice = advise(Facts(task=_BIG_JOB, levels=()))
    assert advice.effort == "" and advice.max_tokens > 3_072


def test_a_plain_server_gets_no_effort() -> None:
    advice = advise(Facts(task=_BIG_JOB, levels=_SLIDER, plain_server=True))
    assert (advice.effort, advice.suggested) == ("", "")


def test_only_auto_or_an_allowed_unset_effort_lets_the_app_choose() -> None:
    assert is_auto("auto") and is_auto("AUTO")
    assert not is_auto("")  # unset, as before, unless the user allowed it
    assert is_auto("", adaptive_unset=True)
    assert not is_auto("", thinking_mode=True, adaptive_unset=True)  # Think was picked
    for picked in ("off", "low", "high", "on", "max"):
        assert not is_auto(picked, adaptive_unset=True)


def test_auto_changes_between_messages_only_with_the_size_of_the_work() -> None:
    def pick(task: str, **facts: Any) -> str:
        return reasoning_budget.stay_with("chat-stays", "m", advise(Facts(task=task, levels=_SLIDER, **facts))).effort

    # Around 10 tokens in a second, where the suggestion alone would jump back and forth
    assert [pick(_BIG_JOB, write_speed=speed) for speed in (10.4, 9.6, 10.2, 3.0)] == ["high"] * 4
    assert pick("What is this?", write_speed=9.6) == "low"
    assert pick(_BIG_JOB, write_speed=9.6) == "medium"
    assert reasoning_budget.stay_with("chat-stays", "other", advise(Facts(task=_BIG_JOB, levels=_SLIDER))).effort == "high"  # another model


def test_auto_is_kept_and_never_sent_as_a_level() -> None:
    model = "inkling-2-mini"
    assert ModelDialectRegistry.resolve_reasoning_level(model, ReasoningMode.FAST, "auto") == "auto"
    assert ModelDialectRegistry.mode_from_level("auto") == ReasoningMode.FAST
    body = ModelDialectRegistry.build_reasoning_extra_body(model, ReasoningMode.FAST, reasoning_level="auto")
    assert "auto" not in json.dumps(body)


# ------------------------------------------------------------------ in a message


class _Adapter(BaseProviderAdapter):
    def __init__(self, away: bool = False, script: list[str] | None = None, cost: float = 0.0) -> None:
        self.requests: list[ProviderRequest] = []
        self.away = away
        self.script = script or []  # files that are read one after the other before the answer
        self.cost = cost

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    def is_away(self, model_id: str) -> bool:
        return self.away

    async def stream_chat(
        self, request: ProviderRequest, cancel_event: asyncio.Event | None = None
    ) -> AsyncIterator[ProviderStreamChunk]:
        self.requests.append(request)
        if self.cost and self.on_use:
            await self.on_use(CloudUse(session_id=request.chat_id, model_id=request.model_id, currency="USD", cost=self.cost))
        if self.script and (name := self.script.pop(0)):
            called = json.dumps({"name": "read", "arguments": {"path": name}})
            yield ProviderStreamChunk(content_delta=f"<tool_call>{called}</tool_call>", prompt_tokens=50, completion_tokens=5)
        else:
            yield ProviderStreamChunk(content_delta="Done.", prompt_tokens=50, completion_tokens=5)


async def _ask(tmp_path: Path, text: str, level: str, *, away: bool = False, **settings: Any) -> tuple[ProviderRequest, dict]:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global", **settings)
    layout = WorkspaceLayout(tmp_path, config.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    adapter = _Adapter(away)
    try:
        session = await store.create_session(
            workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="inkling-2-mini"
        )
        session = await store.update_session_settings(session.id, reasoning_level=level)
        loop = AgentLoop(config=config, layout=layout, store=store, adapter=adapter)
        events = [event async for event in loop.run_turn(session=session, user_text=text)]
        telemetry = [e for e in events if e.type == "telemetry"][-1].data
        return adapter.requests[0], telemetry
    finally:
        await store.close()


async def test_an_explicit_effort_is_never_overridden(tmp_path: Path) -> None:
    request, telemetry = await _ask(tmp_path, "What is 2 + 2?", "max", adaptive_reasoning=True)
    assert request.extra_body["reasoning_effort"] == "max"
    assert request.max_tokens <= 3_072
    assert telemetry["reasoning_auto"] is False
    assert telemetry["reasoning_suggested"] == "low"  # shown, not used


async def test_auto_uses_the_suggestion(tmp_path: Path) -> None:
    request, telemetry = await _ask(tmp_path / "a", "What is 2 + 2?", "auto")
    assert request.extra_body.get("reasoning_effort") == "low"
    assert telemetry["reasoning_auto"] is True and telemetry["reasoning_level"] == "low"
    request, _ = await _ask(tmp_path / "b", _BIG_JOB, "auto")
    assert request.extra_body.get("reasoning_effort") == "high"


async def test_an_unset_effort_stays_as_before_unless_allowed(tmp_path: Path) -> None:
    before, telemetry = await _ask(tmp_path / "a", _BIG_JOB, "")
    assert before.extra_body.get("reasoning_effort") == "low"  # the model's usual one
    assert telemetry["reasoning_auto"] is False and telemetry["reasoning_suggested"] == "high"
    allowed, _ = await _ask(tmp_path / "b", _BIG_JOB, "", adaptive_reasoning=True)
    assert allowed.extra_body.get("reasoning_effort") == "high"


async def test_auto_online_stays_within_the_spending_limit(tmp_path: Path) -> None:
    request, telemetry = await _ask(tmp_path / "a", _BIG_JOB, "auto", away=True)
    assert request.extra_body.get("reasoning_effort") == "medium"
    assert telemetry["reasoning_suggested"] == "high"


async def test_a_plain_server_never_gets_auto_as_an_effort() -> None:
    seen: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        done = 'data: {"choices": [{"index": 0, "delta": {"content": "Hi"}, "finish_reason": "stop"}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, text=done)

    config = HarnessConfig(custom_url="http://server/v1", custom_api_key="k", plain_server=True, reasoning_effort="auto")
    adapter = OpenAICompatAdapter(config, httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    request = ProviderRequest(model_id="m", messages=[{"role": "user", "content": "hi"}], max_tokens=4_608)
    assert "".join([c.content_delta async for c in adapter.stream_chat(request)]) == "Hi"
    assert "reasoning_effort" not in seen[0] and "chat_template_kwargs" not in seen[0]
    assert seen[0]["max_tokens"] == 4_608  # only the room for the answer adapts


def test_speeds_are_kept_per_model() -> None:
    reasoning_budget.note_speed("m-speed", 6.5)
    reasoning_budget.note_speed("m-speed", 0)
    assert reasoning_budget.speed_of("m-speed") == 6.5


async def _talk(tmp_path: Path, adapter: _Adapter, *texts: str | dict[str, Any], level: str = "auto", **settings: Any) -> list[dict]:
    """Send several messages of one chat, and return the last telemetry of each."""
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global", **settings)
    layout = WorkspaceLayout(tmp_path, config.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path)
    await store.initialize()
    adapter.on_use = store.add_cloud_use
    try:
        session = await store.create_session(workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="inkling-2-mini")
        session = await store.update_session_settings(session.id, reasoning_level=level)
        loop = AgentLoop(config=config, layout=layout, store=store, adapter=adapter)
        said = []
        for text in texts:
            more = {"user_text": text} if isinstance(text, str) else text
            events = [event async for event in loop.run_turn(session=session, **more)]
            said.append([e.data for e in events if e.type == "telemetry"][-1])
            session = await store.get_session(session.id) or session
        return said
    finally:
        await store.close()


def _efforts(adapter: _Adapter) -> list[str | None]:
    return [request.extra_body.get("reasoning_effort") for request in adapter.requests]


async def test_a_message_keeps_one_effort_and_what_failed_counts_when_the_work_goes_on(tmp_path: Path) -> None:
    adapter = _Adapter(script=["no1.py", "no2.py", "no3.py", "", ""])
    said = await _talk(tmp_path, adapter, "Add a --verbose flag to the command line tool", "continue")
    # Three calls failed in the first message. Only the next one, which goes on with it, thinks more
    assert _efforts(adapter) == ["medium"] * 4 + ["high"]
    assert "earlier tries failed" in said[1]["reasoning_why"] and "goes on" in said[1]["reasoning_why"]


async def test_continue_is_as_big_as_the_work_it_goes_on_with(tmp_path: Path) -> None:
    adapter = _Adapter()
    said = await _talk(tmp_path, adapter, "Rewrite the whole project in Rust", "yes, do it", "What is Cargo?", "continue")
    assert _efforts(adapter) == ["high", "high", "low", "high"]
    assert said[1]["reasoning_why"] == "it goes on with work, and it is a large change"


async def test_what_failed_before_does_not_count_for_other_work(tmp_path: Path) -> None:
    adapter = _Adapter(script=["no1.py", "no2.py", "", ""])
    await _talk(tmp_path, adapter, "Add a --verbose flag to the command line tool", "Add a flag for the output file")
    assert _efforts(adapter) == ["medium"] * 4


async def test_a_picked_effort_stays_while_the_suggestion_follows_the_failures(tmp_path: Path) -> None:
    adapter = _Adapter(script=["no1.py", "no2.py", "no3.py", ""])
    said = await _talk(tmp_path, adapter, "Add a --verbose flag to the command line tool", level="low")
    assert _efforts(adapter) == ["low"] * 4 and said[0]["reasoning_suggested"] == "high"


async def test_the_measured_speed_reaches_the_suggestion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    speeds: dict[str, float] = {}
    monkeypatch.setattr(reasoning_budget, "_speeds", speeds)

    class Slow(_Adapter):
        async def stream_chat(self, request: ProviderRequest, cancel_event: asyncio.Event | None = None) -> AsyncIterator[ProviderStreamChunk]:
            self.requests.append(request)
            timing = EngineTiming(read_tokens=50, read_ms=10, written_tokens=60, write_ms=20_000)  # 3 tokens in a second
            yield ProviderStreamChunk(content_delta="Done.", prompt_tokens=50, completion_tokens=60, timing=timing)

    adapter = Slow()
    await _talk(tmp_path, adapter, "What is this?", _BIG_JOB)
    assert speeds["inkling-2-mini"] == pytest.approx(3.0, rel=0.1)
    assert _efforts(adapter) == ["low", "low"]


async def test_auto_gives_a_big_job_more_room_and_works_from_the_command_line(tmp_path: Path) -> None:
    adapter = _Adapter()
    await _talk(tmp_path, adapter, _BIG_JOB, level="", reasoning_effort="auto")
    assert _efforts(adapter) == ["high"] and adapter.requests[0].max_tokens == 4_608


async def test_the_limit_for_repairs_counts_only_repairs(tmp_path: Path) -> None:
    """A message is no repair, however much the chat has cost. And a repair counts from where it began."""
    adapter = _Adapter(away=True, cost=0.8)
    normal = "Implement a B-tree with concurrent deletes in src/btree.py"
    repair = {"user_text": "The tests fail.", "name": JOB_CHECK, "about": normal}
    said = await _talk(tmp_path, adapter, normal, normal, normal, repair, repair, repair, repair_max_cost=2.0)
    assert _efforts(adapter) == ["medium", "medium", "medium", "medium", "medium", "low"]
    assert "little is left" in said[-1]["reasoning_why"] and "little is left" not in said[-2]["reasoning_why"]


# ------------------------------------------------------------------ while a message is being written


async def test_the_suggestion_is_about_the_text_in_the_message_box(tmp_path: Path) -> None:
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global", auto_index_graph=False)
    here, away = _Adapter(), _Adapter(away=True)
    app = create_app(config, adapter_overrides={ProviderType.LM_STUDIO: here, ProviderType.OPENAI_COMPAT: away}, auth_token="t")
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"Authorization": "Bearer t"})
    async with app.router.lifespan_context(app), http:
        store: SessionStore = app.state.store
        chat = await store.create_session(workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="inkling-2-mini")

        async def suggest(text: str, **more: object) -> dict[str, str]:
            body = {"text": text, "provider": "lmstudio", "model_id": "inkling-2-mini", **more}
            answer = await http.post("/effort/suggest", json=body)
            assert answer.status_code == 200, answer.text
            return answer.json()

        nothing = {"level": "", "note": ""}
        assert [await suggest(text) for text in ("", "  \n", "/plan", "/plan ")] == [nothing] * 4
        assert await suggest("What does this function do?") == {"level": "low", "note": "Suggested, because it is a question."}
        assert (await suggest("How can this deadlock happen?"))["level"] == "medium"
        assert (await suggest(f"/plan {_BIG_JOB}"))["level"] == "high"
        assert (await suggest(_BIG_JOB, context_length=8_192))["level"] == "medium"
        online = await suggest(_BIG_JOB, provider="openai_compat")
        assert online["level"] == "high" and "costs more with an online model" in online["note"]
        # "continue" is as big as the work before it, in this chat
        assert (await suggest("continue"))["level"] == "medium"
        await store.append_message(chat.id, ChatMessage(role="user", content=_BIG_JOB), 1)
        assert (await suggest("continue", session_id=chat.id))["level"] == "high"
        # No model was asked, and the chat has no more messages than before
        assert not here.requests and not away.requests
        assert len(await store.get_all_messages(chat.id)) == 1 and (await store.get_session(chat.id)).reasoning_level == ""
        reasoning_budget.note_speed("inkling-2-mini", 3.0)
        try:
            assert (await suggest(_BIG_JOB))["level"] == "low"  # as slow as this computer has shown itself
        finally:
            reasoning_budget._speeds.pop("inkling-2-mini")
