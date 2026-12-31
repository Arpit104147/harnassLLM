"""What a chat used and cost, put together from what the app keeps about it, for exports and benchmarks.

Every number says where it comes from: the server said it (`provider`), the app counted it from what it
saved (`counted`), measured it with a clock or on disk (`measured`), or guessed it (`estimated`). A number
made of both is `mixed`. Thinking tokens are part of the written tokens, as servers count them, and are
never added to them a second time. Nothing here is worked out from the number of lines of code.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
import csv
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from harnass.config import ProviderType, ReasoningMode
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.tool_schemas import EDIT_TOOLS
from harnass.models import (
    AGENTS_RESULT,
    JOB_GOAL,
    JOB_TASK,
    ArchiveChunkRecord,
    ChatMessage,
    ModelPrice,
    SessionInfo,
    StepRecord,
    StoredMessage,
    SummaryUse,
)
from harnass.runtime.ram_use import RamUse
from harnass.storage import SessionStore

SCHEMA = "harnassllm-analytics-1"

Source = Literal["provider", "counted", "measured", "estimated", "mixed", "unknown", "not_applicable"]
TestOutcome = Literal["passed", "failed", "failed_before", "not_checked", "not_run"]

#: Models that run on this computer cost nothing at a service
_LOCAL = frozenset({ProviderType.LM_STUDIO, ProviderType.UNSLOTH_STUDIO, ProviderType.LLAMA_CPP})
_APP_ANSWERS = frozenset({"stream_stopped", AGENTS_RESULT})  # written by the app, without asking the model
_REPAIRS = frozenset({"test_check", "job_check"})  # the app gave the model a failure to fix
_REVIEWS = frozenset({"verify_edit", "craft_review"})  # the app asked the model to look at its work again
_NOT_TOOLS = frozenset({"generation", "provider_stream"})  # steps that are not tool calls
_WITH_QUALITY = frozenset({"passed", "failed", "failed_before"})
#: How the context was shortened. A record without the kind, as older chats have it, is "unknown"
COMPRESSION_KINDS = ("archive", "fast_compress", "smart_compress")
_SHORTENED = frozenset({"rollover", *COMPRESSION_KINDS})  # archive records that each stand for one shortening
#: What the checks after the work said, in five words. `failed_before` counts as failed, `not_checked` as unverified
VERIFICATION_OUTCOMES = ("passed", "failed", "skipped", "unavailable", "unverified")
_AS_VERIFICATION = {"failed_before": "failed", "not_checked": "unverified", "not_run": "unverified"}
#: How a run of the tests ended says more than "not checked". What did not start or did not end gave no result
_ENDED_AS = {"skipped": "skipped", "could_not_start": "unavailable", "timed_out": "unavailable"}
_FROM_OTHERS = ("new_input_tokens", "cache_hit_rate")  # worked out from the counts of what was read and cached
_TASK_STARTS = frozenset({None, JOB_GOAL, JOB_TASK})  # a message of the user, or a new task of a long job


class Figure(BaseModel):
    """One number and where it comes from. `value` is None when nothing is known."""

    value: int | float | None = None
    source: Source = "unknown"
    note: str = ""


class ReasoningSettings(BaseModel):
    """How much the model was asked to think, as the chat is set now."""

    mode: str = ""
    level: str = ""
    preserve_thinking: bool = False
    effort: str = ""  # `--effort` of a headless run, sent as reasoning_effort
    # Every effort that went along with a question. Empty text: nothing was said. Empty list: not known, as in older chats
    efforts: list[str] = Field(default_factory=list)


class TestResults(BaseModel):
    """What the project's tests said, as the app ran them after the work."""

    final: TestOutcome = "not_run"
    runs: dict[str, int] = Field(default_factory=dict)
    source: Source = "counted"
    note: str = ""


class FileChanges(BaseModel):
    """The files that the model's edits created or changed, and how large they are now."""

    created: list[str] = Field(default_factory=list)
    modified: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)  # changed, and no longer there
    lines: Figure = Field(default_factory=Figure)
    bytes: Figure = Field(default_factory=Figure)


class CostFigure(BaseModel):
    """What the chat cost at services on the internet, by currency and without taxes."""

    amounts: dict[str, float] = Field(default_factory=dict)
    source: Source = "unknown"
    note: str = ""
    service_requests: int = 0  # every request the adapter counted, with the app's own small jobs
    estimated_requests: int = 0  # of them, those whose tokens the app had to guess
    free_requests: int = 0  # of them, those to a model the service lists at no price


class CompressionEvent(BaseModel):
    """One time the context was shortened. None or "unknown" where an older chat did not keep it."""

    kind: str = "unknown"  # archive, fast_compress, smart_compress or unknown
    tokens_before: int | None = None
    tokens_after: int | None = None
    automatic: bool | None = None
    chunk: str = ""
    at: str = ""


class Compressions(BaseModel):
    """Every shortening of the context, with its kind and the size before and after."""

    events: list[CompressionEvent] = Field(default_factory=list)
    by_kind: dict[str, int] = Field(default_factory=dict)
    automatic: int = 0
    manual: int = 0
    trigger_unknown: int = 0
    tokens_before: Figure = Field(default_factory=Figure)  # added up over the shortenings that kept both sizes
    tokens_after: Figure = Field(default_factory=Figure)
    # What the model took to write the summaries. Apart from the numbers of the answers, which do not hold it
    summary_requests: Figure = Field(default_factory=Figure)
    summary_input_tokens: Figure = Field(default_factory=Figure)
    summary_output_tokens: Figure = Field(default_factory=Figure)
    summary_time_ms: Figure = Field(default_factory=Figure)


class Verification(BaseModel):
    """What every check of the work said, in five words."""

    passed: int = 0
    failed: int = 0
    skipped: int = 0
    unavailable: int = 0
    unverified: int = 0
    source: Source = "unknown"
    note: str = ""


