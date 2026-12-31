"""What 0.9.4 adds to the analytics: shortenings with their size, repairs, checks, memory, agents and paid prices."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from harnass import cli
from harnass.config import HarnessConfig, ProviderType, ReasoningMode
from harnass.engine.analytics import COMPRESSION_KINDS, SessionAnalytics, add_run, analyse, build_analytics, compare, comparison_csv, from_file, price_as_paid, to_csv
from harnass.engine.archive import ChunkArchiver
from harnass.engine.atif import AtifLog
from harnass.engine.dialects import ModelDialectRegistry
from harnass.models import (
    JOB_TASK,
    TEST_CHECK,
    ArchiveChunkRecord,
    ChatMessage,
    CloudUse,
    ModelPrice,
    ReportedUsage,
    ToolCall,
)
from harnass.providers.base import ProviderRequest, ProviderStreamChunk
from harnass.runtime.ram_use import RamSampler, RamUse, current_bytes, peak_bytes
from harnass.storage import SessionStore, WorkspaceLayout
from tests.fakes.jobs import JobServer, ScriptedModel, edit, events
from tests.test_session_analytics import ASK, _answer, _session, _stored, _Thinker


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SessionStore]:
    store = SessionStore(tmp_path / "sessions.db")
    await store.initialize()
    yield store
    await store.close()


class _Summary(_Thinker):
    """Sums a chat up for Smart Compress."""

    async def stream_chat(self, request: ProviderRequest, cancel_event: Any = None) -> AsyncIterator[ProviderStreamChunk]:
        yield ProviderStreamChunk(
            content_delta="Goal:\n- keep the shop orders right\n\nOpen / Next:\n- the refunds", prompt_tokens=700, completion_tokens=60
        )


def _chunk(n: int, record_kind: str = "rollover", **metadata: Any) -> ArchiveChunkRecord:
    return ArchiveChunkRecord(
        session_id="s_a", chunk_name=f"chunk_{n:03d}.md", kind=record_kind, turn_start=n, turn_end=n, file_path=f"/x/{n}.md",
        line_count=1, summary="", metadata={"topic": "t", **metadata},
    )  # fmt: skip


# ---------------------------------------------------------------------------------------------- shortenings


def test_each_shortening_keeps_its_kind_its_size_and_who_started_it(tmp_path: Path) -> None:
    chunks = [
        _chunk(1, record_kind="rollover", **{"kind": "archive", "tokens_before": 9_000, "tokens_after": 3_000, "automatic": True}),
        _chunk(2, **{"kind": "smart_compress", "tokens_before": 8_000, "tokens_after": 2_000, "automatic": False}),
        _chunk(3, **{"kind": "fast_compress", "tokens_before": 7_000, "tokens_after": 2_500, "automatic": True}),
        _chunk(4, record_kind="checkpoint"),  # a checkpoint is no shortening
    ]
    record = analyse(_session(tmp_path), _stored(ASK, _answer()), chunks=chunks)
    found = record.compressions
    assert record.context_compressions.value == 3
    assert found.by_kind == {"archive": 1, "fast_compress": 1, "smart_compress": 1, "unknown": 0}
    assert (found.automatic, found.manual, found.trigger_unknown) == (2, 1, 0)
    assert (found.tokens_before.value, found.tokens_after.value) == (24_000, 7_500)
    assert found.tokens_before.source == "estimated" and "3 of 3" in found.tokens_before.note
    assert [e.kind for e in found.events] == ["archive", "smart_compress", "fast_compress"]


async def test_the_real_archiver_and_the_analytics_mean_the_same(tmp_path: Path, store: SessionStore) -> None:
    """Each way to shorten, by itself and by hand, comes out of the analytics as the app told it."""
    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "cfg", soft_token_cap=6_000)
    layout = WorkspaceLayout(tmp_path, cfg.global_config_dir)
    layout.ensure_initialized()
    archiver, told = ChunkArchiver(config=cfg, store=store), []
    for kind, by_itself in [(kind, by_itself) for kind in COMPRESSION_KINDS for by_itself in (True, False)]:
        session = await store.create_session(
            workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="m", auto_rollover_strategy=kind
        )
        for n in range(1, 9):
            await store.append_message(session.id, ChatMessage(role="user", content=f"Check order {n}."), n)
            await store.append_message(session.id, ChatMessage(role="assistant", content="An answer about the orders. " * 150), n)
        if by_itself:
            out = await archiver.compress_turns(session=session, layout=layout, protect_turn_index=8, adapter=_Summary())
        elif kind == "archive":
            out, _ = await archiver.archive_turns(session=session, layout=layout, force=True)
        elif kind == "fast_compress":
            out = await archiver.fast_compress(session=session, layout=layout)
        else:
            out = await archiver.llm_compress(session=session, layout=layout, adapter=_Summary())
        record = await build_analytics(store, session)
        found = record.compressions
        told.append(kind)
        # Only Smart Compress asks the model. What that took stands apart from the numbers of the answers
        smart = kind == "smart_compress"
        assert found.summary_requests.value == int(smart) and record.api_requests.value == 8
        assert (found.summary_input_tokens.value, found.summary_output_tokens.value) == ((700, 60) if smart else (None, None))
        assert found.summary_input_tokens.source == ("provider" if smart else "unknown")
        assert (found.summary_time_ms.source == "measured") == smart
        assert f"compression_summary_requests,{int(smart)}," in to_csv(record)
        assert [(e.kind, e.automatic, e.tokens_before, e.tokens_after) for e in found.events] == [
            (kind, by_itself, out.before_tokens, out.after_tokens)
        ]
    assert len(told) == 6


def test_a_record_kept_in_the_archive_counts_once(tmp_path: Path) -> None:
    """The first versions of 0.9.4 wrote it there, also for messages of which only the start stayed."""
    inside = {"kind": "archive", "tokens_before": 9_000, "tokens_after": 3_000, "automatic": True}
    chunks = [_chunk(1, compression=inside), _chunk(2, record_kind="offload", compression=inside), _chunk(3, record_kind="offload"), _chunk(4)]
    row = {"kind": "smart_compress", "tokens_before": 8_000, "tokens_after": 2_000, "automatic": False, "created_at": "9"}
    found = analyse(
        _session(tmp_path), _stored(ASK, _answer()), chunks=chunks,
        shortenings=[{**row, "chunk_name": "chunk_004.md"}, {**row, "chunk_name": ""}],
    ).compressions
    assert found.by_kind == {"archive": 2, "fast_compress": 0, "smart_compress": 2, "unknown": 0}
    assert (found.automatic, found.manual, found.tokens_before.value) == (2, 2, 34_000)


def test_older_shortenings_say_unknown_and_never_guess(tmp_path: Path) -> None:
    old = [_chunk(1), _chunk(2, manual=True)]  # as 0.9.3 kept them
    record = analyse(_session(tmp_path), _stored(ASK, _answer()), chunks=old)
    found = record.compressions
    assert record.context_compressions.value == 2
    assert found.by_kind["unknown"] == 2 and found.trigger_unknown == 2
    assert all((e.kind, e.tokens_before, e.tokens_after, e.automatic) == ("unknown", None, None, None) for e in found.events)
    assert (found.tokens_before.value, found.tokens_before.source) == (None, "unknown")
    lines = {row["metric"]: row for row in csv.DictReader(io.StringIO(to_csv(record)))}
    assert lines["compression_tokens_before"]["value"] == "" and lines["compression_tokens_before"]["source"] == "unknown"
    assert lines["compressions_unknown"]["value"] == "2"


def test_a_shortening_with_half_its_sizes_is_left_out_of_the_sums(tmp_path: Path) -> None:
    chunks = [
        _chunk(1, **{"kind": "archive", "tokens_before": 5_000, "tokens_after": 1_000, "automatic": True}),
        _chunk(2, **{"kind": "archive", "tokens_before": 4_000, "automatic": "yes"}),  # broken: no size after
    ]
    found = analyse(_session(tmp_path), _stored(ASK, _answer()), chunks=chunks).compressions
    assert (found.tokens_before.value, found.tokens_after.value) == (5_000, 1_000)
    assert "1 of 2" in found.tokens_before.note and found.trigger_unknown == 1


# ---------------------------------------------------------------------------------------------- repairs and checks


def test_correction_rounds_count_only_repairs_the_model_worked_on(tmp_path: Path) -> None:
    fix = ChatMessage(role="user", name=TEST_CHECK, content="1 failed")
    task = ChatMessage(role="user", name=JOB_TASK, content="Next task.")
    messages = _stored(ASK, _answer(), fix, _answer(), fix, _answer(), task, _answer(), fix, _answer(), fix)
    record = analyse(_session(tmp_path), messages)
    assert record.repair_requests.value == 4  # every repair the app asked for
    assert (record.correction_rounds.value, record.most_correction_rounds.value) == (3, 2)  # the last one has no answer


def test_verification_splits_every_check_into_five_words(tmp_path: Path) -> None:
    said = ["passed", "failed", "failed_before", "not_checked", "skipped", "unavailable", "something_new"]
    checks = [{"outcome": o, "good": o == "passed"} for o in said]
    record = analyse(_session(tmp_path), _stored(ASK, _answer()), checks=checks)
    found = record.verification
    assert (found.passed, found.failed, found.skipped, found.unavailable, found.unverified) == (1, 2, 1, 1, 2)
    assert found.source == "counted"
    ended = ["skipped", "could_not_start", "timed_out", "no_tests", "stopped", ""]
    rows = [{"outcome": "not_checked", "good": True, "status": status} for status in ended]
    rows.append({"outcome": "failed", "good": False, "status": "timed_out"})  # the verdict on the work comes first
    by_end = analyse(_session(tmp_path), _stored(ASK, _answer()), checks=rows).verification
    assert (by_end.skipped, by_end.unavailable, by_end.unverified, by_end.failed) == (1, 2, 3, 1)
    assert record.tests.runs["failed_before"] == 1  # the tests keep the outcome as it was said
    nothing = analyse(_session(tmp_path), _stored(ASK, _answer())).verification
    assert nothing.source == "unknown" and nothing.passed == 0


# ---------------------------------------------------------------------------------------------- memory


def test_memory_is_measured_only_where_a_run_measured_it(tmp_path: Path) -> None:
    plain = analyse(_session(tmp_path), _stored(ASK, _answer()))
    assert (plain.ram_peak_mb.value, plain.ram_peak_mb.source) == (None, "unknown")
    use = RamUse(peak_mb=512.5, average_mb=400.0, samples=10, note="The app's own process only.")
    measured = analyse(_session(tmp_path), _stored(ASK, _answer()), ram=use)
    assert (measured.ram_peak_mb.value, measured.ram_peak_mb.source) == (512.5, "measured")
    assert (measured.ram_average_mb.value, measured.ram_average_mb.source) == (400.0, "measured")
    no_average = analyse(_session(tmp_path), _stored(ASK, _answer()), ram=RamUse(peak_mb=300.0))
    assert no_average.ram_average_mb.source == "unknown"


def test_the_memory_of_a_chat_is_known_from_its_answers(tmp_path: Path) -> None:
    record = analyse(_session(tmp_path), _stored(ASK, _answer(ram_mb=200.0), _answer(ram_mb=320.0), _answer()))
    assert (record.ram_peak_mb.value, record.ram_average_mb.value) == (320.0, 260.0)
    assert record.ram_peak_mb.source == "measured" and "Looked at 2 times" in record.ram_average_mb.note
    run = {"process_ram": RamUse(peak_mb=400.0, average_mb=300.0, samples=50).model_dump()}
    assert add_run(record, run).ram_peak_mb.value == 400.0  # a run looked the whole time


async def test_the_app_keeps_its_memory_with_every_answer(tmp_path: Path) -> None:
    async with JobServer(tmp_path, verify_after_edit=False) as server:
        server.model.script += ["Hello."]
        await server.http.post(f"/sessions/{server.id}/chat", json={"message": "Hello"})
        record = (await server.http.get(f"/sessions/{server.id}/analytics")).json()
    if current_bytes() is None:  # a system that only says the largest size
        assert record["ram_peak_mb"]["value"] is None
    else:
        assert record["ram_peak_mb"]["source"] == "measured" and record["ram_peak_mb"]["value"] > 1


@pytest.mark.skipif(sys.platform != "linux", reason="Only Linux hands the peak of a program on to the one it starts")
def test_the_peak_is_not_that_of_the_program_that_started_this_one(monkeypatch: pytest.MonkeyPatch) -> None:
    import resource

    monkeypatch.setattr(resource, "getrusage", lambda _who: SimpleNamespace(ru_maxrss=900 * 1024 * 1024))  # 900 GB
    peak, now = peak_bytes(), current_bytes()
    assert peak is not None and now is not None and now * 0.5 < peak < 900 * 2**30


async def test_the_sampler_measures_this_process(tmp_path: Path) -> None:
    sampler = RamSampler(every_s=0.01)
    sampler.start()
    use = await sampler.stop()
    if peak_bytes() is None:  # a system that does not say it
        assert use.peak_mb is None and use.note
    else:
        assert use.peak_mb is not None and use.peak_mb > 1
        assert use.average_mb is None or use.average_mb <= use.peak_mb


# ---------------------------------------------------------------------------------------------- agents and cost


def test_agents_split_the_numbers_and_are_never_added_again(tmp_path: Path) -> None:
    session = _session(tmp_path, provider=ProviderType.OPENAI_COMPAT)
    cloud = [{"model_id": "cloud/x/m", "currency": "USD", "requests": 3, "estimated_requests": 0,
              "read_tokens": 300, "cached_tokens": 0, "written_tokens": 30, "cost": 0.3}]  # fmt: skip
    agents = [
        {"role": "developer", "currency": "USD", "requests": 2, "read_tokens": 200, "cached_tokens": 50,
         "written_tokens": 20, "cost": 0.2, "estimated_requests": 0},
        {"role": "reviewer", "currency": "USD", "requests": 1, "read_tokens": 100, "cached_tokens": 0,
         "written_tokens": 10, "cost": 0.1, "estimated_requests": 1},
    ]  # fmt: skip
    record = analyse(session, _stored(ASK, _answer()), cloud_rows=cloud, agent_rows=agents)
    assert record.cost.amounts == {"USD": 0.3}  # not 0.6
    assert [(a.role, a.requests, a.cost, a.source) for a in record.agents] == [
        ("developer", 2, {"USD": 0.2}, "provider"), ("reviewer", 1, {"USD": 0.1}, "mixed"),
    ]  # fmt: skip
    assert any("not added" in n for n in record.notes)
    lines = {row["metric"]: row for row in csv.DictReader(io.StringIO(to_csv(record)))}
    assert lines["agents_used"]["value"] == "2" and lines["agent_developer_cached_input_tokens"]["value"] == "50"
    without = analyse(session, _stored(ASK, _answer()), cloud_rows=cloud)
    assert without.agents == [] and "agent_developer_requests" not in to_csv(without)


async def test_the_store_counts_agent_sessions_for_their_chat_by_role(store: SessionStore, tmp_path: Path) -> None:
    session = await store.create_session(workspace_root=tmp_path, provider=ProviderType.OPENAI_COMPAT, active_model_id="m")
    await store.add_cloud_use(CloudUse(session_id=session.id, model_id="m", currency="USD", read_tokens=10, cost=0.1))
    assert await store.session_agent_use(session.id) == []  # a chat without agents
    branch = await store.create_session(workspace_root=tmp_path, provider=ProviderType.OPENAI_COMPAT, active_model_id="m")
    await store.set_parent_session(branch.id, session.id)  # a branch of the chat: its use stays its own
    await store.add_cloud_use(CloudUse(session_id=branch.id, model_id="m", currency="USD", read_tokens=5, cost=0.7))
    agent = await store.create_session(workspace_root=tmp_path, provider=ProviderType.OPENAI_COMPAT, active_model_id="m")
    await store.set_parent_session(agent.id, session.id, agent_role="tester")
    await store.add_cloud_use(CloudUse(session_id=agent.id, model_id="m", currency="USD", read_tokens=40, cost=0.4))
    rows = await store.session_agent_use(session.id)
    assert [(r["role"], r["requests"], r["cost"]) for r in rows] == [("tester", 1, 0.4)]
    record = await build_analytics(store, session)
    assert [a.role for a in record.agents] == ["tester"]
    assert record.cost.amounts == {"USD": 0.5}  # the chat and its agent, each once, and not the branch


class _Service(ScriptedModel):
    """A model at a service. Every answer reads 1,000 tokens, writes 100 and costs 0.05 USD, which is booked as the real one does."""

    async def stream_chat(self, request: ProviderRequest, cancel_event: Any = None) -> AsyncIterator[ProviderStreamChunk]:
        async for chunk in super().stream_chat(request, cancel_event):
            chunk.prompt_tokens, chunk.cached_tokens, chunk.completion_tokens = 1_000, 400, 100
            yield chunk
        use = CloudUse(
            session_id=request.session_id or request.chat_id, model_id="cloud/openai/gpt-5", currency="USD",
            read_tokens=1_000, cached_tokens=400, written_tokens=100, cost=0.05,
        )  # fmt: skip
        await self.on_use(use)


async def test_what_agents_use_counts_once_for_their_chat(tmp_path: Path) -> None:
    """Without it, a benchmark would find that Multi-Agent Mode reads nothing and is free."""
    model, copy = _Service(), tmp_path / "copy"  # an agent that works beside others has a folder of its own
    copy.mkdir()
    async with JobServer(tmp_path, model, verify_after_edit=False, page_check=False) as server:
        architect = await server.new_session()
        developer = await server.new_session(workspace_root=str(copy))
        model.script += ["Yes?", "The plan: one page.", edit("page.html", "<p>Hello</p>\n"), "Made the page."]
        for one, text in ((server.id, "Hello"), (architect, "Plan it"), (developer, "Build the page")):
            assert events(await server.http.post(f"/sessions/{one}/chat", json={"message": text}))[-1][0] == "done"
        db, chat = server.config.global_config_dir / "sessions.db", server.id
    store = SessionStore(db)
    await store.initialize()
    try:
        await store.set_parent_session(architect, chat, agent_role="architect")
        await store.set_parent_session(developer, chat, agent_role="developer")
        session = await store.get_session(chat)
        assert session is not None
        record = await build_analytics(store, session)
        spent = await store.cloud_spending(session_id=chat)
    finally:
        await store.close()

    assert record.cost.amounts == {"USD": 0.2} and record.cost.service_requests == 4
    assert (spent.costs, spent.read_tokens) == ({"USD": 0.2}, 4_000)  # what the screen shows for the chat
    assert [(a.role, a.requests, a.input_tokens) for a in record.agents] == [("architect", 1, 1_000), ("developer", 2, 2_000)]
    assert (record.input_tokens.value, record.input_tokens.source) == (4_000, "provider")
    assert (record.cached_input_tokens.value, record.output_tokens.value) == (1_600, 400)
    assert (record.api_requests.value, record.tool_calls.value, record.files.created) == (4, 1, ["page.html"])


def test_a_free_model_costs_nothing_and_its_paid_equivalent_stays_apart(tmp_path: Path) -> None:
    session = _session(tmp_path, provider=ProviderType.OPENAI_COMPAT)
    free = [{"model_id": "cloud/openrouter/m:free", "currency": "USD", "requests": 2, "estimated_requests": 0,
             "read_tokens": 2_000, "cached_tokens": 0, "written_tokens": 500, "cost": 0.0}]  # fmt: skip
    told = ReportedUsage(prompt_tokens=1_000_000, cached_tokens=200_000, completion_tokens=100_000, reasoning_tokens=60_000)
    record = analyse(session, _stored(ASK, _answer(told)), cloud_rows=free)
    assert (record.cost.amounts, record.cost.free_requests) == ({"USD": 0.0}, 2)
    assert "no price" in record.cost.note and record.paid_equivalent.amounts == {}
    price_as_paid(record, ModelPrice(currency="USD", read=1.0, write=10.0, cached=0.1))
    # 800k unread at 1, 200k cached at 0.1, 100k written at 10. The 60k of thinking are in the 100k already
    assert record.paid_equivalent.amounts == {"USD": round(0.8 + 0.02 + 1.0, 6)}
    assert record.paid_equivalent.source == "estimated" and "Never charged" in record.paid_equivalent.note
    assert record.cost.amounts == {"USD": 0.0}  # the real charge is untouched
    lines = {row["metric"]: row for row in csv.DictReader(io.StringIO(to_csv(record)))}
    assert (lines["paid_equivalent_USD"]["value"], lines["cost_USD"]["value"]) == ("1.82", "0.0")
    assert lines["free_service_requests"]["value"] == "2"


# ---------------------------------------------------------------------------------------------- export and compare


def test_a_file_name_never_becomes_a_formula_in_the_sheet(tmp_path: Path) -> None:
    name = '=HYPERLINK("evil.example","open").js'
    call = ToolCall(id="c1", name="edit", arguments={"path": name})
    wrote = ChatMessage(role="tool", name="edit", tool_call_id="c1", content="ok", diff="--- /dev/null\n+++ b\n+x\n")
    answer = ChatMessage(role="assistant", content="", tool_calls=[call], model_id="m")
    record = analyse(_session(tmp_path), _stored(ASK, answer, wrote))
    assert record.files.created == [name]
    lines = {row[0]: row for row in csv.reader(io.StringIO(to_csv(record)))}
    assert lines["files_created"][3] == f"'{name}"
    both = compare(record, analyse(_session(tmp_path), _stored(ASK, _answer())))
    changes = [row[5] for row in csv.reader(io.StringIO(comparison_csv(both)))]
    assert any(change.startswith("-") for change in changes)  # numbers below zero stay numbers


async def test_a_branch_counts_only_what_was_asked_in_it(tmp_path: Path, store: SessionStore) -> None:
    chat = await store.create_session(workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="m")
    usage = ReportedUsage(prompt_tokens=1_000, completion_tokens=100)
    await store.append_message(chat.id, ASK.model_copy(update={"created_at": "2026-01-01T10:00:00+00:00"}), 1)
    before = _answer(usage).model_copy(update={"created_at": "2026-01-01T10:00:05+00:00"})
    last = await store.append_message(chat.id, before, 1)
    branch, copied, _ = await store.fork_session(chat.id, last)
    assert len(copied) == 2
    empty = await build_analytics(store, branch)
    assert (empty.api_requests.value, empty.input_tokens.value) == (0, None) and any("A branch" in n for n in empty.notes)
    await store.append_message(branch.id, ChatMessage(role="user", content="And now?"), 2)
    await store.append_message(branch.id, _answer(ReportedUsage(prompt_tokens=1_300, completion_tokens=20)), 2)
    asked, whole = await build_analytics(store, branch), await build_analytics(store, chat)
    assert (asked.api_requests.value, asked.input_tokens.value, asked.output_tokens.value) == (1, 1_300, 20)
    assert (whole.api_requests.value, whole.input_tokens.value) == (1, 1_000)
    assert asked.task_sha256 == whole.task_sha256  # it is still about the same


def test_the_new_csv_lines_and_compare(tmp_path: Path) -> None:
    chunks = [_chunk(1, **{"kind": "archive", "tokens_before": 9_000, "tokens_after": 3_000, "automatic": True})]
    a = analyse(_session(tmp_path), _stored(ASK, _answer()), chunks=chunks, checks=[{"outcome": "passed"}])
    b = analyse(
        _session(tmp_path), _stored(ASK, _answer()), checks=[{"outcome": "failed"}], ram=RamUse(peak_mb=100.0, average_mb=90.0)
    )
    header, *body = list(csv.reader(io.StringIO(to_csv(a))))
    assert header == ["metric", "value", "source", "note"]
    names = [row[0] for row in body]
    for name in (
        "compressions_archive", "compressions_fast_compress", "compressions_smart_compress", "compressions_unknown",
        "compressions_automatic", "compressions_manual", "compression_tokens_before", "compression_tokens_after",
        "correction_rounds", "most_correction_rounds", "verification_passed", "verification_failed",
        "verification_skipped", "verification_unavailable", "verification_unverified", "ram_peak_mb", "ram_average_mb",
        "agents_used", "free_service_requests", "paid_equivalent",
    ):  # fmt: skip
        assert name in names, name
    assert len(names) == len(set(names))
    both = compare(a, b)
    change = {d.metric: d for d in both.differences}
    assert (change["compressions_archive"].a, change["compressions_archive"].b, change["compressions_archive"].change) == (1, 0, -1.0)
    assert change["verification_failed"].change == 1.0
    assert (change["ram_peak_mb"].a_source, change["ram_peak_mb"].b_source) == ("unknown", "measured")
    assert any("only one side measured" in w for w in both.warnings)
    assert both.equivalent  # what was measured says nothing about the task or the model
    sheet = {row["metric"]: row for row in csv.DictReader(io.StringIO(comparison_csv(both)))}
    assert sheet["compression_tokens_before"]["a"] == "9000" and sheet["compression_tokens_before"]["b"] == ""


def test_a_record_from_0_9_3_still_loads_with_the_new_fields_unknown(tmp_path: Path) -> None:
    record = analyse(_session(tmp_path), _stored(ASK, _answer()))
    old = record.model_dump(mode="json")
    for name in ("compressions", "correction_rounds", "most_correction_rounds", "verification", "ram_peak_mb",
                 "ram_average_mb", "agents", "paid_equivalent"):  # fmt: skip
        del old[name]
    old["cost"].pop("free_requests")
    path = tmp_path / "old.json"
    path.write_text(json.dumps(old), encoding="utf-8")
    loaded = from_file(path)
    assert loaded.ram_peak_mb.source == "unknown" and loaded.compressions.events == [] and loaded.agents == []
    assert compare(loaded, record).equivalent


# ---------------------------------------------------------------------------------------------- headless runs and ATIF


async def test_a_headless_run_measures_its_memory_and_writes_the_new_numbers_to_atif(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = tmp_path / "repo"
    ws.mkdir()
    out, atif = tmp_path / "trajectory.json", tmp_path / "run.atif.json"
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / "cfg")
    args = cli._build_parser().parse_args(
        [
            "run", "--workspace", str(ws), "--prompt", "Create hello.txt with 'done'.", "--full-access",
            "--benchmark-mode", "--no-graph", "--model", "demo-model", "--base-url", "http://127.0.0.1:8000/v1",
            "--trajectory-out", str(out), "--atif", str(atif),
        ]
    )  # fmt: skip
    with patch("harnass.cli.create_provider_adapter", return_value=_Thinker()):
        assert await cli._cmd_run(args, cfg) == 0

    trajectory = json.loads(out.read_text(encoding="utf-8"))
    record = from_file(out)
    if peak_bytes() is not None:
        assert record.ram_peak_mb.source == "measured" and record.ram_peak_mb.value
        assert trajectory["process_ram"]["peak_mb"] == record.ram_peak_mb.value
    extra = json.loads(atif.read_text(encoding="utf-8"))["final_metrics"]["extra"]["harnassllm"]
    assert extra["process_ram_peak_mb"] == record.ram_peak_mb.value
    assert extra["context_compressions"] == [] and extra["agents"] == []
    assert set(extra["verification"]) == {"passed", "failed", "skipped", "unavailable", "unverified", "source"}
    assert "paid_equivalent" not in extra  # nothing that was not asked for

    capsys.readouterr()
    priced = cli._build_parser().parse_args(["analytics", str(out), "--csv", "--paid-price", "1,10"])
    assert await cli._cmd_analytics(priced, cfg) == 0
    lines = {row[0]: row for row in csv.reader(io.StringIO(capsys.readouterr().out))}
    # 2 200 read at 1, 210 written at 10, for a million
    assert lines["paid_equivalent_USD"][1:3] == [str(round((2_200 * 1 + 210 * 10) / 1e6, 6)), "estimated"]
    wrong = cli._build_parser().parse_args(["analytics", str(out), "--paid-price", "cheap"])
    assert await cli._cmd_analytics(wrong, cfg) == 1
    assert "--paid-price" in capsys.readouterr().err


def test_counts_made_in_another_way_are_not_comparable(tmp_path: Path) -> None:
    """0.9.3 kept 400 unread tokens where 0.9.4 keeps the whole 1,000, which made 0.9.4 look 2.5 times as expensive."""
    told = _answer(ReportedUsage(prompt_tokens=1_000, cached_tokens=600, completion_tokens=200, reasoning_tokens=150))
    new = analyse(_session(tmp_path), _stored(ASK, told))
    old = analyse(_session(tmp_path), _stored(ASK, _answer(read_tokens=400, written_tokens=200, estimated=True)))
    both = compare(old, new)
    assert not both.equivalent and any("input_tokens: not comparable" in w for w in both.warnings)
    change = {d.metric: d.change for d in both.differences}
    assert [change[name] for name in ("input_tokens", "cached_input_tokens", "new_input_tokens", "output_tokens", "cache_hit_rate")] == [None] * 5
    guessed = compare(analyse(_session(tmp_path), _stored(ASK, _answer(prompt_estimate=900, written_tokens=200))), new)
    assert not guessed.equivalent and any("one side is estimated" in w for w in guessed.warnings)
    silent = analyse(_session(tmp_path), _stored(ASK, _answer(ReportedUsage(prompt_tokens=1_000, cached_tokens=600, completion_tokens=50))))
    assert compare(silent, new).equivalent  # it did not think, which is no other way to count


async def test_a_run_with_another_effort_is_noticed_in_the_saved_chat(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    exports = []
    for effort in ("low", "high"):
        ws, cfg = tmp_path / effort, HarnessConfig(workspace_root=tmp_path / effort, global_config_dir=tmp_path / f"cfg-{effort}")
        ws.mkdir()
        args = ["run", "--workspace", str(ws), "--prompt", "Create hello.txt.", "--full-access", "--benchmark-mode", "--no-graph"]
        args += ["--model", "demo-model", "--base-url", "http://127.0.0.1:8000/v1", "--effort", effort]
        with patch("harnass.cli.create_provider_adapter", return_value=_Thinker()):
            assert await cli._cmd_run(cli._build_parser().parse_args(args), cfg) == 0
        store = SessionStore(cfg.global_config_dir / "sessions.db")
        await store.initialize()
        record = await build_analytics(store, (await store.list_sessions())[0])
        await store.close()
        exports.append(tmp_path / f"{effort}.json")
        exports[-1].write_text(record.model_dump_json(), encoding="utf-8")
    capsys.readouterr()
    command = cli._build_parser().parse_args(["analytics", str(exports[0]), "--compare", str(exports[1]), "--strict"])
    assert await cli._cmd_analytics(command, cfg) == 1
    assert "efforts low and high" in capsys.readouterr().err


async def test_the_effort_the_app_chose_is_kept_with_the_answer(tmp_path: Path) -> None:
    async with JobServer(tmp_path, verify_after_edit=False) as server:
        chat = await server.new_session(active_model_id="gpt-oss-20b", reasoning_level="auto")
        server.model.script += ["Hello."]
        told = events(await server.http.post(f"/sessions/{chat}/chat", json={"message": "Hello"}))
        sent = next(data["reasoning_level"] for kind, data in told if kind == "telemetry")
        record = (await server.http.get(f"/sessions/{chat}/analytics")).json()
    assert sent not in ("", "auto") and record["reasoning"]["efforts"] == [sent]


def test_the_efforts_of_all_answers_are_compared(tmp_path: Path) -> None:
    def run(*efforts: str | None) -> SessionAnalytics:
        usage = ReportedUsage(prompt_tokens=100, completion_tokens=10)
        return analyse(_session(tmp_path), _stored(ASK, *(_answer(usage, effort=effort) for effort in efforts)))

    assert compare(run("low", "high"), run("high", "low")).equivalent
    assert any("efforts high low and high" in w for w in compare(run("low", "high"), run("high")).warnings)
    assert any("efforts not known and high" in w for w in compare(run(None), run("high")).warnings)
    assert compare(run(None), run(None)).equivalent
    log = AtifLog(tmp_path / "a.json", task="t", model="m", effort="auto")
    for effort in ("low", "high"):  # each reply says the one it was asked with
        log.see("telemetry", {"prompt_tokens": 1, "completion_tokens": 1, "timing": {"effort": effort}})
    assert [s.get("reasoning_effort") for s in log.document()["steps"]] == [None, "low", "high"]


def test_an_effort_that_was_never_sent_is_not_compared(tmp_path: Path) -> None:
    """With `--think --effort high`, 0.9.3 sent only that the model shall think, and wrote "high" into its file."""
    usage = ReportedUsage(prompt_tokens=100, completion_tokens=10)
    run = {"schema_version": "ATIF-v1.8", "steps": [{"reasoning_effort": "high", "metrics": {"prompt_tokens": 100, "completion_tokens": 10}}]}
    for mode, model, sent in (("think", "qwen3-8b", None), ("fast", "qwen3-8b", "high")):
        session = _session(tmp_path, provider=ProviderType.OPENAI_COMPAT, reasoning_mode=mode, active_model_id=model)
        sent = sent or ModelDialectRegistry.resolve_reasoning_level(model, ReasoningMode.THINK)
        old = add_run(analyse(session, _stored(ASK, _answer(read_tokens=40, written_tokens=10))), run)
        new = analyse(session, _stored(ASK, _answer(usage, effort=sent)))
        assert old.reasoning.efforts == [sent] and compare(old, new).equivalent, compare(old, new).warnings


async def test_the_files_of_a_run_give_0_9_3_the_same_count(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The same traffic, once as 0.9.3 left it and once as 0.9.4 does. The comparison must not see a difference."""
    ws, cfg = tmp_path / "repo", HarnessConfig(workspace_root=tmp_path / "repo", global_config_dir=tmp_path / "cfg")
    ws.mkdir()
    out, atif = tmp_path / "trajectory.json", tmp_path / "run.atif.json"
    args = cli._build_parser().parse_args(
        [
            "run", "--workspace", str(ws), "--prompt", "Create hello.txt with 'done'.", "--full-access", "--benchmark-mode",
            "--no-graph", "--model", "demo-model", "--base-url", "http://127.0.0.1:8000/v1",
            "--trajectory-out", str(out), "--atif", str(atif),
        ]
    )  # fmt: skip
    with patch("harnass.cli.create_provider_adapter", return_value=_Thinker()):
        assert await cli._cmd_run(args, cfg) == 0
    run = json.loads(out.read_text(encoding="utf-8"))
    chat = run["analytics"]["session_id"]
    new = tmp_path / "new.json"
    new.write_text(json.dumps(run["analytics"]), encoding="utf-8")
    # 0.9.3 wrote the same files without the record, and kept only the unread tokens in the chat
    old_run = tmp_path / "old_trajectory.json"
    old_run.write_text(json.dumps({k: v for k, v in run.items() if k not in ("analytics", "process_ram")}), encoding="utf-8")
    with sqlite3.connect(cfg.global_config_dir / "sessions.db") as db:
        for row, timing in db.execute("SELECT id, timing_json FROM messages WHERE timing_json IS NOT NULL").fetchall():
            kept = {k: v for k, v in json.loads(timing).items() if k in ("read_tokens", "written_tokens", "estimated")}
            db.execute("UPDATE messages SET timing_json = ? WHERE id = ?", (json.dumps(kept), row))
    db.close()

    async def against_new(*command: str) -> tuple[int, dict[str, Any]]:
        capsys.readouterr()
        parsed = cli._build_parser().parse_args(["analytics", *command, "--compare", str(new), "--strict"])
        code = await cli._cmd_analytics(parsed, cfg)
        return code, json.loads(capsys.readouterr().out)

    code, alone = await against_new(chat)
    assert code == 1 and not alone["equivalent"]
    for files in (["--run", str(atif), "--run", str(old_run)], ["--run", str(old_run)]):
        code, both = await against_new(chat, *files)
        # Only the ATIF file says that no effort was asked for
        assert (code, both["equivalent"]) == ((0, True) if str(atif) in files else (1, False)), both["warnings"]
        change = {d["metric"]: (d["a"], d["b"], d["change"]) for d in both["differences"]}
        assert change["input_tokens"] == (2_200, 2_200, 0) and change["output_tokens"] == (210, 210, 0)
        assert change["new_input_tokens"][2] == 0 and change["cached_input_tokens"] == (900, 900, 0) and change["reasoning_tokens"] == (150, 150, 0)
    # The file of the run alone is a record too
    from_run = from_file(old_run)
    assert (from_run.input_tokens.value, from_run.input_tokens.source, from_run.model_id) == (2_200, "counted", "demo-model")
    assert from_run.task_sha256 == run["analytics"]["task_sha256"] and from_run.tool_calls.value == 1

    wrong = cli._build_parser().parse_args(["analytics", chat, "--run", str(tmp_path / "nothing.json")])
    assert await cli._cmd_analytics(wrong, cfg) == 1 and "nothing.json" in capsys.readouterr().err


