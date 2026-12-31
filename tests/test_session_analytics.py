"""What a chat used and cost: every number with its source, as JSON and CSV, and two chats side by side."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import sqlite3
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI

from harnass import cli
from harnass.config import HarnessConfig, ProviderType, ReasoningMode
from harnass.engine.analytics import SCHEMA, FileChanges, SessionAnalytics, analyse, build_analytics, compare, from_file, to_csv
from harnass.engine.answer_tests import AnswerTests
from harnass.engine.checks import CheckResult
from harnass.engine.loop import AgentLoop
from harnass.models import AnswerTiming, ChatMessage, CloudUse, LoadedModelInfo, ReportedUsage, SessionInfo, StoredMessage
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.server.routes_analytics import build_analytics_router
from harnass.storage import SessionStore, WorkspaceLayout
from tests.fakes.jobs import JobServer, ScriptedModel, call, edit, events, only
from tests.test_answer_tests import CALC, TESTS
from tests.test_cloud_costs import PRICE, adapter_for, question
from tests.test_cloud_services import StandIn, nothing_known, sse  # noqa: F401
from tests.test_long_jobs import _own_python


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SessionStore]:
    store = SessionStore(tmp_path / "sessions.db")
    await store.initialize()
    yield store
    await store.close()


def _session(tmp_path: Path, **more: Any) -> SessionInfo:
    fields: dict[str, Any] = {
        "id": "s_a", "workspace_root": str(tmp_path), "title": "t", "provider": ProviderType.LM_STUDIO,
        "active_model_id": "m", **more,
    }  # fmt: skip
    return SessionInfo(**fields)


def _stored(*messages: ChatMessage) -> list[StoredMessage]:
    return [StoredMessage(id=n, session_id="s_a", turn_index=1, message=m) for n, m in enumerate(messages, 1)]


def _answer(usage: ReportedUsage | None = None, **timing: Any) -> ChatMessage:
    return ChatMessage(role="assistant", content="ok", model_id="m", timing=AnswerTiming(usage=usage, **timing))


ASK = ChatMessage(role="user", content="Add a function.")


# ---------------------------------------------------------------------------------------------- the numbers


def test_thinking_is_part_of_what_was_written_and_never_added_again(tmp_path: Path) -> None:
    # As in OpenAI's usage: completion_tokens_details.reasoning_tokens is a part of completion_tokens
    told = ReportedUsage(prompt_tokens=1_000, cached_tokens=600, completion_tokens=200, reasoning_tokens=150)
    record = analyse(_session(tmp_path), _stored(ASK, _answer(told, written_tokens=200)))
    assert (record.output_tokens.value, record.output_tokens.source) == (200, "provider")
    assert (record.reasoning_tokens.value, record.reasoning_tokens.source) == (150, "provider")
    assert "not added" in record.reasoning_tokens.note
    assert (record.input_tokens.value, record.cached_input_tokens.value) == (1_000, 600)


def test_what_was_read_is_split_into_new_and_cached(tmp_path: Path) -> None:
    told = _answer(ReportedUsage(prompt_tokens=1_000, cached_tokens=600, completion_tokens=20))
    both = analyse(_session(tmp_path), _stored(ASK, told, told))
    assert (both.new_input_tokens.value, both.new_input_tokens.source, both.new_input_tokens.note) == (800, "provider", "")
    # A stopped answer was read too, and nobody said how much of it the server still knew
    some = analyse(_session(tmp_path), _stored(ASK, told, _answer(prompt_estimate=1_200, estimated=True)))
    assert (some.input_tokens.value, some.cached_input_tokens.value, some.new_input_tokens.value) == (2_200, 600, 1_600)
    assert some.new_input_tokens.source == "mixed" and "1 of 2 answers" in some.new_input_tokens.note
    # Without any word about the cache it is not known, and never the whole or 0
    silent = analyse(_session(tmp_path), _stored(ASK, _answer(ReportedUsage(prompt_tokens=1_000, completion_tokens=20))))
    assert (silent.new_input_tokens.value, silent.new_input_tokens.source) == (None, "unknown")


def test_the_cache_hit_rate_counts_only_answers_where_the_server_said_both(tmp_path: Path) -> None:
    record = analyse(
        _session(tmp_path),
        _stored(
            ASK,
            _answer(ReportedUsage(prompt_tokens=1_000, cached_tokens=250, completion_tokens=10)),
            _answer(ReportedUsage(prompt_tokens=3_000, completion_tokens=10)),  # said nothing about the cache
        ),
    )
    assert (record.cache_hit_rate.value, record.cache_hit_rate.source) == (0.25, "provider")
    assert (record.input_tokens.value, record.cached_input_tokens.value) == (4_000, 250)
    nothing = analyse(_session(tmp_path), _stored(ASK, _answer(ReportedUsage(prompt_tokens=10, completion_tokens=1))))
    assert (nothing.cache_hit_rate.value, nothing.cache_hit_rate.source) == (None, "unknown")


def test_every_number_says_whether_the_server_told_it_or_the_app_guessed_it(tmp_path: Path) -> None:
    old = ChatMessage(
        role="assistant", content="ok", thinking="hmm " * 40, thinking_tokens=43,
        timing=AnswerTiming(read_tokens=300, written_tokens=40, estimated=True),  # as older chats kept it
    )  # fmt: skip
    engine = _answer(written_tokens=25, estimated=False)  # llama.cpp measured it, and sent no usage
    told = _answer(ReportedUsage(prompt_tokens=900, completion_tokens=30))
    record = analyse(_session(tmp_path), _stored(ASK, old, engine, told))
    # The older ones say only what was not in the cache, which added to a whole prompt means nothing
    assert (record.input_tokens.value, record.input_tokens.source) == (None, "unknown")
    assert "2 of 3 answers" in record.input_tokens.note
    whole = _answer(prompt_estimate=1_000, read_tokens=50)
    both = analyse(_session(tmp_path), _stored(ASK, whole, told)).input_tokens
    assert (both.value, both.source) == (900 + 1_000, "mixed") and "1 of 2 answers" in both.note
    assert (record.output_tokens.value, record.output_tokens.source) == (40 + 25 + 30, "mixed")
    assert (record.reasoning_tokens.value, record.reasoning_tokens.source) == (43, "estimated")
    assert (record.cached_input_tokens.value, record.cached_input_tokens.source) == (None, "unknown")
    assert (record.api_requests.value, record.api_requests.source) == (3, "counted")
    assert record.cost.source == "not_applicable"  # it runs on this computer
    assert record.tests.final == "not_run" and "Older chats" in record.tests.note


def test_answers_the_app_wrote_itself_are_no_requests(tmp_path: Path) -> None:
    stopped = ChatMessage(role="assistant", name="stream_stopped", content="[It went in circles.]")
    aborted = ChatMessage(role="assistant", name="stream_aborted", content="[Aborted by user]")
    record = analyse(_session(tmp_path), _stored(ASK, _answer(), stopped, aborted))
    assert record.api_requests.value == 1


# ---------------------------------------------------------------------------------------------- a real chat


@pytest.fixture
async def server(tmp_path: Path) -> AsyncIterator[JobServer]:
    async with JobServer(tmp_path, test_after_answer=True) as running:
        running.write("calc.py", CALC)
        running.write("test_calc.py", TESTS)
        _own_python(running)
        yield running


def _told(chunk: ProviderStreamChunk, **usage: int) -> ProviderStreamChunk:
    for name, value in usage.items():
        setattr(chunk, name, value)
    return chunk


async def test_a_chat_with_a_repair_keeps_its_tests_files_and_tokens(server: JobServer) -> None:
    broken = "def add(a, b):\n    return a - b\n"
    server.model.script += [
        _told(call("read", path="calc.py"), prompt_tokens=1_000, cached_tokens=0, completion_tokens=20, thinking_tokens=12),
        _told(edit("calc.py", broken), prompt_tokens=1_200, cached_tokens=1_000, completion_tokens=40),
        "Done.",
        edit("calc.py", CALC),
        "Fixed.",
    ]
    stream = events(await server.http.post(f"/sessions/{server.id}/chat", json={"message": "Change add."}))
    assert [c["outcome"] for c in only("test_check", stream)] == ["failed", "passed"]

    response = await server.http.get(f"/sessions/{server.id}/analytics")
    assert response.status_code == 200, response.text
    record = SessionAnalytics.model_validate(response.json())
    assert record.schema_version == SCHEMA and record.model_id == "smolswarm-9b"
    assert (record.tests.final, record.tests.runs) == ("passed", {"failed": 1, "passed": 1})
    assert (record.repair_requests.value, record.files.modified, record.files.created) == (1, ["calc.py"], [])
    assert (record.files.lines.value, record.files.bytes.value) == (2, len((server.root / "calc.py").read_bytes()))
    assert (record.tool_calls.value, record.failed_tool_calls.value, record.api_requests.value) == (3, 0, 5)
    # The first two answers came with the numbers of the server, the other three without
    assert record.input_tokens.source == record.output_tokens.source == "mixed"
    assert (record.cached_input_tokens.value, record.cache_hit_rate.value) == (1_000, round(1_000 / 2_200, 4))
    assert record.reasoning_tokens.value == 12
    assert record.cost.source == "not_applicable"

    sheet = await server.http.get(f"/sessions/{server.id}/analytics", params={"format": "csv"})
    assert sheet.headers["content-type"].startswith("text/csv")
    assert "attachment" in sheet.headers["content-disposition"]
    lines = {row["metric"]: row for row in csv.DictReader(io.StringIO(sheet.text))}
    assert (lines["tests_final"]["value"], lines["cached_input_tokens"]["source"]) == ("passed", "provider")
    assert (await server.http.get("/sessions/nobody/analytics")).status_code == 404


async def test_skipped_tests_and_those_that_do_not_start_are_told_apart(server: JobServer, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both are "not checked" for the app, and were always counted as unverified."""

    async def all_skipped(_tests: AnswerTests) -> CheckResult:
        return CheckResult(command="npm test", ran=True, ok=True, skipped=3)

    monkeypatch.setattr(AnswerTests, "_run", all_skipped)
    server.model.script += [call("read", path="calc.py"), edit("calc.py", CALC + "# done\n"), "Done."]
    stream = events(await server.http.post(f"/sessions/{server.id}/chat", json={"message": "Change add."}))
    assert [c["outcome"] for c in only("test_check", stream)] == ["not_checked"]
    found = SessionAnalytics.model_validate((await server.http.get(f"/sessions/{server.id}/analytics")).json()).verification
    assert (found.skipped, found.unavailable, found.unverified, found.passed) == (1, 0, 0, 0)

    server.id = await server.new_session()
    await server.plan("Change add.", ("Change add", "Add a comment."), check="no-such-test-program --all")
    await server.run(call("read", path="calc.py"), edit("calc.py", CALC + "# again\n"), "Done.")
    found = SessionAnalytics.model_validate((await server.http.get(f"/sessions/{server.id}/analytics")).json()).verification
    assert (found.skipped, found.unavailable, found.unverified) == (0, 1, 0)