class AgentUse(BaseModel):
    """What one role of Multi-Agent Mode used. A part of the chat's numbers, never added to them again."""

    role: str
    requests: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    cost: dict[str, float] = Field(default_factory=dict)
    source: Source = "provider"


class SessionAnalytics(BaseModel):
    """What one chat used, and what came of it."""

    schema_version: str = SCHEMA
    session_id: str
    title: str = ""
    provider: str = ""
    model_id: str = ""
    models_used: list[str] = Field(default_factory=list)  # every model that answered
    service_models: list[str] = Field(default_factory=list)  # as the services bill them
    reasoning: ReasoningSettings = Field(default_factory=ReasoningSettings)
    task_sha256: str = ""  # of the first request, to tell whether two runs had the same task
    started_at: str = ""
    ended_at: str = ""
    input_tokens: Figure = Field(default_factory=Figure)
    output_tokens: Figure = Field(default_factory=Figure)  # with the thinking
    cached_input_tokens: Figure = Field(default_factory=Figure)
    new_input_tokens: Figure = Field(default_factory=Figure)  # input_tokens without the cached ones
    reasoning_tokens: Figure = Field(default_factory=Figure)  # part of output_tokens
    cache_hit_rate: Figure = Field(default_factory=Figure)
    api_requests: Figure = Field(default_factory=Figure)
    tool_calls: Figure = Field(default_factory=Figure)
    failed_tool_calls: Figure = Field(default_factory=Figure)
    model_time_ms: Figure = Field(default_factory=Figure)
    wall_time_ms: Figure = Field(default_factory=Figure)
    context_compressions: Figure = Field(default_factory=Figure)
    repair_requests: Figure = Field(default_factory=Figure)
    review_requests: Figure = Field(default_factory=Figure)
    tests: TestResults = Field(default_factory=TestResults)
    files: FileChanges = Field(default_factory=FileChanges)
    cost: CostFigure = Field(default_factory=CostFigure)  # what the services really charged
    # 0.9.4: the size of the context around each shortening, repairs, checks, memory and agents
    compressions: Compressions = Field(default_factory=Compressions)
    correction_rounds: Figure = Field(default_factory=Figure)
    most_correction_rounds: Figure = Field(default_factory=Figure)  # in one message or task
    verification: Verification = Field(default_factory=Verification)
    ram_peak_mb: Figure = Field(default_factory=Figure)
    ram_average_mb: Figure = Field(default_factory=Figure)
    agents: list[AgentUse] = Field(default_factory=list)  # empty without Multi-Agent Mode
    # What the same tokens would cost at a paid price. Never charged, and never part of `cost`
    paid_equivalent: CostFigure = Field(default_factory=CostFigure)
    notes: list[str] = Field(default_factory=list)


class Difference(BaseModel):
    """One number of two records side by side. `change` is b minus a, where both are numbers."""

    metric: str
    a: int | float | str | None = None
    a_source: str = ""
    b: int | float | str | None = None
    b_source: str = ""
    change: float | None = None


class QualityAndCost(BaseModel):
    """What the tests said about one side, next to what it cost."""

    session_id: str
    tests: TestOutcome
    cost: dict[str, float] = Field(default_factory=dict)
    cost_source: Source = "unknown"


class Comparison(BaseModel):
    """Two records side by side. Only an equivalent pair says something about the models alone."""

    a: SessionAnalytics
    b: SessionAnalytics
    equivalent: bool
    warnings: list[str] = Field(default_factory=list)
    differences: list[Difference] = Field(default_factory=list)
    # Only when both have test results for the same task, and both costs are known
    quality_and_cost: list[QualityAndCost] | None = None
    quality_note: str = ""


class _Tally:
    """Adds up one number over the answers, apart from where it was told and where it was guessed."""

    def __init__(self) -> None:
        self.told = self.guessed = 0
        self.told_n = self.guessed_n = 0

    def add(self, value: int | None, *, told: bool) -> None:
        if value is None:
            return
        if told:
            self.told, self.told_n = self.told + value, self.told_n + 1
        else:
            self.guessed, self.guessed_n = self.guessed + value, self.guessed_n + 1

    def figure(self, guess_note: str = "") -> Figure:
        if not self.told_n and not self.guessed_n:
            return Figure()
        value = self.told + self.guessed
        if not self.guessed_n:
            return Figure(value=value, source="provider")
        if not self.told_n:
            return Figure(value=value, source="estimated", note=guess_note)
        note = f"{self.told_n} of {self.told_n + self.guessed_n} answers as the server said, the rest estimated."
        return Figure(value=value, source="mixed", note=f"{note} {guess_note}".strip())


def _is_model_answer(message: ChatMessage) -> bool:
    """Whether a request went to the model for this message, also when it broke off."""
    if message.role != "assistant" or message.name in _APP_ANSWERS:
        return False
    return message.name != "stream_aborted" or message.timing is not None


def _task_digest(messages: list[StoredMessage]) -> str:
    first = next(
        (m.message for m in messages if m.message.role == "user" and m.message.name in (None, JOB_GOAL)), None
    )
    return hashlib.sha256(first.content.strip().encode("utf-8")).hexdigest() if first else ""


def _span_ms(messages: list[StoredMessage]) -> Figure:
    times = []
    for m in messages:
        try:
            times.append(datetime.fromisoformat(m.message.created_at))
        except ValueError:
            continue
    if len(times) < 2:
        return Figure()
    span = (max(times) - min(times)).total_seconds() * 1000
    return Figure(value=round(span), source="measured", note="From the first to the last saved message, to the second.")


