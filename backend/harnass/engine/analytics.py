"""What a chat used and cost, put together from what the app keeps about it, for exports and benchmarks.

Every number says where it comes from: the server said it (`provider`), the app counted it from what it
saved (`counted`), measured it with a clock or on disk (`measured`), or guessed it (`estimated`). A number
made of both is `mixed`. Thinking tokens are part of the written tokens, as servers count them, and are
never added to them a second time. Nothing here is worked out from the number of lines of code.
"""

from __future__ import annotations

from collections.abc import Sequence
import csv
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from harnass.config import ProviderType
from harnass.engine.tool_schemas import EDIT_TOOLS
from harnass.models import JOB_GOAL, ArchiveChunkRecord, ChatMessage, SessionInfo, StepRecord, StoredMessage
from harnass.storage import SessionStore

SCHEMA = "harnassllm-analytics-1"

Source = Literal["provider", "counted", "measured", "estimated", "mixed", "unknown", "not_applicable"]
TestOutcome = Literal["passed", "failed", "failed_before", "not_checked", "not_run"]

#: Models that run on this computer cost nothing at a service
_LOCAL = frozenset({ProviderType.LM_STUDIO, ProviderType.UNSLOTH_STUDIO, ProviderType.LLAMA_CPP})
_APP_ANSWERS = frozenset({"stream_stopped"})  # written by the app, without asking the model
_REPAIRS = frozenset({"test_check", "job_check"})  # the app gave the model a failure to fix
_REVIEWS = frozenset({"verify_edit", "craft_review"})  # the app asked the model to look at its work again
_NOT_TOOLS = frozenset({"generation", "provider_stream"})  # steps that are not tool calls
_WITH_QUALITY = frozenset({"passed", "failed", "failed_before"})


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
    cost: CostFigure = Field(default_factory=CostFigure)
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
    rate_read = rate_cached = 0
    model_ms, timed = 0.0, 0
    for message in answers:
        timing = message.timing
        usage = timing.usage if timing else None
        if usage and usage.prompt_tokens is not None:
            read.add(usage.prompt_tokens, told=True)
            if usage.cached_tokens is not None:
                rate_read, rate_cached = rate_read + usage.prompt_tokens, rate_cached + usage.cached_tokens
        elif timing is not None:
            read.add(timing.prompt_estimate or timing.read_tokens, told=False)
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
    record.input_tokens = read.figure("Older answers keep only the app's own count, some only the unread part.")
    record.output_tokens = written.figure("Counted from the length of the text.")
    record.output_tokens.note = f"{record.output_tokens.note} Includes the thinking.".strip()
    record.cached_input_tokens = cached.figure()
    if record.cached_input_tokens.source == "unknown" and answers:
        record.cached_input_tokens.note = "The server did not say what it still remembered."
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


def _files(messages: list[StoredMessage], root: Path | None) -> FileChanges:
    """Read which files the edits created or changed. Files that commands wrote are not known here."""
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
        name = _relative(raw, root)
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
    cost.note = " ".join(notes)
    return cost


def analyse(
    session: SessionInfo,
    messages: list[StoredMessage],
    *,
    steps: Sequence[StepRecord] = (),
    chunks: Sequence[ArchiveChunkRecord] = (),
    checks: Sequence[dict[str, Any]] = (),
    cloud_rows: Sequence[dict[str, Any]] = (),
    reasoning_effort: str = "",
) -> SessionAnalytics:
    """Put the record together from what the store keeps. It reads the changed files on disk, nothing else."""
    answers = [m.message for m in messages if _is_model_answer(m.message)]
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
        ),
        task_sha256=_task_digest(messages),
        started_at=messages[0].message.created_at if messages else session.created_at,
        ended_at=messages[-1].message.created_at if messages else session.updated_at,
        api_requests=Figure(value=len(answers), source="counted", note="Answers of the model that were saved."),
        wall_time_ms=_span_ms(messages),
    )
    _tokens(record, answers)
    _tools(record, list(steps))
    rollovers = sum(c.kind == "rollover" for c in chunks)
    record.context_compressions = Figure(value=rollovers, source="counted", note="Older messages put away to the archive.")
    names = [m.message.name for m in messages if m.message.role == "user"]
    record.repair_requests = Figure(
        value=sum(n in _REPAIRS for n in names), source="counted", note="The app gave the model a failure to fix."
    )
    record.review_requests = Figure(
        value=sum(n in _REVIEWS for n in names), source="counted", note="The app asked the model to check its work."
    )
    record.tests = _tests(list(checks))
    root = None if session.chat_only else Path(session.workspace_root)
    record.files = _files(messages, root)
    record.cost = _cost(record, session, list(cloud_rows))
    if session.reasoning_level or reasoning_effort:
        record.notes.append("Reasoning settings are those of the chat now. They may have changed during it.")
    if record.cost.service_requests and record.cost.service_requests != len(answers):
        record.notes.append(
            "The service counted other requests too, such as titles, summaries and the search helper."
        )
    return record


