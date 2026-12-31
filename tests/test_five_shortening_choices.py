"""The five choices for a long chat, the loop guard of automatic Smart Compress, and the one context budget."""

from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType, RolloverMode
from harnass.engine import archive as archive_module
from harnass.engine.analytics import build_analytics
from harnass.engine.archive import ChunkArchiver, chat_limits, context_budget, strategy_of
from harnass.engine.compress import REQUIREMENTS_HEAD, whole_lines
from harnass.engine.context_budget import split
from harnass.engine.kept_thoughts import letters_for
from harnass.engine.loop import AgentLoop
from harnass.engine.prompt import estimate_tokens
from harnass.engine.rule_check import RuleBook
from harnass.engine.task_list import TASKS_HEAD
from harnass.engine.turn import run as run_module
from harnass.engine.turn.asking import make_sure_it_fits
from harnass.engine.turn.state import Turn
from harnass.models import JOB_TASK, ChatMessage, LoadedModelInfo, RolloverOutcome, StreamEvent, ToolCall, ToolExecutionResult
from harnass.providers.base import BaseProviderAdapter, ProviderError, ProviderRequest, ProviderStreamChunk
from harnass.server import create_app
from harnass.storage import SessionStore, WorkspaceLayout
from tests.fakes.jobs import JobServer, edit
from tests.fakes.jobs import events as events_of

SUMMARY = "Goal:\n- keep the shop orders right\n\nDecisions & Constraints:\n- port 8443\n\nOpen / Next:\n- the refunds"

# The five choices as the screen shows them, and what the backend keeps for each
CHOICES = {
    "archive": (RolloverMode.AUTO, "archive"),
    "fast_compress": (RolloverMode.AUTO, "fast_compress"),
    "smart_compress": (RolloverMode.AUTO, "smart_compress"),
    "ask": (RolloverMode.ASK, "archive"),
    "off": (RolloverMode.OFF, "archive"),
}


class Scripted(BaseProviderAdapter):
    """A model that answers with a script and counts how often it was asked."""

    def __init__(self, *, away: bool = False, reply: str = SUMMARY, fail: bool = False) -> None:
        self.away, self.reply, self.fail = away, reply, fail
        self.asked: list[ProviderRequest] = []
        self.while_asked: Any = None  # runs inside a request, like a second part of the app

    async def list_models(self) -> list[LoadedModelInfo]:
        return []

    async def health_check(self) -> bool:
        return True

    def is_away(self, model_id: str) -> bool:
        return self.away

    async def stream_chat(self, request: ProviderRequest, cancel_event: Any = None) -> AsyncIterator[ProviderStreamChunk]:
        self.asked.append(request)
        if self.while_asked is not None:
            await self.while_asked()
        if self.fail:
            raise ProviderError("The service is busy")
        yield ProviderStreamChunk(content_delta=self.reply)


class Working(Scripted):
    """A model that calls a tool in each of its first steps. It writes a large file with each `run`, and little else."""

    def __init__(self, steps: int, *, name: str = "run", **more: Any) -> None:
        super().__init__(**more)
        self.steps, self.name = steps, name
        self.questions: list[ProviderRequest] = []

    async def stream_chat(self, request: ProviderRequest, cancel_event: Any = None) -> AsyncIterator[ProviderStreamChunk]:
        if "Compress this session" in str(request.messages[0]["content"]):
            async for chunk in super().stream_chat(request, cancel_event):
                yield chunk
            return
        self.questions.append(request)
        n = len(self.questions)
        if n > self.steps:
            yield ProviderStreamChunk(content_delta="All of it is done.")
            return
        code = "".join(f"const part_{n}_{i} = {i};\n" for i in range(90))
        given = {"command": f"cat > part{n}.js <<'X'\n{code}X"} if self.name == "run" else {"path": f"file{n}.py"}
        call = {"name": self.name, "arguments": json.dumps(given)}
        yield ProviderStreamChunk(tool_call_deltas=[{"index": 0, "id": f"c{n}", "type": "function", "function": call}])