def test_a_run_of_0_9_3_brings_its_test_results_and_leaves_out_the_helper(tmp_path: Path) -> None:
    run = {
        "model": "m", "provider": "lmstudio", "prompt": "Add a function.", "prompt_tokens": 5_000, "cached_tokens": 800,
        "completion_tokens": 700, "thinking_tokens": 90, "explore_calls": 2, "explore_prompt_tokens": 3_000,
        "explore_completion_tokens": 200, "steps": 2,
        "events": [
            {"type": "tool_result", "ok": False}, {"type": "test_check", "good": False, "outcome": "failed"},
            {"type": "test_check", "good": True, "for_user": "The page works."}, {"type": "test_check", "good": True, "outcome": "passed"},
        ],
    }  # fmt: skip
    path = tmp_path / "trajectory.json"
    path.write_text(json.dumps(run), encoding="utf-8")
    record = from_file(path)
    assert (record.input_tokens.value, record.output_tokens.value) == (2_000, 500)
    assert (record.cached_input_tokens.value, record.reasoning_tokens.value) == (None, None)  # not known apart from the helper's
    assert (record.tests.final, record.verification.failed, record.verification.passed) == ("passed", 1, 1)
    assert record.failed_tool_calls.value == 1
    path.write_text('{"prompt": 1}', encoding="utf-8")
    with pytest.raises(ValueError, match="no analytics record"):
        from_file(path)


def test_atif_keeps_the_new_numbers_apart_from_its_own(tmp_path: Path) -> None:
    log = AtifLog(tmp_path / "a.json", task="t", model="m")
    chunks = [_chunk(1, **{"kind": "fast_compress", "tokens_before": 9_000, "tokens_after": 3_000, "automatic": True})]
    record = analyse(_session(tmp_path), _stored(ASK, _answer(ReportedUsage(prompt_tokens=100, completion_tokens=10))), chunks=chunks)
    log.add_analytics(price_as_paid(record, ModelPrice(read=1.0, write=2.0)))
    document = log.document()
    extra = document["final_metrics"]["extra"]["harnassllm"]
    assert extra["compressions_by_kind"]["fast_compress"] == 1
    assert extra["context_compressions"][0]["tokens_before"] == 9_000
    assert extra["paid_equivalent"]["source"] == "estimated"
    assert "total_prompt_tokens" in document["final_metrics"] and "input_tokens" not in extra  # tokens only once
    assert "harnassllm" not in AtifLog(tmp_path / "b.json", task="t", model="m").document()["final_metrics"]["extra"]