# ---------------------------------------------------------------------------------------------- export


async def test_json_and_csv_have_the_same_numbers(store: SessionStore, tmp_path: Path) -> None:
    session = await store.create_session(workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="m")
    await store.append_message(session.id, ASK, 1)
    await store.append_message(session.id, _answer(ReportedUsage(prompt_tokens=50, completion_tokens=5)), 1)
    app = FastAPI()
    app.include_router(build_analytics_router(store))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        as_json = (await http.get(f"/sessions/{session.id}/analytics")).json()
        as_csv = (await http.get(f"/sessions/{session.id}/analytics?format=csv")).text
        assert (await http.get(f"/sessions/{session.id}/analytics?format=xml")).status_code == 422
    reader = csv.reader(io.StringIO(as_csv))
    assert next(reader) == ["metric", "value", "source", "note"]
    lines = {row[0]: row for row in reader}
    assert as_json["input_tokens"] == {"value": 50, "source": "provider", "note": ""}
    assert lines["input_tokens"][1:3] == ["50", "provider"]
    assert lines["cost"][2] == "not_applicable" and lines["model_id"][1] == "m"
    assert to_csv(SessionAnalytics.model_validate(as_json)) == as_csv


async def test_the_route_works_out_a_paid_price_without_touching_the_real_cost(store: SessionStore, tmp_path: Path) -> None:
    session = await store.create_session(workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="m")
    await store.append_message(session.id, ASK, 1)
    told = ReportedUsage(prompt_tokens=1_000_000, cached_tokens=400_000, completion_tokens=100_000)
    await store.append_message(session.id, _answer(told), 1)
    app = FastAPI()
    app.include_router(build_analytics_router(store))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        url = f"/sessions/{session.id}/analytics"
        priced = (await http.get(f"{url}?paid_read=1&paid_write=10&paid_cached=0.1&paid_currency=EUR")).json()
        assert priced["paid_equivalent"]["amounts"] == {"EUR": 1.64}  # 0.6 new, 0.04 cached, 1.0 written
        assert (priced["paid_equivalent"]["source"], priced["cost"]["source"]) == ("estimated", "not_applicable")
        assert "paid_equivalent_EUR,1.64,estimated" in (await http.get(f"{url}?format=csv&paid_read=1&paid_write=10&paid_cached=0.1&paid_currency=EUR")).text
        assert (await http.get(url)).json()["paid_equivalent"]["amounts"] == {}
        for wrong in ("paid_read=-1&paid_write=1", "paid_read=nan&paid_write=1", "paid_currency==1"):
            assert (await http.get(f"{url}?{wrong}")).status_code == 422