def _tokens(record: SessionAnalytics, answers: list[ChatMessage]) -> None:
    """Add up what the answers read and wrote, as the server told it where it did."""
    read, cached, written, thought = _Tally(), _Tally(), _Tally(), _Tally()
    rate_read = rate_cached = part_only = split = 0
    model_ms, timed = 0.0, 0
    for message in answers:
        timing = message.timing
        usage = timing.usage if timing else None
        if usage and usage.prompt_tokens is not None:
            read.add(usage.prompt_tokens, told=True)
            if usage.cached_tokens is not None:
                rate_read, rate_cached = rate_read + usage.prompt_tokens, rate_cached + usage.cached_tokens
                split += 1
        elif timing is not None and timing.prompt_estimate is not None:
            read.add(timing.prompt_estimate, told=False)
        elif timing is not None:
            part_only += 1  # `read_tokens` is only what was not in the cache, and no part of the same sum
        if usage and usage.cached_tokens is not None:
            cached.add(usage.cached_tokens, told=True)
        if usage and usage.completion_tokens is not None:
            written.add(usage.completion_tokens, told=True)
        elif timing is not None:
            written.add(timing.written_tokens, told=not timing.estimated)
        if usage and usage.reasoning_tokens is not None:
            thought.add(usage.reasoning_tokens, told=True)
        elif message.thinking.strip() and message.thinking_tokens:
            thought.add(message.thinking_tokens, told=False)
        if timing is not None and (timing.first_token_ms is not None or timing.write_ms is not None):
            model_ms += (timing.first_token_ms or 0) + (timing.write_ms or 0)
            timed += 1
    record.input_tokens = read.figure("Counted by the app itself.")
    if part_only:
        note = f"{part_only} of {len(answers)} answers are from before 0.9.4, which kept only what was not in the cache."
        record.input_tokens = Figure(note=f"{note} The files of a headless run have the whole count, see `--run`.")
    record.output_tokens = written.figure("Counted from the length of the text.")
    record.output_tokens.note = f"{record.output_tokens.note} Includes the thinking.".strip()
    record.cached_input_tokens = cached.figure()
    if record.cached_input_tokens.source == "unknown" and answers:
        record.cached_input_tokens.note = "The server did not say what it still remembered."
    if split and record.input_tokens.value is not None:
        all_told = split == len(answers)
        rest = f"For {len(answers) - split} of {len(answers)} answers the server did not say the split, so all of it counts as new."
        record.new_input_tokens = Figure(
            value=record.input_tokens.value - rate_cached,
            source=record.input_tokens.source if all_told else "mixed",
            note="" if all_told else rest,
        )
    record.reasoning_tokens = thought.figure("Counted from the length of the thinking.")
    if record.reasoning_tokens.value is not None:
        record.reasoning_tokens.note = f"{record.reasoning_tokens.note} Part of output_tokens, not added to it.".strip()
    if rate_read:
        record.cache_hit_rate = Figure(
            value=round(rate_cached / rate_read, 4),
            source="provider",
            note="Cached input tokens divided by input tokens, over the answers where the server said both.",
        )
    if timed:
        record.model_time_ms = Figure(
            value=round(model_ms), source="measured", note=f"Waiting for and writing {timed} answers. Tools not included."
        )


def _tools(record: SessionAnalytics, steps: list[StepRecord]) -> None:
    calls = [s for s in steps if s.action not in _NOT_TOOLS]
    record.tool_calls = Figure(value=len(calls), source="counted")
    failed = sum(s.status in ("ERROR", "BLOCKED") for s in calls)
    record.failed_tool_calls = Figure(value=failed, source="counted", note="Failed or not allowed.")


def _tests(checks: list[dict[str, Any]]) -> TestResults:
    if not checks:
        return TestResults(note="No test run was recorded. Older chats do not keep test results.")
    runs: dict[str, int] = {}
    for check in checks:
        runs[check["outcome"]] = runs.get(check["outcome"], 0) + 1
    final = checks[-1]["outcome"]
    return TestResults(final=final if final in _WITH_QUALITY else "not_checked", runs=runs)


def _said(chunk: ArchiveChunkRecord, name: str) -> Any:
    """A fact of an older shortening, from the record's metadata or a field of its own. None when it was not kept."""
    nested = chunk.metadata.get("compression")
    if isinstance(nested, dict) and name in nested:
        return nested[name]
    if name in chunk.metadata:
        return chunk.metadata[name]
    if name == "kind":  # the record's own kind says only that it was put away, unless it names the shortening
        return chunk.kind if chunk.kind in COMPRESSION_KINDS else None
    return getattr(chunk, name, None)


