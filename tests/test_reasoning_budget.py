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
from harnass.models import LoadedModelInfo
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.providers.openai_compat import OpenAICompatAdapter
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
    ],
)
def test_the_size_of_a_request_comes_from_its_words(task: str, size: Size) -> None:
    assert size_of(task)[0] == size


def test_a_simple_ask_stays_low() -> None:
    advice = advise(Facts(task="What does this function do?", levels=_SLIDER))
    assert (advice.wanted, advice.effort, advice.suggested) == ("low", "low", "")
    assert advice.max_tokens == 3_072  # never more room than usual for a question


def test_a_big_job_gets_more() -> None:
    advice = advise(Facts(task=_BIG_JOB, levels=_SLIDER))
    assert advice.effort == "high"
    assert advice.max_tokens > 3_072
    assert advise(Facts(task="Add a --verbose flag to the command line tool", levels=_SLIDER)).effort == "medium"


def test_earlier_failures_and_deep_checks_raise_the_effort_but_never_for_a_question() -> None:
    normal = "Add a --verbose flag to the command line tool"
    assert advise(Facts(task=normal, levels=_SLIDER, errors=2)).effort == "high"
    assert advise(Facts(task="What is this?", levels=_SLIDER, errors=5, checks="extreme")).effort == "low"


def test_a_slow_computer_or_a_small_context_keeps_it_lower() -> None:
    assert advise(Facts(task=_BIG_JOB, levels=_SLIDER, write_speed=3.0)).effort == "low"
    assert advise(Facts(task=_BIG_JOB, levels=_SLIDER, write_speed=7.0)).effort == "medium"
    assert advise(Facts(task=_BIG_JOB, levels=_SLIDER, context_length=8_192)).effort == "medium"


def test_an_online_model_is_never_raised_to_more_cost_by_itself() -> None:
    advice = advise(Facts(task=_BIG_JOB, levels=_SLIDER, online=True))
    assert (advice.effort, advice.suggested) == ("medium", "high")
    assert "Pick High under Effort" in advice.note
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


def test_auto_is_kept_and_never_sent_as_a_level() -> None:
    model = "inkling-2-mini"
    assert ModelDialectRegistry.resolve_reasoning_level(model, ReasoningMode.FAST, "auto") == "auto"
    assert ModelDialectRegistry.mode_from_level("auto") == ReasoningMode.FAST
    body = ModelDialectRegistry.build_reasoning_extra_body(model, ReasoningMode.FAST, reasoning_level="auto")
    assert "auto" not in json.dumps(body)


# ------------------------------------------------------------------ in a message


class _Adapter(BaseProviderAdapter):
    def __init__(self, away: bool = False) -> None:
        self.requests: list[ProviderRequest] = []
        self.away = away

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