class Chat:
    def __init__(self, tmp_path: Path, limit: int, *, cloud: bool) -> None:
        self.cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global", soft_token_cap=limit)
        self.layout = WorkspaceLayout(tmp_path, self.cfg.global_config_dir)
        self.layout.ensure_initialized()
        self.store = SessionStore(self.layout.sessions_db_path)
        self.archiver = ChunkArchiver(config=self.cfg, store=self.store)
        self.cloud = cloud

    async def start(self, mode: RolloverMode = RolloverMode.AUTO, strategy: str = "") -> Chat:
        await self.store.initialize()
        self.session = await self.store.create_session(
            workspace_root=self.layout.workspace_root,
            provider=ProviderType.OPENAI_COMPAT if self.cloud else ProviderType.LM_STUDIO,
            active_model_id="m", rollover_mode=mode, auto_rollover_strategy=strategy,
        )  # fmt: skip
        return self

    async def turn(
        self, number: int, text: str, *, steps: int = 0, answer: str = "", step_words: int = 60, output: str = "done"
    ) -> None:
        async def add(**message: Any) -> None:
            await self.store.append_message(self.session.id, ChatMessage(**message), number)

        await add(role="user", content=text)
        for step in range(steps):
            call = ToolCall(id=f"c{number}_{step}", name="run", arguments={"command": f"echo {'part ' * step_words}"})
            await add(role="assistant", content="", tool_calls=[call])
            await add(role="tool", name="run", tool_call_id=call.id, content=output)
        if answer:
            await add(role="assistant", content=answer)

    async def long_history(self, turns: int, *, in_job: bool) -> int:
        """Many finished messages, and the one that is answered now. Returns the turn that stays in sight.

        A long job stays in sight as a whole, so there only very long results of tools can be shortened.
        """
        if in_job:
            for number in range(1, turns // 2):
                await self.turn(number, f"Task {number} of the job.", steps=1, output=f"Order {number}: " + "paid and sent. " * 1_200)
            await self.turn(turns // 2, "The last task of the job.")
            return 0
        for number in range(1, turns):
            await self.turn(number, f"Check order {number}.", steps=1, answer="An answer about the orders of the shop. " * 120)
        await self.turn(turns, "What about my last order?")
        return 0 if in_job else turns

    async def ask(
        self, model: Scripted, text: str, *, output: str = "written", context: int | None = None, cancel: asyncio.Event | None = None, **more: Any
    ) -> list[StreamEvent]:
        """A whole message through the loop, with a tool that says `output`."""

        async def tool(call: ToolCall) -> ToolExecutionResult:
            return ToolExecutionResult(tool_call_id=call.id, tool_name=call.name, ok=True, output=output.replace("{id}", call.id))

        loop = AgentLoop(
            config=self.cfg, layout=self.layout, store=self.store, adapter=model, tool_handlers={"run": tool, "read": tool}
        )
        self.session = await self.store.get_session(self.session.id) or self.session
        turn = loop.run_turn(session=self.session, user_text=text, engine_context_length=context, cancel_event=cancel, **more)
        return [event async for event in turn]

    async def shorten(self, protect: int, model: Scripted, cancel: asyncio.Event | None = None, context: int | None = None) -> RolloverOutcome:
        self.session = await self.store.get_session(self.session.id) or self.session
        return await self.archiver.compress_turns(
            session=self.session, layout=self.layout, protect_turn_index=protect, context_length=context,
            adapter=model, cancel_event=cancel,
        )  # fmt: skip

    async def compression(self) -> list[dict[str, Any]]:
        names = ("kind", "tokens_before", "tokens_after", "automatic")
        return [{name: row[name] for name in names} for row in await self.store.shortenings(self.session.id)]


@pytest.fixture(autouse=True)
def _forget_summaries() -> None:
    archive_module._SUMMING_UP.clear()
    archive_module._SUMMED_UP.clear()


@pytest.mark.parametrize("context", [None, 8_192], ids=["large", "small"])
@pytest.mark.parametrize("in_job", [False, True], ids=["normal", "long-job"])
@pytest.mark.parametrize("cloud", [False, True], ids=["local", "cloud"])
@pytest.mark.parametrize("choice", list(CHOICES))
async def test_every_choice_on_every_kind_of_chat(tmp_path: Path, choice: str, cloud: bool, in_job: bool, context: int | None) -> None:
    mode, strategy = CHOICES[choice]
    chat = await Chat(tmp_path, 40_000 if context is None else 6_000, cloud=cloud).start(mode, strategy)
    model = Scripted(away=cloud)
    try:
        protect = await chat.long_history(30 if context is None else 8, in_job=in_job)
        everything = len(await chat.store.get_all_messages(chat.session.id, include_archived=True))
        out = await chat.shorten(protect, model, context=context)
        long_from, _ = chat_limits(chat.cfg, context, chat.session)
        assert out.before_tokens > long_from
        if choice in ("ask", "off"):
            assert not out.triggered and out.kind == ("suggested" if choice == "ask" else "none")
            assert not await chat.compression()
        else:
            assert out.triggered and out.automatic and out.after_tokens < out.before_tokens
            # In a long job nothing is put away whole, so there is nothing new for the model to sum up
            summed_up = choice == "smart_compress" and not in_job
            kind = "compress" if summed_up else "fast_compress" if choice == "fast_compress" else "rollover"
            assert out.kind == kind and (out.offloaded_messages > 0 if in_job else out.archived_messages > 0)
            noted = (await chat.compression())[-1]
            done = choice if summed_up or choice != "smart_compress" else "archive"
            assert noted == {"kind": done, "tokens_before": out.before_tokens, "tokens_after": out.after_tokens, "automatic": True}
        # Only Smart Compress asks the model, and only once
        assert len(model.asked) == (1 if choice == "smart_compress" and not in_job else 0)
        if choice == "smart_compress" and not in_job:
            assert model.asked[0].tools == [] and model.asked[0].model_id == "m"
            session = await chat.store.get_session(chat.session.id)
            assert session is not None and session.compressed_summary_mode == "llm" and "port 8443" in session.compressed_summary
        # Nothing is lost: what left the chat is in the archive
        assert len(await chat.store.get_all_messages(chat.session.id, include_archived=True)) == everything
        active = await chat.store.get_active_messages(chat.session.id)
        assert active[-1].content == ("The last task of the job." if in_job else "What about my last order?")
        # Every call that stays has its result right behind it
        calls = [c.id for m in active for c in m.tool_calls]
        assert calls == [m.tool_call_id for m in active if m.role == "tool"]
    finally:
        await chat.store.close()


@pytest.mark.parametrize("strategy", ["archive", "fast_compress"])
async def test_archive_and_fast_compress_never_ask_a_model(tmp_path: Path, strategy: str) -> None:
    chat = await Chat(tmp_path, 6_000, cloud=True).start(strategy=strategy)
    model = Scripted(away=True)
    try:
        protect = await chat.long_history(8, in_job=False)
        assert (await chat.shorten(protect, model)).triggered
        await chat.turn(9, "And the one before?")
        await chat.shorten(9, model)
        assert model.asked == []
    finally:
        await chat.store.close()


async def test_smart_compress_without_a_model_only_archives(tmp_path: Path) -> None:
    chat = await Chat(tmp_path, 6_000, cloud=False).start(strategy="smart_compress")
    try:
        protect = await chat.long_history(8, in_job=False)
        chat.session = await chat.store.get_session(chat.session.id) or chat.session
        out = await chat.archiver.compress_turns(session=chat.session, layout=chat.layout, protect_turn_index=protect)
        assert out.triggered and out.kind == "rollover" and (await chat.compression())[-1]["kind"] == "archive"
    finally:
        await chat.store.close()


async def test_the_chat_choice_wins_over_the_settings(tmp_path: Path) -> None:
    chat = await Chat(tmp_path, 6_000, cloud=False).start()
    try:
        chat.cfg.auto_rollover_strategy = "smart_compress"
        assert strategy_of(chat.cfg, chat.session) == "smart_compress"  # an old chat follows the settings
        chat.session = await chat.store.update_session_settings(chat.session.id, auto_rollover_strategy="fast_compress")
        assert strategy_of(chat.cfg, chat.session) == "fast_compress"
        chat.session = await chat.store.update_session_settings(chat.session.id, auto_rollover_strategy="")
        assert strategy_of(chat.cfg, chat.session) == "smart_compress"
        branch = await chat.store.update_session_settings(chat.session.id, auto_rollover_strategy="archive")
        assert branch.auto_rollover_strategy == "archive"
    finally:
        await chat.store.close()


async def test_old_saved_settings_and_chats_load_unchanged(tmp_path: Path) -> None:
    folder = tmp_path / ".global"
    folder.mkdir()
    (folder / "settings.json").write_text(
        json.dumps({"rollover_mode": "ask", "auto_rollover_strategy": "fast_compress"}), encoding="utf-8"
    )
    cfg = HarnessConfig.load_with_user_settings(workspace_root=tmp_path, global_config_dir=folder)
    assert cfg.rollover_mode == RolloverMode.ASK and cfg.auto_rollover_strategy == "fast_compress"
    assert HarnessConfig().auto_rollover_strategy == "archive"  # Archive stays the standard

    # A database of 0.9.3 has no column for the choice of a chat
    db = tmp_path / "old.db"
    store = SessionStore(db)
    await store.initialize()
    old = await store.create_session(workspace_root=tmp_path, provider=ProviderType.LM_STUDIO, active_model_id="m", rollover_mode=RolloverMode.OFF)
    await store.close()
    with sqlite3.connect(db) as conn:
        conn.execute("ALTER TABLE sessions DROP COLUMN auto_rollover_strategy")
    store = SessionStore(db)
    await store.initialize()
    try:
        again = await store.get_session(old.id)
        assert again is not None and again.rollover_mode == RolloverMode.OFF and again.auto_rollover_strategy == ""
    finally:
        await store.close()
    with sqlite3.connect(db) as conn:  # a value of a newer version is not known here
        conn.execute("UPDATE sessions SET auto_rollover_strategy = 'think_harder'")
    store = SessionStore(db)
    await store.initialize()
    try:
        again = await store.get_session(old.id)
        assert again is not None and again.auto_rollover_strategy == ""
    finally:
        await store.close()


async def test_no_compression_inside_a_compression(tmp_path: Path) -> None:
    chat = await Chat(tmp_path, 6_000, cloud=True).start(strategy="smart_compress")
    model = Scripted(away=True)
    inner: list[RolloverOutcome] = []

    async def again() -> None:  # another part of the app shortens the same chat while the model sums it up
        await chat.turn(20, "Meanwhile: " + "an extra long line about orders " * 900)
        inner.append(await chat.shorten(20, model))

    model.while_asked = again
    try:
        protect = await chat.long_history(8, in_job=False)
        out = await chat.shorten(protect, model)
        assert out.kind == "compress" and len(model.asked) == 1
        assert inner and inner[0].kind != "compress"
    finally:
        await chat.store.close()


async def test_no_repeated_summaries_when_one_does_not_help(tmp_path: Path) -> None:
    """The message under way stays whole. When it alone is too long, a second summary would not help either."""
    chat = await Chat(tmp_path, 6_000, cloud=False).start(strategy="smart_compress")
    model = Scripted()
    try:
        for number in range(1, 6):
            await chat.turn(number, f"Check order {number}.", answer="An answer about the orders of the shop. " * 120)
        await chat.turn(6, "Rewrite all the order pages.", steps=7, step_words=900)
        first = await chat.shorten(6, model)
        assert first.kind == "compress" and first.after_tokens > 6_000 and len(model.asked) == 1
        await chat.turn(6, "", steps=0, answer="Still working on the pages. " * 100)
        await chat.turn(7, "Next order?", answer="An answer about the orders of the shop. " * 120)
        await chat.shorten(6, model)  # the same message: the archive only
        assert len(model.asked) == 1
        await chat.turn(8, "And now?")
        await chat.shorten(8, model)  # a new message may be summed up again
        assert len(model.asked) == 2
    finally:
        await chat.store.close()


@pytest.mark.parametrize("how", ["stop", "failure"])
async def test_a_stopped_or_failed_smart_compress_keeps_everything(tmp_path: Path, how: str) -> None:
    chat = await Chat(tmp_path, 6_000, cloud=True).start(strategy="smart_compress")
    model = Scripted(away=True, fail=how == "failure")
    cancel = asyncio.Event()

    async def press_stop() -> None:
        cancel.set()
        await asyncio.sleep(5)

    if how == "stop":
        model.while_asked = press_stop
    try:
        protect = await chat.long_history(8, in_job=False)
        chat.session = await chat.store.update_session_settings(chat.session.id, compressed_summary="Goal:\n- earlier work")
        everything = await chat.store.get_all_messages(chat.session.id, include_archived=True)
        out = await chat.shorten(protect, model, cancel)
        assert out.triggered and out.archived_messages > 0 and out.stopped == (how == "stop") and out.fallback_note
        session = await chat.store.get_session(chat.session.id)
        assert session is not None
        if how == "stop":
            assert out.kind == "rollover" and "only archived" in out.reason and (await chat.compression())[-1]["kind"] == "archive"
            assert session.compressed_summary == "Goal:\n- earlier work"
        else:  # what the app wrote itself stays, or no later summary would know of these messages
            assert out.kind == "fast_compress" and "service is busy" in out.reason
            assert (await chat.compression())[-1]["kind"] == "fast_compress"
            assert session.compressed_summary_mode == "fast" and "earlier work" in session.compressed_summary
            assert "Check order" in session.compressed_summary
        assert len(await chat.store.get_all_messages(chat.session.id, include_archived=True)) == len(everything)
        chunks = await chat.store.list_archive_chunks(chat.session.id)
        assert all(Path(c.file_path).exists() for c in chunks)
        assert "Check order 1." in Path(chunks[0].file_path).read_text(encoding="utf-8")
    finally:
        await chat.store.close()


@pytest.mark.parametrize("in_job", [False, True], ids=["normal", "long-job"])
@pytest.mark.parametrize("cloud", [False, True], ids=["local", "cloud"])
@pytest.mark.parametrize("choice", ["archive", "fast_compress", "smart_compress"])
async def test_the_choice_counts_inside_one_long_message(tmp_path: Path, choice: str, cloud: bool, in_job: bool) -> None:
    """A coding chat mostly gets long within one message, and in a long job always."""
    chat = await Chat(tmp_path, 6_000, cloud=cloud).start(strategy=choice)
    model = Working(steps=25, away=cloud)
    try:
        events = await chat.ask(model, "Write 25 parts of the shop, one file each.", name=JOB_TASK if in_job else None)
        assert events[-1].type == "done" and len(model.questions) == 26
        shortened = [e.data for e in events if e.type == "rollover"]
        assert len(shortened) >= 2 and all(d["after_tokens"] < d["before_tokens"] and d["automatic"] for d in shortened)
        assert [row["kind"] for row in await chat.compression()] == [choice] * len(shortened)
        assert len(model.asked) == (len(shortened) if choice == "smart_compress" else 0)
        last = model.questions[-1].messages
        assert max(len(json.dumps(request.messages)) for request in model.questions) < 45_000
        question = next(m["content"] for m in last if m["role"] == "user")
        assert question.count("PUT AWAY TO SAVE ROOM") == 1 and "part3.js" in question
        assert ("port 8443" in question) == (choice == "smart_compress")  # what only the model's summary says
        if choice == "smart_compress":
            first, second = (str(request.messages[1]["content"]) for request in model.asked[:2])
            # Each step is summed up once. Of the ones before, only the summary goes along
            assert "part1.js" in first and "part1.js" not in second and "port 8443" in second
            assert all(request.tools == [] and request.model_id == "m" for request in model.asked)
        everything = await chat.store.get_all_messages(chat.session.id, include_archived=True)
        assert len(everything) == 2 + 2 * 25 and await chat.store.search_archive_fts(chat.session.id, "part3")
        calls = [c["id"] for m in last for c in m.get("tool_calls") or []]
        assert calls == [m["tool_call_id"] for m in last if m["role"] == "tool"]
    finally:
        await chat.store.close()


async def test_fast_compress_says_what_was_decided_in_the_steps(tmp_path: Path) -> None:
    chat = await Chat(tmp_path, 6_000, cloud=False).start(strategy="fast_compress")
    try:
        await chat.turn(1, "Write the shop.")
        for step in range(8):
            call = ToolCall(id=f"d{step}", name="run", arguments={"command": f"echo {step} {'part ' * 700}"})
            said = "The shop must always use port 8443 for payments." if step == 0 else ""
            await chat.store.append_message(chat.session.id, ChatMessage(role="assistant", content=said, tool_calls=[call]), 1)
            await chat.store.append_message(chat.session.id, ChatMessage(role="tool", name="run", tool_call_id=call.id, content="ok"), 1)
        out = await chat.archiver.put_away_steps(session=chat.session, layout=chat.layout, turn_index=1)
        assert (out.kind, out.summary_mode) == ("fast_compress", "fast") and "port 8443" in out.summary
        note = (await chat.store.get_active_messages(chat.session.id))[0].skill_note
        assert "Decisions & Constraints:\n- The shop must always use port 8443" in note
        assert note.count("Commands") == 1 and "Goal:" not in note  # nothing twice, and the question itself is in sight
    finally:
        await chat.store.close()


@pytest.mark.parametrize("how", ["stop", "failure"])
async def test_a_stopped_or_failed_summary_of_steps_loses_nothing(tmp_path: Path, how: str) -> None:
    chat = await Chat(tmp_path, 6_000, cloud=False).start(strategy="smart_compress")
    model, cancel = Working(steps=25, fail=how == "failure"), asyncio.Event()

    async def press_stop() -> None:
        cancel.set()
        await asyncio.sleep(5)

    if how == "stop":
        model.while_asked = press_stop
    try:
        events = await chat.ask(model, "Write 25 parts of the shop, one file each.", cancel=cancel)
        assert len(model.asked) == 1  # not again in this message
        uses = [row["summary_use"] for row in await chat.store.shortenings(chat.session.id)]
        assert uses[0].read_tokens > 100 and uses[0].estimated and uses[1:] == [None] * (len(uses) - 1)  # it was asked, all the same
        first = next(e.data for e in events if e.type == "rollover")
        kinds = [row["kind"] for row in await chat.compression()]
        note = next(m.skill_note for m in await chat.store.get_active_messages(chat.session.id) if m.role == "user")
        assert "part1.js" in note and "PUT AWAY TO SAVE ROOM" in note
        if how == "stop":
            assert events[-1].type == "aborted" and first["stopped"] and first["kind"] == "rollover" and kinds == ["archive"]
        else:
            assert events[-1].type == "done" and first["kind"] == "fast_compress" and "service is busy" in first["reason"]
            assert kinds[0] == "fast_compress" and set(kinds[1:]) == {"archive"}
    finally:
        await chat.store.close()


async def test_steps_that_stay_large_are_not_summed_up_after_every_step(tmp_path: Path) -> None:
    """The newest three steps always stay. When they alone nearly fill the chat, every new one crosses the limit again."""
    chat = await Chat(tmp_path, 4_000, cloud=False).start(strategy="smart_compress")
    model = Working(steps=20)
    try:
        events = await chat.ask(model, "Write 20 parts of the shop, one file each.")
        assert events[-1].type == "done" and sum(e.type == "rollover" for e in events) >= 5
        assert len(model.asked) == 1
    finally:
        await chat.store.close()


@pytest.mark.parametrize("long", [False, True], ids=["older messages", "steps"])
async def test_the_screen_says_that_the_model_sums_up_before_it_does(tmp_path: Path, long: bool) -> None:
    chat = await Chat(tmp_path, 6_000, cloud=False).start(strategy="smart_compress")
    model = Working(steps=12 if long else 0)
    try:
        if not long:
            await chat.long_history(8, in_job=False)
        events = await chat.ask(model, "Write 12 parts." if long else "And my last order?")
        told = [e.type if e.type == "rollover" else e.data["label"] for e in events if e.type in ("status", "rollover")]
        at = told.index("rollover")
        assert len(model.asked) == 1 and "summarizing older messages" in told[at - 1]
        assert sum("summarizing" in label for label in told) == 1  # and only then
    finally:
        await chat.store.close()


@pytest.mark.parametrize("settings", [RolloverMode.OFF, RolloverMode.ASK])
async def test_a_way_left_in_the_settings_is_no_choice_with_do_nothing(tmp_path: Path, settings: RolloverMode) -> None:
    """Chats of 0.9.3 and of the command line have no choice of their own. They would go on asking the model."""
    chat = await Chat(tmp_path, 6_000, cloud=True).start()
    chat.cfg.rollover_mode, chat.cfg.auto_rollover_strategy = settings, "smart_compress"
    model = Scripted(away=True)
    try:
        out = await chat.shorten(await chat.long_history(8, in_job=False), model)
        assert model.asked == [] and out.kind == "rollover"
        chat.session = await chat.store.update_session_settings(chat.session.id, auto_rollover_strategy="smart_compress")
        assert strategy_of(chat.cfg, chat.session) == "smart_compress"  # what the user chose for this chat counts
    finally:
        await chat.store.close()


async def test_the_built_in_engine_loads_the_model_for_the_summary(tmp_path: Path) -> None:
    """The question loads it a moment later anyway. Without it, the first message after a start never was summed up."""
    chat = await Chat(tmp_path, 6_000, cloud=False).start(strategy="smart_compress")
    model = Scripted()
    model.manager = SimpleNamespace(status=lambda: SimpleNamespace(state="empty", model_id=""))  # type: ignore[attr-defined]
    try:
        out = await chat.shorten(await chat.long_history(8, in_job=False), model)
        assert out.kind == "compress" and [request.model_id for request in model.asked] == ["m"]
        # By the button, nothing is loaded only for that
        out = await chat.archiver.llm_compress(session=chat.session, layout=chat.layout, adapter=model)
        assert "no local model" in out.fallback_note and len(model.asked) == 1
    finally:
        await chat.store.close()


async def test_buttons_and_commands_are_recorded_as_not_automatic(tmp_path: Path) -> None:
    chat = await Chat(tmp_path, 6_000, cloud=False).start()
    model = Scripted()
    try:
        await chat.long_history(8, in_job=False)
        out = await chat.archiver.llm_compress(session=chat.session, layout=chat.layout, adapter=model)
        assert out.triggered and not out.automatic
        assert (await chat.compression())[-1] == {
            "kind": "smart_compress", "tokens_before": out.before_tokens, "tokens_after": out.after_tokens, "automatic": False,
        }
    finally:
        await chat.store.close()


async def test_a_shortening_without_an_archive_record_counts_too(tmp_path: Path) -> None:
    """A Smart Compress with only a wish for the summary puts nothing away, and long results of tools go to a file."""
    chat = await Chat(tmp_path, 6_000, cloud=False).start()
    try:
        await chat.turn(1, "What is port 8443 for?", answer="It is for payments, as we decided.")
        out = await chat.archiver.llm_compress(session=chat.session, layout=chat.layout, adapter=Scripted(), focus="ports")
        assert out.triggered and out.chunk is None
        assert await chat.compression() == [
            {"kind": "smart_compress", "tokens_before": out.before_tokens, "tokens_after": out.after_tokens, "automatic": False}
        ]
        record = await build_analytics(chat.store, chat.session)
        assert record.context_compressions.value == 1 and record.compressions.by_kind["smart_compress"] == 1
    finally:
        await chat.store.close()


async def test_long_results_shortened_inside_one_message_are_recorded(tmp_path: Path) -> None:
    chat = await Chat(tmp_path, 6_000, cloud=False).start()
    try:
        events = await chat.ask(Working(steps=9, name="read"), "Read the nine files.", output="a line of {id} with a value\n" * 110)
        told = [e.data for e in events if e.type == "rollover"]
        assert told and all(d["automatic"] and d["kind"] == "rollover" for d in told)
        assert await chat.compression() == [
            {"kind": "archive", "tokens_before": d["before_tokens"], "tokens_after": d["after_tokens"], "automatic": True} for d in told
        ]
        found = (await build_analytics(chat.store, chat.session)).compressions
        assert (len(found.events), found.automatic, found.by_kind["archive"]) == (len(told), len(told), len(told))
        assert found.tokens_before.value == sum(d["before_tokens"] for d in told)
    finally:
        await chat.store.close()


def test_one_budget_shares_out_the_whole_window() -> None:
    budget = split(30_000, 8_400, 40_000)
    parts = (
        budget.system, budget.skills, budget.retrieved_code, budget.memory, budget.requirements, budget.task_state,
        budget.recent_turns, budget.kept_tool_results, budget.kept_thought_letters // 4,
    )
    assert sum(parts) == budget.chat == 30_000 and budget.reserved_output == 10_000
    assert budget.memory == 250 and budget.skills == 5 * 350 and budget.retrieved_code == 1_500
    tiny = split(2_000, 1_333, 4_096)
    assert tiny.memory == 100 and tiny.reserved_output == 2_096 and all(p >= 0 for p in vars(tiny).values() if isinstance(p, int))
    for small in (tiny, split(3_072, 2_048, 4_096), split(6_144, 2_800, 8_192), split(9_000, 2_800, 12_000)):
        parts = (
            small.system, small.skills, small.retrieved_code, small.memory, small.requirements, small.task_state,
            small.recent_turns, small.kept_tool_results, small.kept_thought_letters // 4,
        )
        assert sum(parts) == small.chat and small.small and small.kept_tool_results >= small.chat // 4
    # As before the budget: the answer gets the rest of the window, and never less than 512 tokens
    assert budget.room_for_answer(30_000) == 40_000 - 30_000 - 128 and budget.room_for_answer(39_900) == 512
    assert split(30_000, 8_400, None).room_for_answer(30_000) is None and split(30_000, 8_400, 300).window is None
    assert budget.fits(39_000) and not budget.fits(39_500)


def test_the_shares_only_count_in_a_small_window() -> None:
    """Nothing gets smaller than before where there is room, also when the user keeps the chats short."""
    for normal in (split(10_000, 2_800, 16_384), split(10_000, 2_800, None), split(96_000, 26_880, 128_000), split(4_000, 2_666, 128_000)):
        assert not normal.small and normal.limit(normal.requirements) is None and normal.limit(normal.memory, 250) == 250
    small = split(3_072, 2_048, 4_096)
    assert small.limit(small.requirements) == 153 and small.limit(small.memory, 250) == 153 and small.limit(small.skills) == 307
    card = "Requirements:\n" + "\n".join(f"- R{n} [open] The page number {n} has a title of its own" for n in range(1, 40))
    assert whole_lines(card, None, "- more") == card
    cut = whole_lines(card, 100, "- more").splitlines()
    assert cut[0] == "Requirements:" and cut[-1] == "- more" and 2 < len(cut) < 12 and all(line in card for line in cut[:-1])
    assert whole_lines("Head\n" + "a very long line of words " * 40, 20) == ""  # a heading alone says nothing


async def _first_question(chat: Chat, window: int) -> Turn:
    """The first question of a chat with much of everything, as far as its prompt is put together."""
    for n in range(14):
        fact = f"The user wants the screen number {n} of the shop to show the price, the tax and the total in large letters"
        await chat.store.upsert_memory(scope="global", category="preference", content=fact, source_session_id="", pinned=n % 2 == 0)
    loop = AgentLoop(config=chat.cfg, layout=chat.layout, store=chat.store, adapter=Scripted())
    text = (
        "1. Fix the crash in the shop when the database query for the orders of one customer has no rows at all\n"
        "2. Add a dark mode page with responsive css and a menu that opens on the left side of a small phone\n"
        "3. Write unit tests for the login form with its password check and for the form to create an account\n"
        "4. Create a docker file and a pipeline that deploys the app to the server of the shop every night\n"
        "5. Add a users table with a migration and a foreign key to the orders and to the list of addresses\n"
        "6. Update the readme with how to install and start it on Windows, on a Mac and on a Linux computer"
    )
    turn = Turn(loop=loop, session=chat.session, user_text=text, context_length=window)
    for phase in run_module._BEGINNING:
        work = phase(turn)
        if inspect.isawaitable(work):
            await work
        else:
            async for _ in work:
                pass
    return turn


async def test_every_part_of_the_prompt_keeps_to_its_share(tmp_path: Path) -> None:
    sizes = {}
    for window in (32_768, 4_096):
        (tmp_path / str(window)).mkdir()
        chat = await Chat(tmp_path / str(window), 10_000, cloud=False).start()
        try:
            turn = await _first_question(chat, window)
        finally:
            await chat.store.close()
        skills = [r for r in turn.routed if r.skill.name in turn.emitted_skill.split(",")]
        tasks = turn.skill_note[turn.skill_note.index(TASKS_HEAD) :]
        assert "\n6. Update the readme" in tasks and "Done: 1" in tasks  # every task keeps its number
        # What is shared out here is what the model reads
        assert turn.pinned_memory_block and tasks in turn.note_for_question() and turn.matched_memory_block in turn.note_for_question()
        memory = estimate_tokens(turn.pinned_memory_block) + estimate_tokens(turn.matched_memory_block)
        sizes[window] = (memory, estimate_tokens(tasks), sum(estimate_tokens(r.injected_block) for r in skills[1:]))
    share = turn.budget
    assert (share.memory, share.task_state, share.skills) == (153, 153, 307)
    assert all(size <= most for size, most in zip(sizes[4_096], (153, 153, 307), strict=True)), sizes
    assert all(size > most for size, most in zip(sizes[32_768], (153, 153, 307), strict=True)), sizes  # there is room for all of it


@pytest.mark.parametrize("window", [4_096, 32_768])
async def test_the_requirements_below_a_summary_keep_to_their_share(tmp_path: Path, window: int) -> None:
    chat = await Chat(tmp_path, 10_000, cloud=False).start()
    try:
        path = RuleBook.path_of(chat.layout, chat.session.id)
        book = RuleBook.load(path)
        book.take_goal("\n".join(f"- The page number {n} must have a title of its own and a link to the next page" for n in range(1, 31)))
        assert len(book.rules) == 30
        await chat.turn(1, "Build the pages.", answer="They are built, and port 8443 is used.")
        out = await chat.archiver.fast_compress(session=chat.session, layout=chat.layout, focus="pages", context_length=window)
        card = out.summary[out.summary.index(REQUIREMENTS_HEAD) :]
        if window == 4_096:
            assert estimate_tokens(card) <= 153 and "- R1 " in card and "- R30 " not in card and path.name in card.splitlines()[-1]
        else:
            assert card == RuleBook.load(path).card()
    finally:
        await chat.store.close()


@pytest.mark.parametrize(("window", "whole"), [(4_096, 1), (32_768, 2)])
async def test_a_small_window_keeps_only_the_newest_large_result(tmp_path: Path, window: int, whole: int) -> None:
    limit = 3_000
    chat = await Chat(tmp_path, limit, cloud=False).start()
    model = Working(steps=5, name="read")
    try:
        await chat.ask(model, "Read the five files.", output="a line of {id} with a value\n" * 75, context=window)
        results = [m["content"] for m in model.questions[-1].messages if m["role"] == "tool"]
        assert sum("a line of" in text for text in results) == whole
        assert "a line of c5" in results[-1]
    finally:
        await chat.store.close()


def test_the_budget_keeps_what_was_set_before() -> None:
    cfg = HarnessConfig(soft_token_cap=100_000)
    session = SimpleNamespace(provider=ProviderType.LM_STUDIO, active_model_id="m", preserve_thinking=False)
    budget = context_budget(cfg, 128_000, session)  # type: ignore[arg-type]
    assert (budget.chat, budget.floor) == chat_limits(cfg, 128_000) == (96_000, 26_880)
    assert budget.window == 128_000 and budget.reserved_output == 32_000
    assert budget.kept_thought_letters == letters_for(session, 96_000) == 16_000  # type: ignore[arg-type]
    assert letters_for(session, 9_000) == 3_000  # type: ignore[arg-type]
    keeps = SimpleNamespace(provider=ProviderType.LM_STUDIO, active_model_id="m", preserve_thinking=True)
    assert letters_for(keeps, 96_000) == 0  # type: ignore[arg-type]


@pytest.mark.parametrize("mode", [RolloverMode.OFF, RolloverMode.ASK, RolloverMode.AUTO])
async def test_do_nothing_says_when_the_model_cannot_take_another_question(mode: RolloverMode) -> None:
    ended: list[str] = []

    async def end_with_error(message: str) -> Any:
        ended.append(message)
        return SimpleNamespace(type="error", data={"message": message})

    turn = SimpleNamespace(
        session=SimpleNamespace(rollover_mode=mode), long_from=6_000, shorten_to=1_680, context_length=8_192,
        prompt_size=8_000, end_with_error=end_with_error,
    )
    events = [e async for e in make_sure_it_fits(turn)]  # type: ignore[arg-type]
    if mode == RolloverMode.AUTO:
        assert not events  # the chat is shortened, and the app does not stop it
    else:
        assert events and "8,000 of 8,192" in ended[0] and ("Do nothing" in ended[0]) == (mode == RolloverMode.OFF)
    turn.prompt_size = 5_000
    assert [e async for e in make_sure_it_fits(turn)] == []  # type: ignore[arg-type]


@pytest.mark.parametrize("mode", [RolloverMode.ASK, RolloverMode.OFF])
async def test_the_reminder_comes_once_when_the_limit_is_passed(tmp_path: Path, mode: RolloverMode) -> None:
    """Also in the middle of a long message, which before went on without a word until the model could hold no more."""
    chat = await Chat(tmp_path, 6_000, cloud=False).start(mode)
    model = Working(steps=25)
    try:
        events = await chat.ask(model, "Write 25 parts of the shop, one file each.", context=8_192)
        reminders = [n for n, e in enumerate(events) if e.type == "rollover"]
        assert [events[n].data["kind"] for n in reminders] == (["suggested"] if mode == RolloverMode.ASK else [])
        if reminders:
            assert "/compress" in events[reminders[0]].data["reason"]
            assert sum(e.type == "tool_result" for e in events[: reminders[0]]) >= 3  # not at the first step
        assert events[-1].type == "error" and events[-1].data["context_full"] and "8,192" in events[-1].data["message"]
        assert model.asked == [] and await chat.compression() == []
    finally:
        await chat.store.close()


@pytest.mark.parametrize("mode", ["ask", "off"])
async def test_a_long_job_asks_when_the_chat_is_full(tmp_path: Path, mode: str) -> None:
    """Three tries would all end in the same way, and nobody may be there to see the reminder."""

    def write(n: int) -> Any:
        return edit(f"p{n}.js", "\n".join(f"const part_{n}_{i} = {i};" for i in range(90)))

    async with JobServer(tmp_path, soft_token_cap=6_000, verify_after_edit=False) as server:
        server.id = await server.new_session(rollover_mode=mode)
        await server.plan("Build a shop with all its pages.", ("Write the shop", "Write all pages of the shop, one file each."))
        asked = len(server.model.requests)
        server.model.script += [write(n) for n in range(25)]
        told = events_of(await server.post("/run", engine_context_length=8_192))
        job = await server.job()
        assert job["status"] == "paused" and [(t["status"], t["tries"]) for t in job["tasks"]] == [("open", 0)]
        assert "Paused at task 1" in job["note"] and "Archive or compress" in job["note"] and "8,192" in job["note"]
        assert sum(kind == "job_task" for kind, _ in told) == 1 and len(server.model.requests) - asked < 25
        assert [d["kind"] for kind, d in told if kind == "rollover"][-1] == "suggested"  # with the three ways as buttons
        assert "p3.js" in server.files()  # the work so far stays

        done = (await server.http.post(f"/sessions/{server.id}/compress", json={"mode": "fast", "context_length": 8_192})).json()
        assert done["triggered"] and done["after_tokens"] < done["before_tokens"]
        server.model.script[:] = ["All pages are written."]
        read = len(server.model.requests)
        await server.post("/run", engine_context_length=8_192)
        assert (await server.job())["status"] == "done"
        # The task goes on with the summary the user asked for
        assert "p3.js" in str(server.model.requests[read].messages[0]["content"]) + str(server.model.requests[read].messages[1]["content"])


async def test_settings_and_a_chat_take_the_fifth_choice(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=ws, global_config_dir=tmp_path / ".global")
    app = create_app(cfg, adapter_overrides={ProviderType.LM_STUDIO: Scripted()})
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            patched = (await client.patch("/settings", json={"auto_rollover_strategy": "smart_compress"})).json()
            assert patched["auto_rollover_strategy"] == "smart_compress"
            assert (await client.patch("/settings", json={"auto_rollover_strategy": "think_harder"})).status_code == 422
            made = (
                await client.post(
                    "/sessions",
                    json={"workspace_root": str(ws), "provider": "lmstudio", "active_model_id": "m", "auto_rollover_strategy": "fast_compress"},
                )
            ).json()
            assert made["auto_rollover_strategy"] == "fast_compress"
            changed = (
                await client.patch(f"/sessions/{made['id']}", json={"rollover_mode": "auto", "auto_rollover_strategy": "smart_compress"})
            ).json()
            assert changed["auto_rollover_strategy"] == "smart_compress" and changed["rollover_mode"] == "auto"
            old_way = (await client.post("/sessions", json={"workspace_root": str(ws), "provider": "lmstudio", "active_model_id": "m"})).json()
            assert old_way["auto_rollover_strategy"] == ""