async def build_analytics(store: SessionStore, session: SessionInfo, *, reasoning_effort: str = "") -> SessionAnalytics:
    """Read everything the store keeps about one chat, and put the record together."""
    return analyse(
        session,
        await store.get_all_messages(session.id, include_archived=True),
        steps=await store.get_all_steps(session.id),
        chunks=await store.list_archive_chunks(session.id),
        checks=await store.check_results(session.id),
        cloud_rows=await store.session_cloud_use(session.id),
        reasoning_effort=reasoning_effort,
    )


# ---------------------------------------------------------------------------------------------- export


_FIGURES = (
    "input_tokens", "output_tokens", "cached_input_tokens", "reasoning_tokens", "cache_hit_rate",
    "api_requests", "tool_calls", "failed_tool_calls", "model_time_ms", "wall_time_ms",
    "context_compressions", "repair_requests", "review_requests",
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
    return out


def _csv(header: tuple[str, ...], lines: list[tuple[Any, ...]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(tuple("" if v is None else v for v in line) for line in lines)
    return buffer.getvalue()


def to_csv(record: SessionAnalytics) -> str:
    """Return the record as CSV, one metric on each line."""
    return _csv(("metric", "value", "source", "note"), rows(record))


# ---------------------------------------------------------------------------------------------- compare


def compare(a: SessionAnalytics, b: SessionAnalytics) -> Comparison:
    """Put two records side by side, and say what makes them not comparable."""
    warnings: list[str] = []
    if a.model_id != b.model_id or a.models_used != b.models_used:
        warnings.append(f"Different models: {a.model_id} and {b.model_id}.")
    mine, theirs = a.reasoning.model_dump(), b.reasoning.model_dump()
    if mine != theirs:
        changed = ", ".join(f"{k} {mine[k] or '-'} and {theirs[k] or '-'}" for k in mine if mine[k] != theirs[k])
        warnings.append(f"Different reasoning settings: {changed}.")
    same_task = bool(a.task_sha256) and a.task_sha256 == b.task_sha256
    if not same_task:
        warnings.append("Different tasks, or a task that is not known." if a.task_sha256 or b.task_sha256 else "The tasks are not known.")
    equivalent = not warnings
    if a.provider != b.provider:
        warnings.append(f"Different engines: {a.provider} and {b.provider}.")
    rows_a, rows_b = rows(a), rows(b)
    by_name = {name: (value, source) for name, value, source, _ in rows_b}
    differences: list[Difference] = []
    for name, value, source, _ in rows_a:
        other, other_source = by_name.pop(name, (None, ""))
        numbers = all(isinstance(v, int | float) and not isinstance(v, bool) for v in (value, other))
        differences.append(
            Difference(
                metric=name, a=_plain(value), a_source=source, b=_plain(other), b_source=other_source,
                change=round(float(other) - float(value), 6) if numbers else None,
            )
        )  # fmt: skip
    differences += [Difference(metric=n, b=_plain(v), b_source=s) for n, (v, s) in by_name.items()]
    for name in ("input_tokens", "output_tokens", "cost"):
        sources = {_source(a, name), _source(b, name)}
        if sources & {"estimated", "mixed"} and sources & {"provider"}:
            warnings.append(f"{name}: one side is estimated, the other as the server said.")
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


def from_file(path: Path) -> SessionAnalytics:
    """Read a record from an export, or from the `--trajectory-out` file of a headless run."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} holds no analytics record.")
    for found in (data, data.get("analytics")):
        if isinstance(found, dict) and found.get("schema_version") == SCHEMA:
            return SessionAnalytics.model_validate(found)
    raise ValueError(f"{path} holds no analytics record. Runs from before harnassLLM kept one have none.")