def _size(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _event(kind: Any, before: Any, after: Any, automatic: Any, chunk: str, at: str) -> CompressionEvent:
    return CompressionEvent(
        kind=kind if kind in COMPRESSION_KINDS else "unknown",
        tokens_before=_size(before),
        tokens_after=_size(after),
        automatic=automatic if isinstance(automatic, bool) else None,
        chunk=chunk,
        at=at,
    )


def _compressions(chunks: list[ArchiveChunkRecord], shortenings: list[dict[str, Any]]) -> Compressions:
    """Read every shortening from its own record, and older ones from the archive, which kept neither kind nor sizes."""
    found = Compressions(by_kind=dict.fromkeys((*COMPRESSION_KINDS, "unknown"), 0))
    events = [
        _event(row["kind"], row["tokens_before"], row["tokens_after"], row["automatic"], row["chunk_name"], row["created_at"])
        for row in shortenings
    ]
    counted = {event.chunk for event in events}
    for chunk in chunks:
        # An archive record of a long message counts when it says that it stands for a shortening
        if chunk.chunk_name not in counted and (chunk.kind in _SHORTENED or "compression" in chunk.metadata):
            facts = (_said(chunk, name) for name in ("kind", "tokens_before", "tokens_after", "automatic"))
            events.append(_event(*facts, chunk.chunk_name, chunk.created_at))
    before = after = sized = 0
    for event in sorted(events, key=lambda e: e.at):
        found.events.append(event)
        found.by_kind[event.kind] += 1
        if event.automatic is None:
            found.trigger_unknown += 1
        elif event.automatic:
            found.automatic += 1
        else:
            found.manual += 1
        if event.tokens_before is not None and event.tokens_after is not None:
            before, after, sized = before + event.tokens_before, after + event.tokens_after, sized + 1
    if sized:
        note = f"The app's own count of the context, added up over {sized} of {len(found.events)} shortenings."
        found.tokens_before = Figure(value=before, source="estimated", note=note)
        found.tokens_after = Figure(value=after, source="estimated", note=note)
    elif found.events:
        note = "Not kept for these shortenings. Chats from before 0.9.4 do not keep it."
        found.tokens_before, found.tokens_after = Figure(note=note), Figure(note=note)
    _summaries(found, [row["summary_use"] for row in shortenings if row.get("summary_use")])
    return found


def _summaries(found: Compressions, uses: list[SummaryUse]) -> None:
    """Add up what the model took for the summaries of Smart Compress, also for those that did not work out."""
    note = "For shortening the chat. Not in the numbers of the answers; at a service, the price is in the cost."
    found.summary_requests = Figure(value=len(uses), source="counted", note=note)
    if uses:
        read, written = _Tally(), _Tally()
        for use in uses:
            read.add(use.read_tokens, told=not use.estimated)
            written.add(use.written_tokens, told=not use.estimated)
        found.summary_input_tokens, found.summary_output_tokens = read.figure(), written.figure()
        for figure in (found.summary_input_tokens, found.summary_output_tokens):
            figure.note = f"{figure.note} {note}".strip()
        found.summary_time_ms = Figure(value=round(sum(use.ms for use in uses)), source="measured", note=note)


def _corrections(messages: list[StoredMessage]) -> tuple[Figure, Figure]:
    """Count the repairs the model worked on, and the most of them in one message or task."""
    rounds = most = current = 0
    pending = False  # a repair was asked, and the model has not answered it yet
    for m in messages:
        message = m.message
        if message.role == "user" and message.name in _REPAIRS:
            pending = True
        elif message.role == "user" and message.name in _TASK_STARTS:
            current = 0
        elif pending and _is_model_answer(message):
            pending = False
            rounds, current = rounds + 1, current + 1
            most = max(most, current)
    note = "The app gave the model a failure, and the model worked on it."
    return (
        Figure(value=rounds, source="counted", note=note),
        Figure(value=most, source="counted", note="The most repairs in one message or task of a long job."),
    )


def _verification(checks: list[dict[str, Any]]) -> Verification:
    if not checks:
        return Verification(note="No check was recorded. Older chats do not keep their checks.")
    found = Verification(source="counted", note="From every test run after the work. failed_before counts as failed.")
    for check in checks:
        outcome = str(check.get("outcome") or "")
        if outcome == "not_checked":
            outcome = _ENDED_AS.get(str(check.get("status") or ""), outcome)
        outcome = _AS_VERIFICATION.get(outcome, outcome)
        name = outcome if outcome in VERIFICATION_OUTCOMES else "unverified"
        setattr(found, name, getattr(found, name) + 1)
    return found


def _ram(use: RamUse | None, answers: Sequence[ChatMessage] = ()) -> tuple[Figure, Figure]:
    """What a headless run measured the whole time, or else what the app saw after each answer."""
    seen = [a.timing.ram_mb for a in answers if a.timing is not None and a.timing.ram_mb is not None]
    if use is None and seen:
        use = RamUse(
            peak_mb=max(seen), average_mb=round(sum(seen) / len(seen), 1), samples=len(seen),
            note="The app's own process only, not the model server, as it was after each answer.",
        )
    if use is None:
        note = "Not measured. Chats from before 0.9.4 do not keep it, and not every system says it."
        return Figure(note=note), Figure(note=note)
    peak = Figure(value=use.peak_mb, source="measured" if use.peak_mb is not None else "unknown", note=use.note)
    average = Figure(value=use.average_mb, source="measured" if use.average_mb is not None else "unknown", note=use.note)
    if use.average_mb is not None:
        average.note = f"{use.note} Looked at {use.samples} times.".strip()
    return peak, average


def _agents(rows: list[dict[str, Any]]) -> list[AgentUse]:
    """What each role of Multi-Agent Mode used, from the usage records that name the role. Empty without it."""
    found: dict[str, AgentUse] = {}
    for row in rows:
        role = str(row.get("role") or "").strip()
        if not role:
            continue
        use = found.setdefault(role, AgentUse(role=role))
        use.requests += int(row.get("requests") or 0)
        use.input_tokens += int(row.get("read_tokens") or 0)
        use.cached_input_tokens += int(row.get("cached_tokens") or 0)
        use.output_tokens += int(row.get("written_tokens") or 0)
        if currency := str(row.get("currency") or ""):
            use.cost[currency] = round(use.cost.get(currency, 0.0) + float(row.get("cost") or 0.0), 6)
        if int(row.get("estimated_requests") or 0):
            use.source = "mixed"
    return sorted(found.values(), key=lambda a: a.role)


def price_as_paid(record: SessionAnalytics, price: ModelPrice) -> SessionAnalytics:
    """Work out what the tokens of the record would cost at a paid price, as `paid_equivalent`.

    Nobody was charged this. The real charge stays in `cost`, apart from it, also for a free model.
    """
    read, written = record.input_tokens.value, record.output_tokens.value
    if read is None or written is None:
        record.paid_equivalent = CostFigure(note="The tokens of the chat are not known.")
        return record
    cached = record.cached_input_tokens.value or 0
    amount = price.cost(int(read), int(min(cached, read)), int(written))  # the thinking is in `written` already
    record.paid_equivalent = CostFigure(
        amounts={price.currency: round(amount, 6)},
        source="estimated",
        note=f"What the model's answers would cost at {price.read:g} for reading, {price.write:g} for writing"
        f" a million tokens ({price.currency}). Never charged; the app's own small requests are not included.",
    )
    return record


def _relative(raw: str, root: Path) -> str:
    path = Path(raw)
    if path.is_absolute():
        try:
            return path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return path.as_posix()
    return path.as_posix().removeprefix("./")


def _changed(diff: str) -> bool:
    lines = diff.splitlines()
    return any(ln.startswith(("+", "-")) and not ln.startswith(("+++", "---")) for ln in lines)


def _files(messages: list[StoredMessage], root: Path | None, folders: dict[str, Path] | None = None) -> FileChanges:
    """Read which files the edits created or changed. Files that commands wrote are not known here.

    `folders` are those of the agents by their session, because one can work in a copy of the project.
    """
    calls = {tc.id: tc for m in messages for tc in m.message.tool_calls}
    created: dict[str, None] = {}
    modified: dict[str, None] = {}
    for m in messages:
        message = m.message
        if message.role != "tool" or message.name not in EDIT_TOOLS or not _changed(message.diff):
            continue
        call = calls.get(message.tool_call_id or "")
        raw = str(call.argument("path", "file_path") or "").strip() if call else ""
        if not raw or root is None:
            continue
        name = _relative(raw, (folders or {}).get(m.session_id, root))
        if "--- /dev/null" in message.diff.splitlines() and name not in modified:
            created[name] = None
        elif name not in created:
            modified[name] = None
    changes = FileChanges(created=list(created), modified=list(modified))
    if root is None or not (created or modified):
        return changes
    lines = size = 0
    for name in [*created, *modified]:
        path = root / name
        if not path.is_file():
            changes.missing.append(name)
            continue
        data = path.read_bytes()
        size += len(data)
        lines += data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
    note = "Of the changed files as they are on disk now."
    changes.lines = Figure(value=lines, source="measured", note=note)
    changes.bytes = Figure(value=size, source="measured", note=note)
    return changes


def _cost(record: SessionAnalytics, session: SessionInfo, rows: list[dict[str, Any]]) -> CostFigure:
    if not rows:
        if session.provider in _LOCAL:
            return CostFigure(source="not_applicable", note="The model runs on this computer. No service charged for it.")
        return CostFigure(note="No request to a service was counted for this chat.")
    cost = CostFigure(
        service_requests=sum(int(r["requests"]) for r in rows),
        estimated_requests=sum(int(r["estimated_requests"] or 0) for r in rows),
    )
    record.service_models = sorted({str(r["model_id"]) for r in rows})
    for row in rows:
        if row["currency"]:
            cost.amounts[row["currency"]] = round(cost.amounts.get(row["currency"], 0.0) + float(row["cost"]), 6)
            if not float(row["cost"]) and int(row.get("read_tokens") or 0) + int(row.get("written_tokens") or 0):
                cost.free_requests += int(row["requests"])
    unpriced = any(not r["currency"] for r in rows)
    if unpriced and not cost.amounts:
        cost.note = "The service does not publish its prices in a way the app can read."
        return cost
    cost.source = "estimated" if cost.estimated_requests or unpriced else "provider"
    notes = ["From the service's own token counts and its published prices, without taxes."]
    if cost.estimated_requests:
        notes.append(f"For {cost.estimated_requests} stopped requests the app guessed the tokens.")
    if unpriced:
        notes.append("A part went to a service without published prices, so the cost is higher.")
    if cost.free_requests:
        notes.append(f"{cost.free_requests} requests went to a model listed at no price, and were charged nothing.")
    cost.note = " ".join(notes)
    return cost


def analyse(
    session: SessionInfo,
    messages: list[StoredMessage],
    *,
    steps: Sequence[StepRecord] = (),
    chunks: Sequence[ArchiveChunkRecord] = (),
    shortenings: Sequence[dict[str, Any]] = (),
    checks: Sequence[dict[str, Any]] = (),
    cloud_rows: Sequence[dict[str, Any]] = (),
    agent_rows: Sequence[dict[str, Any]] = (),
    agent_messages: Sequence[StoredMessage] = (),
    agent_folders: dict[str, Path] | None = None,
    ram: RamUse | None = None,
    reasoning_effort: str = "",
) -> SessionAnalytics:
    """Put the record together from what the store keeps. It reads the changed files on disk, nothing else.

    `agent_rows` are usage records that name a role of Multi-Agent Mode; they are a part of `cloud_rows` and only
    split them up. `agent_messages` are what the agents said in sessions of their own, and count as work of the chat.
    `ram` is what a headless run measured of its own process.
    """
    task = _task_digest(messages)
    is_branch = session.forked_from_message_id is not None
    if is_branch:  # the messages it began with are copies, and count for the chat they came from
        messages = [m for m in messages if m.message.created_at >= session.created_at]
    everyone = [*messages, *agent_messages]
    answers = [m.message for m in everyone if _is_model_answer(m.message)]
    times = sorted(m.message.created_at for m in everyone)
    record = SessionAnalytics(
        session_id=session.id,
        title=session.title,
        provider=str(session.provider),
        model_id=session.active_model_id,
        models_used=sorted({a.model_id for a in answers if a.model_id}),
        reasoning=ReasoningSettings(
            mode=str(session.reasoning_mode),
            level=session.reasoning_level,
            preserve_thinking=session.preserve_thinking,
            effort=reasoning_effort,
            efforts=sorted({a.timing.effort for a in answers if a.timing is not None and a.timing.effort is not None}),
        ),
        task_sha256=task,
        started_at=times[0] if times else session.created_at,
        ended_at=times[-1] if times else session.updated_at,
        api_requests=Figure(value=len(answers), source="counted", note="Answers of the model that were saved."),
        wall_time_ms=_span_ms(everyone),
    )
    _tokens(record, answers)
    _tools(record, list(steps))
    record.compressions = _compressions(list(chunks), list(shortenings))
    record.context_compressions = Figure(
        value=len(record.compressions.events), source="counted", note="Older messages, steps or long results put away."
    )
    names = [m.message.name for m in messages if m.message.role == "user"]
    record.repair_requests = Figure(
        value=sum(n in _REPAIRS for n in names), source="counted", note="The app gave the model a failure to fix."
    )
    record.review_requests = Figure(
        value=sum(n in _REVIEWS for n in names), source="counted", note="The app asked the model to check its work."
    )
    record.correction_rounds, record.most_correction_rounds = _corrections(messages)
    record.tests = _tests(list(checks))
    record.verification = _verification(list(checks))
    record.ram_peak_mb, record.ram_average_mb = _ram(ram, answers)
    record.agents = _agents(list(agent_rows))
    root = None if session.chat_only else Path(session.workspace_root)
    record.files = _files(everyone, root, agent_folders)
    record.cost = _cost(record, session, list(cloud_rows))
    if is_branch:
        record.notes.append("A branch of another chat. What it began with counts there, and not here.")
    if session.reasoning_level or reasoning_effort:
        record.notes.append("Reasoning settings are those of the chat now. They may have changed during it.")
    if record.agents:
        record.notes.append("The numbers of the agents are a part of those of the chat, and are not added to them again.")
    record.paid_equivalent.note = "Give a paid price (`--paid-price`) to see what the same tokens would cost."
    if record.cost.service_requests and record.cost.service_requests != len(answers):
        record.notes.append(
            "The service counted other requests too, such as titles, summaries and the search helper."
        )
    return record


async def build_analytics(
    store: SessionStore, session: SessionInfo, *, reasoning_effort: str = "", ram: RamUse | None = None
) -> SessionAnalytics:
    """Read everything the store keeps about one chat and its agents, and put the record together."""
    agents = [agent for agent, _ in await store.agent_sessions(session.id)]
    ids = [session.id, *(agent.id for agent in agents)]
    # Beside the event loop, because it reads the changed files
    return await asyncio.to_thread(
        analyse,
        session,
        await store.get_all_messages(session.id, include_archived=True),
        steps=[step for one in ids for step in await store.get_all_steps(one)],
        chunks=await store.list_archive_chunks(session.id),
        shortenings=[row for one in ids for row in await store.shortenings(one)],
        checks=await store.check_results(session.id),
        cloud_rows=await store.session_cloud_use(session.id),
        agent_rows=await store.session_agent_use(session.id),
        agent_messages=[m for one in ids[1:] for m in await store.get_all_messages(one, include_archived=True)],
        agent_folders={agent.id: Path(agent.workspace_root) for agent in agents},
        ram=ram,
        reasoning_effort=reasoning_effort,
    )


# ---------------------------------------------------------------------------------------------- export


_FIGURES = (
    "input_tokens", "output_tokens", "cached_input_tokens", "new_input_tokens", "reasoning_tokens", "cache_hit_rate",
    "api_requests", "tool_calls", "failed_tool_calls", "model_time_ms", "wall_time_ms",
    "context_compressions", "repair_requests", "review_requests", "correction_rounds", "most_correction_rounds",
    "ram_peak_mb", "ram_average_mb",
)  # fmt: skip


def rows(record: SessionAnalytics) -> list[tuple[str, Any, str, str]]:
    """Return the record as lines of metric, value, source and note."""
    out: list[tuple[str, Any, str, str]] = [
        ("session_id", record.session_id, "counted", ""),
        ("provider", record.provider, "counted", ""),
        ("model_id", record.model_id, "counted", ""),
        ("models_used", " ".join(record.models_used), "counted", ""),
        ("service_models", " ".join(record.service_models), "counted", ""),
        ("reasoning_mode", record.reasoning.mode, "counted", ""),
        ("reasoning_level", record.reasoning.level, "counted", ""),
        ("reasoning_effort", record.reasoning.effort, "counted", ""),
        ("reasoning_efforts", " ".join(e or "none" for e in record.reasoning.efforts), "counted", "As sent with the questions."),
        ("preserve_thinking", record.reasoning.preserve_thinking, "counted", ""),
        ("task_sha256", record.task_sha256, "counted", ""),
        ("started_at", record.started_at, "counted", ""),
        ("ended_at", record.ended_at, "counted", ""),
    ]
    for name in _FIGURES:
        figure: Figure = getattr(record, name)
        out.append((name, figure.value, figure.source, figure.note))
    out.append(("tests_final", record.tests.final, record.tests.source, record.tests.note))
    for outcome, count in sorted(record.tests.runs.items()):
        out.append((f"test_runs_{outcome}", count, "counted", ""))
    out.append(("files_created", len(record.files.created), "counted", " ".join(record.files.created)))
    out.append(("files_modified", len(record.files.modified), "counted", " ".join(record.files.modified)))
    out.append(("code_lines", record.files.lines.value, record.files.lines.source, record.files.lines.note))
    out.append(("code_bytes", record.files.bytes.value, record.files.bytes.source, record.files.bytes.note))
    if not record.cost.amounts:
        out.append(("cost", None, record.cost.source, record.cost.note))
    for currency, amount in sorted(record.cost.amounts.items()):
        out.append((f"cost_{currency}", amount, record.cost.source, record.cost.note))
    out.append(("service_requests", record.cost.service_requests, "counted", ""))
    out.append(("estimated_service_requests", record.cost.estimated_requests, "counted", ""))
    out.append(("free_service_requests", record.cost.free_requests, "counted", "Charged nothing."))
    out += _rows_094(record)
    return out


def _rows_094(record: SessionAnalytics) -> list[tuple[str, Any, str, str]]:
    """The lines that 0.9.4 added: shortenings, checks, agents and the paid equivalent."""
    found = record.compressions
    out: list[tuple[str, Any, str, str]] = [
        (f"compressions_{kind}", count, "counted", "") for kind, count in found.by_kind.items()
    ]
    out.append(("compressions_automatic", found.automatic, "counted", ""))
    out.append(("compressions_manual", found.manual, "counted", ""))
    out.append(("compressions_trigger_unknown", found.trigger_unknown, "counted", "Older chats do not keep it."))
    for name, figure in (("compression_tokens_before", found.tokens_before), ("compression_tokens_after", found.tokens_after)):
        out.append((name, figure.value, figure.source, figure.note))
    for name in ("summary_requests", "summary_input_tokens", "summary_output_tokens", "summary_time_ms"):
        figure = getattr(found, name)
        out.append((f"compression_{name}", figure.value, figure.source, figure.note))
    check = record.verification
    for outcome in VERIFICATION_OUTCOMES:
        out.append((f"verification_{outcome}", getattr(check, outcome), check.source, check.note if outcome == "passed" else ""))
    out.append(("agents_used", len(record.agents), "counted", "Multi-Agent Mode. A part of the chat's numbers."))
    for agent in record.agents:
        for name in ("requests", "input_tokens", "cached_input_tokens", "output_tokens"):
            out.append((f"agent_{agent.role}_{name}", getattr(agent, name), agent.source, ""))
        for currency, amount in sorted(agent.cost.items()):
            out.append((f"agent_{agent.role}_cost_{currency}", amount, agent.source, ""))
    paid = record.paid_equivalent
    if not paid.amounts:
        out.append(("paid_equivalent", None, paid.source, paid.note))
    for currency, amount in sorted(paid.amounts.items()):
        out.append((f"paid_equivalent_{currency}", amount, paid.source, paid.note))
    return out


def _cell(value: Any) -> Any:
    """A cell of the sheet. A text such as `=HYPERLINK(...)`, which a file can be called, must not become a formula."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return f"'{value}"
    return "" if value is None else value


def _csv(header: tuple[str, ...], lines: list[tuple[Any, ...]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(tuple(_cell(v) for v in line) for line in lines)
    return buffer.getvalue()


def to_csv(record: SessionAnalytics) -> str:
    """Return the record as CSV, one metric on each line."""
    return _csv(("metric", "value", "source", "note"), rows(record))


# ---------------------------------------------------------------------------------------------- compare


def _not_alike(a: SessionAnalytics, b: SessionAnalytics) -> dict[str, str]:
    """The token counts that were not made in the same way on both sides, and why."""
    found = {}
    for name in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens"):
        mine, theirs = getattr(a, name), getattr(b, name)
        if (mine.value is None) != (theirs.value is None):
            found[name] = "only one side knows it"
        elif (mine.source == "estimated") != (theirs.source == "estimated"):
            found[name] = "one side is estimated, the other as the server said"
    if "input_tokens" in found or "cached_input_tokens" in found:
        found |= dict.fromkeys(_FROM_OTHERS, "it follows from the counts above")
    return found


def compare(a: SessionAnalytics, b: SessionAnalytics) -> Comparison:
    """Put two records side by side, and say what makes them not comparable."""
    warnings: list[str] = []
    if a.model_id != b.model_id or a.models_used != b.models_used:
        warnings.append(f"Different models: {a.model_id} and {b.model_id}.")
    mine, theirs = a.reasoning.model_dump(), b.reasoning.model_dump()
    if mine["efforts"] and theirs["efforts"]:  # what was really sent says more than what was asked for
        del mine["effort"], theirs["effort"]
    for side in (mine, theirs):
        side["efforts"] = " ".join(e or "none" for e in side["efforts"]) or "not known"
    if mine != theirs:
        changed = ", ".join(f"{k} {mine[k] or '-'} and {theirs[k] or '-'}" for k in mine if mine[k] != theirs[k])
        warnings.append(f"Different reasoning settings: {changed}.")
    same_task = bool(a.task_sha256) and a.task_sha256 == b.task_sha256
    if not same_task:
        warnings.append("Different tasks, or a task that is not known." if a.task_sha256 or b.task_sha256 else "The tasks are not known.")
    unlike = _not_alike(a, b)
    warnings += [f"{name}: not comparable, because {why}." for name, why in unlike.items() if name not in _FROM_OTHERS]
    # A run without thinking has no number for it, which says nothing about how the others were counted
    equivalent = len(warnings) == ("reasoning_tokens" in unlike)
    if a.provider != b.provider:
        warnings.append(f"Different engines: {a.provider} and {b.provider}.")
    rows_a, rows_b = rows(a), rows(b)
    by_name = {name: (value, source) for name, value, source, _ in rows_b}
    differences: list[Difference] = []
    for name, value, source, _ in rows_a:
        other, other_source = by_name.pop(name, (None, ""))
        numbers = name not in unlike and all(isinstance(v, int | float) and not isinstance(v, bool) for v in (value, other))
        differences.append(
            Difference(
                metric=name, a=_plain(value), a_source=source, b=_plain(other), b_source=other_source,
                change=round(float(other) - float(value), 6) if numbers else None,
            )
        )  # fmt: skip
    differences += [Difference(metric=n, b=_plain(v), b_source=s) for n, (v, s) in by_name.items()]
    for name in ("input_tokens", "output_tokens", "cost"):
        sources = {_source(a, name), _source(b, name)}
        if name not in unlike and sources & {"estimated", "mixed"} and sources & {"provider"}:
            warnings.append(f"{name}: a part of one side is estimated, the other is as the server said.")
    if (a.ram_peak_mb.source == "measured") != (b.ram_peak_mb.source == "measured"):
        warnings.append("ram_peak_mb: only one side measured the memory.")
    if bool(a.agents) != bool(b.agents):
        warnings.append("Only one side used Multi-Agent Mode.")
    comparison = Comparison(a=a, b=b, equivalent=equivalent, warnings=warnings, differences=differences)
    known = a.tests.final in _WITH_QUALITY and b.tests.final in _WITH_QUALITY
    priced = all(r.cost.source in ("provider", "estimated", "not_applicable") for r in (a, b))
    if not known:
        comparison.quality_note = "Both need test results to set quality against cost."
    elif not same_task:
        comparison.quality_note = "Quality is only comparable on the same task."
    elif not priced:
        comparison.quality_note = "The cost of one side is not known."
    else:
        comparison.quality_and_cost = [
            QualityAndCost(session_id=r.session_id, tests=r.tests.final, cost=r.cost.amounts, cost_source=r.cost.source)
            for r in (a, b)
        ]
    return comparison


def _plain(value: Any) -> int | float | str | None:
    return value if value is None or isinstance(value, int | float | str) and not isinstance(value, bool) else str(value)


def _source(record: SessionAnalytics, name: str) -> str:
    return record.cost.source if name == "cost" else getattr(record, name).source


def comparison_csv(comparison: Comparison) -> str:
    """Return the comparison as CSV, one metric on each line, with the warnings as lines of their own."""
    lines = [(d.metric, d.a, d.a_source, d.b, d.b_source, d.change) for d in comparison.differences]
    lines.append(("equivalent", comparison.equivalent, "", comparison.equivalent, "", None))
    lines += [("warning", w, "", "", "", None) for w in comparison.warnings]
    return _csv(("metric", "a", "a_source", "b", "b_source", "change"), lines)


def add_run(record: SessionAnalytics, data: dict[str, Any]) -> SessionAnalytics:
    """Fill in what only the run itself knew, from its `--trajectory-out` or `--atif` file. What is known stays.

    A chat of 0.9.3 keeps neither whole token counts nor test results. Both versions write them into these files in the
    same way, so two runs can be compared.
    """
    if str(data.get("schema_version") or "").startswith("ATIF"):
        replies = [s["metrics"] for s in data.get("steps") or [] if s.get("metrics")]
        cached = [int(m["cached_tokens"]) for m in replies if m.get("cached_tokens") is not None]
        if replies and not record.reasoning.efforts:
            record.reasoning.efforts = _efforts_sent(record, data)
        if replies:
            read, written = (sum(int(m.get(name) or 0) for m in replies) for name in ("prompt_tokens", "completion_tokens"))
            _take_counts(record, read, written, sum(cached) if cached else None)
        return record
    # The numbers of the run hold those of the search helper too, which are no answers of the chat
    alone = not data.get("explore_calls")
    if data.get("prompt_tokens"):
        read, written = (int(data[name]) - int(data.get(f"explore_{name}") or 0) for name in ("prompt_tokens", "completion_tokens"))
        thought = int(data.get("thinking_tokens") or 0) if alone else 0
        if thought and record.input_tokens.source in ("unknown", "counted"):
            record.reasoning_tokens = Figure(value=thought, source="counted", note="Part of output_tokens, not added to it.")
        _take_counts(record, read, written, int(data.get("cached_tokens") or 0) or None if alone else None)
    outcomes = [{"outcome": e["outcome"]} for e in data.get("events") or [] if e.get("type") == "test_check" and e.get("outcome")]
    if outcomes and not record.tests.runs:
        record.tests, record.verification = _tests(outcomes), _verification(outcomes)
    if (use := RamUse.model_validate(data.get("process_ram") or {})).peak_mb is not None:  # it looked all the time
        record.ram_peak_mb, record.ram_average_mb = _ram(use)
    return record


def _efforts_sent(record: SessionAnalytics, data: dict[str, Any]) -> list[str]:
    """What an ATIF file says about the effort. 0.9.3 wrote `--effort` there, which only goes along without `--think`."""
    settings = record.reasoning
    if settings.mode and (settings.mode == ReasoningMode.THINK or record.provider != ProviderType.OPENAI_COMPAT):
        level = settings.level or None  # the same for every message there, worked out as it was then
        return [ModelDialectRegistry.resolve_reasoning_level(record.model_id, ReasoningMode(settings.mode), level)]
    return sorted({str(s.get("reasoning_effort") or "") for s in data["steps"] if s.get("metrics")})


def _take_counts(record: SessionAnalytics, read: int, written: int, cached: int | None) -> None:
    if record.input_tokens.value is not None:
        return
    note = "Added up by the run after each answer, without the search helper."
    record.input_tokens = Figure(value=read, source="counted", note=note)
    record.output_tokens = Figure(value=written, source="counted", note=f"{note} Includes the thinking.")
    if cached is not None:
        record.cached_input_tokens = Figure(value=cached, source="counted", note=note)
        record.new_input_tokens = Figure(value=read - cached, source="counted", note=note)
        record.cache_hit_rate = Figure(value=round(cached / read, 4) if read else None, source="counted", note=note)


def _of_run(data: dict[str, Any], name: str) -> SessionAnalytics:
    """A record from the file of a run alone, as 0.9.3 wrote it. Time, files and cost are not in it."""
    model, results = str(data.get("model") or ""), [e for e in data.get("events") or [] if e.get("type") == "tool_result"]
    record = SessionAnalytics(
        session_id=name,
        provider=str(data.get("provider") or ""),
        model_id=model,
        models_used=[model] if model else [],
        task_sha256=hashlib.sha256(str(data["prompt"]).strip().encode("utf-8")).hexdigest(),
        tool_calls=Figure(value=int(data.get("steps") or 0), source="counted"),
        failed_tool_calls=Figure(value=sum(not e.get("ok") for e in results), source="counted", note="Failed or not allowed."),
        notes=["From the file of the run alone. Time, files and cost are not in it, and neither are the reasoning settings."],
    )
    return add_run(record, data)


def from_file(path: Path) -> SessionAnalytics:
    """Read a record from an export, or from the `--trajectory-out` file of a headless run."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} holds no analytics record.")
    for found in (data, data.get("analytics")):
        if isinstance(found, dict) and found.get("schema_version") == SCHEMA:
            return SessionAnalytics.model_validate(found)
    if "prompt" in data and "prompt_tokens" in data:  # a run of 0.9.3, or one that ended before its record was made
        return _of_run(data, path.stem)
    raise ValueError(f"{path} holds no analytics record, and is no file of a headless run.")