async def test_the_numbers_are_there_when_the_answer_ends(store: SessionStore, tmp_path: Path) -> None:
    """The Usage part of the app reads them as soon as it hears of the end, and only once."""
    config = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "cfg", second_look=False)
    layout = WorkspaceLayout(tmp_path, config.global_config_dir)
    layout.ensure_initialized()
    (tmp_path / "a.txt").write_text("one\n")
    model = ScriptedModel()
    model.script += [_told(call("read", path="a.txt"), prompt_tokens=900, completion_tokens=9)]
    model.script += [_told(ProviderStreamChunk(content_delta="Done."), prompt_tokens=1_000, completion_tokens=10)]
    session = await store.create_session(tmp_path, ProviderType.LM_STUDIO, "m")
    loop = AgentLoop(config=config, layout=layout, store=store, adapter=model)
    found = [await build_analytics(store, session) async for event in loop.run_turn(session=session, user_text="Read a.txt") if event.type == "done"]
    (record,) = found
    assert (record.input_tokens.value, record.output_tokens.value) == (1_900, 19)
    assert (record.api_requests.value, record.tool_calls.value) == (2, 1)


async def test_the_changed_files_are_read_beside_the_event_loop(store: SessionStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    where = []
    monkeypatch.setattr("harnass.engine.analytics._files", lambda *_: where.append(threading.current_thread()) or FileChanges())
    await build_analytics(store, await store.create_session(tmp_path, ProviderType.LM_STUDIO, "m"))
    assert where and where[0] is not threading.current_thread()


# ---------------------------------------------------------------------------------------------- compare


def _record(tmp_path: Path, *, model: str = "m", level: str = "", task: str = "Add a function.", passed: bool | None = True) -> SessionAnalytics:
    session = _session(tmp_path, active_model_id=model, reasoning_level=level)
    answer = _answer(ReportedUsage(prompt_tokens=100, completion_tokens=10))
    answer.model_id = model
    checks = [] if passed is None else [{"outcome": "passed" if passed else "failed", "good": passed}]
    return analyse(session, _stored(ChatMessage(role="user", content=task), answer), checks=checks)


def test_equivalent_runs_are_compared_number_by_number(tmp_path: Path) -> None:
    a, b = _record(tmp_path), _record(tmp_path, passed=False)
    b.output_tokens.value = 25
    both = compare(a, b)
    assert both.equivalent and both.warnings == []
    change = {d.metric: d for d in both.differences}
    assert (change["output_tokens"].a, change["output_tokens"].b, change["output_tokens"].change) == (10, 25, 15.0)
    assert change["tests_final"].change is None
    assert both.quality_and_cost is not None
    assert [(q.tests, q.cost_source) for q in both.quality_and_cost] == [("passed", "not_applicable"), ("failed", "not_applicable")]


def test_runs_with_another_model_settings_or_task_are_not_equivalent(tmp_path: Path) -> None:
    both = compare(_record(tmp_path), _record(tmp_path, model="other", level="high"))
    assert not both.equivalent
    assert any("Different models" in w for w in both.warnings)
    assert any("reasoning" in w and "level - and high" in w for w in both.warnings)
    assert both.quality_and_cost is not None  # the same task with test results: still worth seeing

    other_task = compare(_record(tmp_path), _record(tmp_path, task="Write a poem."))
    assert not other_task.equivalent and other_task.quality_and_cost is None
    assert "same task" in other_task.quality_note


def test_quality_is_never_set_against_cost_without_test_results(tmp_path: Path) -> None:
    both = compare(_record(tmp_path), _record(tmp_path, passed=None))
    assert both.quality_and_cost is None and "test results" in both.quality_note


# ---------------------------------------------------------------------------------------------- services


async def test_a_guessed_answer_at_a_service_makes_the_cost_an_estimate(store: SessionStore, tmp_path: Path) -> None:
    def no_usage(_body: dict[str, Any]) -> httpx.Response:  # as when an answer is stopped
        return sse({"choices": [{"delta": {"content": "hello"}}]})

    def usage(_body: dict[str, Any]) -> httpx.Response:
        told = {"prompt_tokens": 1000, "completion_tokens": 200, "prompt_tokens_details": {"cached_tokens": 600}}
        return sse({"choices": [{"delta": {"content": "hello"}}]}, {"choices": [], "usage": told})

    answers = iter([usage, no_usage])
    adapter = adapter_for(store, StandIn(models=[{"id": "m", "pricing": PRICE}], answer=lambda body: next(answers)(body)))
    session = await store.create_session(workspace_root=tmp_path, provider=ProviderType.OPENAI_COMPAT, active_model_id="cloud/sarvam/m")
    for _ in range(2):
        assert [c async for c in adapter.stream_chat(question(chat_id=session.id))]
    record = await build_analytics(store, session)
    assert (record.cost.service_requests, record.cost.estimated_requests) == (2, 1)
    assert record.cost.source == "estimated" and set(record.cost.amounts) == {"INR"}
    assert record.service_models == ["cloud/sarvam/m"]
    assert "guessed" in record.cost.note


async def test_a_service_without_prices_has_no_cost(store: SessionStore, tmp_path: Path) -> None:
    session = await store.create_session(workspace_root=tmp_path, provider=ProviderType.OPENAI_COMPAT, active_model_id="x")
    await store.add_cloud_use(CloudUse(session_id=session.id, model_id="x", read_tokens=10, written_tokens=2))
    record = await build_analytics(store, session)
    assert (record.cost.amounts, record.cost.source) == ({}, "unknown")


# ---------------------------------------------------------------------------------------------- older chats


async def test_chats_from_before_still_load(tmp_path: Path) -> None:
    path = tmp_path / "sessions.db"
    with sqlite3.connect(path) as old:  # the cost table of 0.9.3, without estimated_requests
        old.execute(
            "CREATE TABLE cloud_use (day TEXT NOT NULL, session_id TEXT NOT NULL, model_id TEXT NOT NULL,"
            " currency TEXT NOT NULL, requests INTEGER NOT NULL DEFAULT 0, read_tokens INTEGER NOT NULL DEFAULT 0,"
            " cached_tokens INTEGER NOT NULL DEFAULT 0, written_tokens INTEGER NOT NULL DEFAULT 0,"
            " cost REAL NOT NULL DEFAULT 0, PRIMARY KEY (day, session_id, model_id, currency))"
        )
        old.execute("INSERT INTO cloud_use VALUES ('2026-12-01', 's_old', 'cloud/x/m', 'USD', 3, 30, 0, 9, 0.5)")
    store = SessionStore(path)
    await store.initialize()
    try:
        session = await store.create_session(
            workspace_root=tmp_path, provider=ProviderType.OPENAI_COMPAT, active_model_id="cloud/x/m",
            reasoning_mode=ReasoningMode.THINK, session_id="s_old",
        )  # fmt: skip
        message_id = await store.append_message(session.id, ASK, 1)
        answer_id = await store.append_message(session.id, _answer(), 1)
        with sqlite3.connect(path) as raw:  # an answer as 0.9.3 saved it
            old_timing = json.dumps({"read_tokens": 12, "written_tokens": 4, "estimated": True})
            raw.execute("UPDATE messages SET timing_json = ? WHERE id = ?", (old_timing, answer_id))
        loaded = await store.get_all_messages(session.id)
        assert loaded[1].message.timing is not None and loaded[1].message.timing.usage is None
        record = await build_analytics(store, session)
        assert (record.input_tokens.value, record.input_tokens.source) == (None, "unknown")  # 12 were not in the cache
        assert (record.output_tokens.value, record.output_tokens.source) == (4, "estimated")
        assert record.cost.amounts == {"USD": 0.5} and record.cost.estimated_requests == 0
        assert record.reasoning.mode == "think"
        await store.add_check_result(session.id, 1, outcome="passed", good=True)
        await store.close()
        with sqlite3.connect(path) as raw:  # a database from before the way a run ended was kept
            raw.execute("ALTER TABLE check_results DROP COLUMN status")
        await store.initialize()
        assert [(c["outcome"], c["status"]) for c in await store.check_results(session.id)] == [("passed", "")]
        await store.rewind_to(session.id, message_id)  # what is taken back has no test results any more
        assert await store.check_results(session.id) == []
    finally:
        await store.close()


# ---------------------------------------------------------------------------------------------- headless runs


class _Thinker(BaseProviderAdapter):
    """Edits a file, then says it is done. The server reports its thinking as part of what it wrote."""

    def __init__(self) -> None:
        self.calls = 0

    async def list_models(self) -> list[LoadedModelInfo]:
        return [LoadedModelInfo(model_id="demo-model", provider=ProviderType.OPENAI_COMPAT, context_length=65_536)]

    async def health_check(self) -> bool:
        return True

    async def stream_chat(
        self, request: ProviderRequest, cancel_event: asyncio.Event | None = None
    ) -> AsyncIterator[ProviderStreamChunk]:
        self.calls += 1
        if self.calls == 1:
            arguments = json.dumps({"path": "hello.txt", "old": "", "new": "done\n"})
            yield ProviderStreamChunk(
                thinking_delta="Write the file.",
                tool_call_deltas=[{"index": 0, "id": "call_1", "function": {"name": "edit", "arguments": arguments}}],
                prompt_tokens=1_000, cached_tokens=0, completion_tokens=200, thinking_tokens=150,
                finish_reason="tool_calls",
            )  # fmt: skip
            return
        yield ProviderStreamChunk(
            content_delta="Created hello.txt.", prompt_tokens=1_200, cached_tokens=900, completion_tokens=10,
            finish_reason="stop",
        )  # fmt: skip


async def test_a_headless_run_keeps_its_record_and_the_cli_reads_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    out = tmp_path / "trajectory.json"
    export = tmp_path / "export.json"
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / "cfg")
    args = cli._build_parser().parse_args(
        [
            "run", "--workspace", str(ws), "--prompt", "Create hello.txt with 'done'.", "--full-access",
            "--benchmark-mode", "--no-graph", "--model", "demo-model", "--base-url", "http://127.0.0.1:8000/v1",
            "--effort", "high", "--trajectory-out", str(out),
        ]
    )  # fmt: skip
    with patch("harnass.cli.create_provider_adapter", return_value=_Thinker()):
        assert await cli._cmd_run(args, cfg) == 0

    record = from_file(out)
    assert (record.input_tokens.value, record.input_tokens.source) == (2_200, "provider")
    assert (record.output_tokens.value, record.reasoning_tokens.value) == (210, 150)  # not 360
    assert (record.cache_hit_rate.value, record.reasoning.effort) == (round(900 / 2_200, 4), "high")
    assert (record.files.created, record.files.lines.value, record.files.bytes.value) == (["hello.txt"], 1, 5)
    assert record.tool_calls.value == 1 and record.api_requests.value == 2
    assert record.cost.source == "unknown"  # an own server, and nothing was counted for it

    capsys.readouterr()
    by_id = cli._build_parser().parse_args(["analytics", record.session_id, "--csv"])
    assert await cli._cmd_analytics(by_id, cfg) == 0
    lines = {row[0]: row for row in csv.reader(io.StringIO(capsys.readouterr().out))}
    assert lines["output_tokens"][1:3] == ["210", "provider"] and lines["files_created"][1] == "1"

    saved = cli._build_parser().parse_args(["analytics", record.session_id, "--out", str(export)])
    assert await cli._cmd_analytics(saved, cfg) == 0
    assert from_file(export).output_tokens == record.output_tokens
    # What was sent is kept with each answer, so the export knows it as well as the run's own file
    versus = cli._build_parser().parse_args(["analytics", str(out), "--compare", str(export), "--strict"])
    assert await cli._cmd_analytics(versus, cfg) == 0
    assert from_file(export).reasoning.efforts == record.reasoning.efforts == ["high"]
    capsys.readouterr()
    itself = cli._build_parser().parse_args(["analytics", str(export), "--compare", str(export), "--strict"])
    assert await cli._cmd_analytics(itself, cfg) == 0
    same = json.loads(capsys.readouterr().out)
    assert same["equivalent"] and all(d["change"] in (None, 0) for d in same["differences"])

    missing = cli._build_parser().parse_args(["analytics", "s_nobody"])
    assert await cli._cmd_analytics(missing, cfg) == 1
    assert "no chat or file" in capsys.readouterr().err
