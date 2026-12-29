"""What stays when a chat gets shorter: the task of the user word for word, the newest steps, and a true display."""

from collections.abc import AsyncIterator, Awaitable, Callable
import json
from pathlib import Path
from typing import Any

import pytest

from harnass.config import HarnessConfig, ProviderType, RolloverMode
from harnass.engine.archive import ChunkArchiver, build_archive_manifest, chat_limits, user_words
from harnass.engine.compress import _size_of_summary, build_fast_summary, build_pre_shrink_digest, steps_done
from harnass.engine.dialects import SHORT_THOUGHT
from harnass.engine.loop import AgentLoop
from harnass.engine.prompt import PromptAssembler, estimate_messages_tokens, estimate_tokens
from harnass.models import ArchiveChunkRecord, ChatMessage, RolloverOutcome, SessionInfo, StoredMessage, ToolCall, ToolExecutionResult
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.storage import SessionStore, WorkspaceLayout

RULES = ["24 x 18 metres", "1.10 m wide", "9 km/h", "radius of 1.5 m", "100 litres", "95 percent", "test key", "node --test"]
TASK = "Build a lawn mower simulator.\n" + "\n".join(f"- Rule {n}: {rule}, and nothing else." for n, rule in enumerate(RULES))


class Model(BaseProviderAdapter):
    """Answers with a fixed text, and remembers what it was asked."""

    def __init__(self, text: str = "Goal:\n- go on\n\nOpen / Next:\n- the engine sound", away: bool = False) -> None:
        self.text, self.away, self.asked = text, away, list[ProviderRequest]()

    async def list_models(self) -> list[Any]:
        return []

    async def health_check(self) -> bool:
        return True

    def is_away(self, model_id: str) -> bool:
        return self.away

    async def stream_chat(self, request: ProviderRequest, cancel_event: Any = None) -> AsyncIterator[ProviderStreamChunk]:
        self.asked.append(request)
        yield ProviderStreamChunk(content_delta=self.text)


class Chat:
    """A chat in Code mode with the task above and a lot of work after it."""

    def __init__(self, tmp_path: Path, limit: int) -> None:
        self.cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / ".global", soft_token_cap=limit)
        self.layout = WorkspaceLayout(tmp_path, self.cfg.global_config_dir)
        self.layout.ensure_initialized()
        self.store = SessionStore(self.layout.sessions_db_path)
        self.archiver = ChunkArchiver(config=self.cfg, store=self.store)
        self.session: SessionInfo

    async def start(self, *, chat_only: bool = False) -> "Chat":
        await self.store.initialize()
        self.session = await self.store.create_session(
            workspace_root=self.layout.workspace_root, provider=ProviderType.OPENAI_COMPAT, active_model_id="m",
            rollover_mode=RolloverMode.AUTO, chat_only=chat_only,
        )  # fmt: skip
        return self

    async def turn(self, number: int, text: str, steps: int = 0, answer: str = "") -> None:
        async def add(**message: Any) -> None:
            await self.store.append_message(self.session.id, ChatMessage(**message), number)

        await add(role="user", content=text)
        for step in range(steps):
            code = "\n".join(f"const part_{number}_{step}_{i} = {i};" for i in range(60))
            call = ToolCall(id=f"c{number}_{step}", name="run", arguments={"command": f"cat > part{step}.js <<'X'\n{code}\nX"})
            await add(role="assistant", content="", tool_calls=[call])
            await add(role="tool", name="run", tool_call_id=call.id, content="done")
        if answer:
            await add(role="assistant", content=answer)

    async def prompt(self) -> tuple[str, list[dict[str, Any]]]:
        """What the model would read with the next question."""
        self.session = await self.store.get_session(self.session.id) or self.session
        rows = await self.store.get_active_turns(self.session.id, use_compact=True)
        chunks = await self.store.list_archive_chunks(self.session.id)
        manifest = build_archive_manifest(chunks, chat_only=self.session.chat_only, long_from=chat_limits(self.cfg, None)[0])
        basis = PromptAssembler.basis(self.cfg, self.layout, self.session)
        messages = PromptAssembler.assemble(**basis, active_messages=[r.message for r in rows], archive_manifest=manifest).messages
        assert_pairs(messages)
        return "\n".join(str(m["content"]) for m in messages), messages


def assert_pairs(messages: list[dict[str, Any]]) -> None:
    """Every call has its answer right behind it, or strict services refuse the question."""
    calls = [c["id"] for m in messages for c in m.get("tool_calls") or []]
    assert calls == [m["tool_call_id"] for m in messages if m["role"] == "tool"]


Way = Callable[[Chat, Model], Awaitable[RolloverOutcome]]


async def by_itself(chat: Chat, _model: Model) -> RolloverOutcome:
    return await chat.archiver.compress_turns(session=chat.session, layout=chat.layout, protect_turn_index=4)


async def archive(chat: Chat, _model: Model) -> RolloverOutcome:
    return (await chat.archiver.archive_turns(session=chat.session, layout=chat.layout, force=True))[0]


async def fast(chat: Chat, _model: Model) -> RolloverOutcome:
    return await chat.archiver.fast_compress(session=chat.session, layout=chat.layout)


async def smart(chat: Chat, model: Model) -> RolloverOutcome:
    return await chat.archiver.llm_compress(session=chat.session, layout=chat.layout, adapter=model)


@pytest.mark.parametrize("limit", [10_000, 100_000])
@pytest.mark.parametrize("way", [by_itself, archive, fast, smart])
async def test_the_rules_of_the_user_survive_every_way(tmp_path: Path, way: Way, limit: int) -> None:
    chat = await Chat(tmp_path, limit).start()
    await chat.turn(1, TASK, steps=limit // 1_000, answer="The first files are written.")
    await chat.turn(2, "continue", steps=limit // 1_000, answer="The mower drives now.")
    await chat.turn(3, "ok continue", steps=limit // 1_000, answer="The grass can be cut. Next is the sound.")
    await chat.turn(4, "The bag must hold 120 litres, not 100.")
    before = await chat.prompt()
    outcome = await way(chat, Model())
    text, messages = await chat.prompt()
    await chat.store.close()

    assert outcome.triggered and outcome.after_tokens <= chat_limits(chat.cfg, None)[1] < outcome.before_tokens
    assert [rule for rule in RULES if rule not in text] == []
    assert "120 litres" in text and text.index("100 litres") < text.index("120 litres")
    assert "Next is the sound" in text  # or "go on" would mean nothing
    assert "ok continue" not in text or limit == 100_000
    assert estimate_messages_tokens(messages, []) < estimate_messages_tokens(before[1], [])
    # The display shows what the chat is made of now
    parts = outcome.context_breakdown.model_dump() if outcome.context_breakdown else {}
    assert sum(v for k, v in parts.items() if k != "free_tokens") == outcome.after_tokens
    assert parts["free_tokens"] == limit - outcome.after_tokens


@pytest.mark.parametrize(("floor", "retained"), [(933, []), (2_800, ["c2_16", "c2_17", "c2_18", "c2_19"])])
async def test_one_huge_message_can_be_made_shorter_and_a_small_chat_stays(tmp_path: Path, floor: int, retained: list[str]) -> None:
    chat = await Chat(tmp_path, 10_000).start()
    chat.cfg.rollover_floor_tokens = floor
    await chat.turn(1, TASK, answer="Fine, I begin.")
    for way in (archive, fast, smart):
        model = Model()
        outcome = await way(chat, model)
        assert not outcome.triggered and not model.asked and outcome.before_tokens == outcome.after_tokens
    await chat.turn(2, "Now build it.", steps=20, answer="It drives. The sound is missing.")
    outcome = await smart(chat, Model())
    text, messages = await chat.prompt()
    await chat.store.close()
    assert outcome.triggered and outcome.after_tokens <= floor and len(messages) == 3 + 2 * len(retained)
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == retained
    assert [messages[1]["content"], messages[-1]["content"]] == ["Now build it.", "It drives. The sound is missing."]
    assert TASK in text


async def test_the_model_gets_no_room_to_think_about_a_summary(tmp_path: Path) -> None:
    """Sarvam's model thought for 12,000 tokens, wrote nothing, and that cost money."""
    asked = []
    for away in (False, True):
        chat = await Chat(tmp_path / str(away), 100_000).start()
        for number in range(1, 5):
            await chat.turn(number, f"{TASK} {number}", steps=30, answer="\n".join(f"Step {i}: always keep part {i}." for i in range(80)))
        model = Model(away=away)
        assert (await smart(chat, model)).summary_mode == "llm"
        asked.append(model.asked[0])
        await chat.store.close()
    for request in asked:
        # One short thought is allowed, because some models go on thinking without end when they get none
        off = {"chat_template_kwargs": {"enable_thinking": False}, "thinking_budget_tokens": SHORT_THOUGHT}
        assert request.extra_body == off and request.session_id
    small, large = (estimate_messages_tokens(r.messages, []) for r in asked)
    assert small < 2_300 and 3 * small < large < 14_000  # a service reads fast, so it may see more
    assert [r.max_tokens for r in asked] == [450, 1_600]


def part(turn: int, *said: str, kind: str = "rollover", **meta: Any) -> ArchiveChunkRecord:
    return ArchiveChunkRecord(
        session_id="s", chunk_name=f"chunk_{turn}.md", kind=kind, turn_start=turn, turn_end=turn,
        file_path=f"/w/.harness/sessions/s/archive/chunk_{turn}.md", line_count=9, summary="x",
        said=[(turn, text) for text in said], metadata=meta,
    )  # fmt: skip


def test_the_words_of_the_user_and_the_room_for_them() -> None:
    task, later = "Task: " + "rule number seven, " * 200, "Use port 8443 from now on."
    parts = [part(1, task), part(2, "ok, go on please", "thanks!"), part(3, "note " * 300), part(4, later)]
    words = user_words(parts, 2_000)
    assert task.strip() in words and later in words and "go on please" not in words and "thanks" not in words
    # With little room, the task gets most of it, says where the rest is, and the newest message is there in full
    tight = user_words(parts, 400)
    assert estimate_tokens(tight) < 440 and tight.count("rule number seven") > 25 and later in tight
    assert "the rest is in `.harness/sessions/s/archive/chunk_1.md`" in tight
    assert user_words(parts, 200) == ""  # a tiny chat needs the room for other things
    # A task that is finished does not count any more
    assert user_words([*parts, part(5, "x y z", kind="checkpoint"), part(6, later)], 2_000).count("(message") == 1
    # In a small chat without files, the headlines have to do
    assert "WORD FOR WORD" not in build_archive_manifest(parts, chat_only=True, long_from=10_000)
    assert "WORD FOR WORD" in build_archive_manifest(parts, chat_only=True, long_from=100_000)


def test_in_a_very_long_chat_the_old_rules_stay() -> None:
    """With a million tokens, only the newest messages fitted, and the model no longer saw what had been agreed before."""
    parts = [part(1, "Build a shop.")]
    for number in range(2, 402):
        rule = f" The limit of part {number} must always be {number * 7}." if number % 4 == 0 else ""
        parts.append(part(number, f"Now have a look at part {number}. {'It is about the orders. ' * 6}{rule}"))
    words = user_words(parts, 6_000)
    assert estimate_tokens(words) < 6_200
    assert all(f"The limit of part {n} must always be {n * 7}." in words for n in range(4, 402, 4))
    assert "(message 1) Build a shop." in words and "(message 8, only its rules) The limit of part 8 must always be 56." in words
    assert "(message 401) Now have a look at part 401. It is about the orders." in words  # the newest ones are whole
    everything = user_words(parts[:20], 6_000)
    assert "only its rules" not in everything and everything.count("(message") == 20


def stored(number: int, role: str, text: str) -> StoredMessage:
    return StoredMessage(id=number + 1, session_id="s", turn_index=number // 2, message=ChatMessage(role=role, content=text))


def test_the_summary_is_about_the_whole_chat() -> None:
    """The model only got to see the newest part, at most 12,000 tokens, however long the chat was."""
    rows = []
    for number in range(400):
        text = "\n".join(f"I look at line {i} of file {number}." for i in range(30)) + f"\nI decided that port {8000 + number} is right."
        rows += [stored(2 * number, "user", f"Go on with file {number}."), stored(2 * number + 1, "assistant", text)]
    digest = build_pre_shrink_digest(rows, max_tokens=12_000, detail=4)
    seen = [n for n in range(400) if f"port {8000 + n} is right" in digest]
    assert estimate_tokens(digest) <= 12_000
    assert all(sum(n // 50 == part for n in seen) >= 8 for part in range(8))  # something of every eighth
    assert digest.startswith("[t0 U] Go on with file 0.")
    # When all fits in short, the newest messages are told in more detail
    few = build_pre_shrink_digest(rows[-40:], max_tokens=2_000, detail=4)
    assert all(f"port {8000 + n} is right" in few for n in range(380, 400))
    assert "line 12 of file 399." in few and "line 12 of file 380." not in few


def test_how_much_a_model_reads_of_a_long_chat() -> None:
    def size(tokens: int, away: bool, context: int | None) -> tuple[int, int, int]:
        rows = [stored(0, "assistant", "word " * tokens)]
        assert 0.8 * tokens < sum(estimate_tokens(r.message.content) for r in rows) < 1.4 * tokens
        return _size_of_summary(rows, away, context)

    assert size(900_000, False, 1_048_576) == (1_800, 320, 450)  # a model on this computer is slow
    assert size(80_000, True, 128_000) == (12_000, 900, 1_600)
    read, words, _ = size(900_000, True, 1_048_576)
    assert 40_000 < read <= 60_000 and words == 1_500
    assert size(900_000, True, 128_000)[0] == 128_000 // 3  # it has to fit into the model
    assert size(900_000, True, None)[0] == 12_000


async def test_fast_compress_keeps_to_the_size_that_was_chosen(tmp_path: Path) -> None:
    """By itself, it cut a chat of a million tokens down to 9,000, although 280,000 were set. The command may do that."""
    left = {}
    for way in ("archive", "fast_compress"):
        chat = await Chat(tmp_path / way, 40_000).start()
        chat.cfg.auto_rollover_strategy = way
        for number in range(1, 24):
            await chat.turn(number, f"Task {number}", answer="An answer about the orders of the shop. " * 230)
        out = await chat.archiver.compress_turns(session=chat.session, layout=chat.layout)
        left[way] = out.after_tokens
        assert out.triggered and out.kind == ("rollover" if way == "archive" else "fast_compress")
        await chat.store.close()
    assert 5_000 < left["archive"] < 12_000 and abs(left["fast_compress"] - left["archive"]) < 1_500


def test_how_short_a_long_chat_gets() -> None:
    def limits(cap: int, floor: int = 2_800, context: int | None = None) -> tuple[int, int]:
        return chat_limits(HarnessConfig(soft_token_cap=cap, rollover_floor_tokens=floor), context)

    assert limits(10_000) == (10_000, 2_800)
    assert limits(100_000) == (100_000, 28_000)  # and not 2,800
    assert limits(100_000, context=128_000) == (96_000, 26_880)
    assert limits(100_000, floor=5_000) == (100_000, 5_000)  # the user chose this
    assert limits(2_000) == (2_000, 1_333)


async def test_old_steps_of_a_message_in_progress_are_put_away(tmp_path: Path) -> None:
    """One message with forty written files grew to three times the limit, because only results were shortened."""

    class Writer(Model):
        async def stream_chat(self, request: ProviderRequest, cancel_event: Any = None) -> AsyncIterator[ProviderStreamChunk]:
            self.asked.append(request)
            n = len(self.asked)
            if n > 40:
                yield ProviderStreamChunk(content_delta="All files are written.")
                return
            code = "".join(f"const value_{n}_{i} = {i}; // a line of file {n}\n" for i in range(60))
            call = {"name": "run", "arguments": json.dumps({"command": f"cat > file{n}.js <<'X'\n{code}X"})}
            yield ProviderStreamChunk(tool_call_deltas=[{"index": 0, "id": f"c{n}", "function": call}])

    chat = await Chat(tmp_path, 10_000).start()
    model = Writer()
    loop = AgentLoop(config=chat.cfg, layout=chat.layout, store=chat.store, adapter=model)

    async def run(call: ToolCall) -> ToolExecutionResult:
        return ToolExecutionResult(tool_call_id=call.id, tool_name=call.name, ok=True, output="done")

    loop.tool_handlers["run"] = run
    events = [e async for e in loop.run_turn(session=chat.session, user_text=TASK, engine_context_length=128_000)]
    everything = await chat.store.get_all_messages(chat.session.id, include_archived=True)
    found = await chat.store.search_archive_fts(chat.session.id, "file3")
    await chat.store.close()

    assert events[-1].type == "done" and len(model.asked) == 41
    assert max(estimate_messages_tokens(r.messages, r.tools) for r in model.asked) <= 11_000
    for request in model.asked:
        assert_pairs(request.messages)
        assert all(rule in request.messages[1]["content"] for rule in RULES)
    task = model.asked[-1].messages[1]["content"]
    assert task.count("PUT AWAY TO SAVE ROOM") == 1 and "file30.js" in task and "file40.js" not in task
    assert len(everything) == 82 and found  # nothing is lost, and it can be found again


def test_what_a_summary_says_about_the_work() -> None:
    def row(i: int, **message: Any) -> Any:
        return type("Row", (), {"id": i, "turn_index": 1, "message": ChatMessage(**message)})()

    def step(i: int, name: str, result: str, **arguments: str) -> list[Any]:
        call = ToolCall(id=f"c{i}", name=name, arguments=arguments)
        return [row(i, role="assistant", content="", tool_calls=[call]), row(i, role="tool", tool_call_id=call.id, content=result)]

    rows = [
        row(0, role="user", content="Never use a library."),
        row(1, role="assistant", content="Let me fix the version of the loop.\nActually, I must change it.\nIn the compact version:\nWe decided to keep port 8443."),
        *step(2, "write", "ok", path="a.js", new="x"),
        *step(3, "run", "ok", command="cat > src/b.js <<'X'\nline\nX"),
        *step(4, "run", "ERROR: SyntaxError: Missing initializer", command="node --check\n   src/b.js"),
    ]
    summary = build_fast_summary(rows)
    assert "Never use a library" in summary and "port 8443" in summary
    assert "Let me fix" not in summary.split("Key Facts")[0] and "In the compact version" not in summary.split("Key Facts")[0]
    assert "`node --check src/b.js` (ERR)" in summary
    done = "\n".join(steps_done(rows))
    assert "a.js, src/b.js" in done and "`node --check src/b.js` (failed)" in done and "Missing initializer" in done


@pytest.mark.parametrize("how", ["archive", "fast", "model"])
async def test_the_new_size_is_still_known_when_the_chat_is_opened_again(tmp_path: Path, how: str) -> None:
    chat = await Chat(tmp_path, 10_000).start()
    try:
        await chat.turn(1, TASK, steps=30, answer="Finished.")
        chat.session = await chat.store.update_session_settings(chat.session.id, last_prompt_tokens=76_000)
        given: dict[str, Any] = {"session": chat.session, "layout": chat.layout}
        if how == "archive":
            done = await chat.archiver.compress_turns(**given, force=True)
        elif how == "fast":
            done = await chat.archiver.fast_compress(**given)
        else:
            done = await chat.archiver.llm_compress(**given, adapter=Model())
        now = await chat.store.get_session(chat.session.id)
        assert done.triggered and 0 < done.after_tokens < 5_000
        assert now and now.last_prompt_tokens == done.after_tokens
    finally:
        await chat.store.close()  # or the test program would never end


@pytest.mark.parametrize("way", [archive, fast, smart])
async def test_manual_shortening_uses_the_full_local_floor(tmp_path: Path, way: Way) -> None:
    chat = await Chat(tmp_path, 10_000).start()
    try:
        chat.session = await chat.store.update_session_settings(chat.session.id, provider=ProviderType.LM_STUDIO)
        await chat.turn(1, TASK, steps=3, answer="Part one is ready.")
        # A single small exchange under 2,800 needs no work, even when it exceeds 933.
        model = Model()
        first = await way(chat, model)
        assert 933 < first.before_tokens < 2_800
        assert not first.triggered and not model.asked
        await chat.turn(2, "Check the rest.", steps=20, answer="All checks passed.")
        done = await way(chat, model)
        assert done.triggered and 2_200 < done.after_tokens <= 2_800
        assert not done.kept_reason
        text, messages = await chat.prompt()
        assert TASK in text and messages[-1]["content"] == "All checks passed."
        assert messages[-2]["tool_call_id"] == "c2_19"
    finally:
        await chat.store.close()


@pytest.mark.parametrize("way", [archive, fast, smart])
async def test_two_calls_and_both_results_stay_together(tmp_path: Path, way: Way) -> None:
    chat = await Chat(tmp_path, 100_000).start()
    try:
        await chat.turn(1, TASK)
        for step in range(12):
            calls = [ToolCall(id=f"c{step}_{n}", name="read", arguments={"path": f"{n}.js"}) for n in range(2)]
            await chat.store.append_message(chat.session.id, ChatMessage(role="assistant", tool_calls=calls), 1)
            for call in calls:
                result = ChatMessage(role="tool", name="read", tool_call_id=call.id, content=f"{call.id} " + "line " * 400)
                await chat.store.append_message(chat.session.id, result, 1)
        await chat.store.append_message(chat.session.id, ChatMessage(role="assistant", content="Read both files."), 1)
        result = await way(chat, Model())
        assert result.triggered and result.after_tokens <= 6_000
        # Inspect the stored rows first. Prompt assembly can synthesize missing tool results.
        rows = await chat.store.get_all_messages(chat.session.id, include_archived=True)
        assert len(rows) == 38 and not rows[0].is_archived and not rows[-1].is_archived
        boundary, remainder = divmod(result.archived_messages, 3)
        assert not remainder and 0 < boundary < 12
        for step in range(12):
            assistant, left, right = rows[1 + 3 * step:4 + 3 * step]
            assert {r.is_archived for r in (assistant, left, right)} == {step < boundary}
            assert [c.id for c in assistant.message.tool_calls] == [left.message.tool_call_id, right.message.tool_call_id]
        _, prompt = await chat.prompt()
        assert [m["tool_call_id"] for m in prompt if m["role"] == "tool"] == [
            f"c{step}_{n}" for step in range(boundary, 12) for n in range(2)
        ]
    finally:
        await chat.store.close()


@pytest.mark.parametrize("strategy", ["archive", "fast_compress"])
async def test_local_automatic_shortening_keeps_its_own_threshold_and_floor(tmp_path: Path, strategy: str) -> None:
    chat = await Chat(tmp_path, 40_000).start()
    try:
        chat.cfg.auto_rollover_strategy = strategy
        chat.session = await chat.store.update_session_settings(chat.session.id, provider=ProviderType.LM_STUDIO)
        assert chat_limits(chat.cfg, None, chat.session) == (40_000, 11_200)
        for number in range(1, 24):
            await chat.turn(number, f"Check order {number}.", answer="An answer about the orders of the shop. " * 230)
            if number == 12:
                before = await chat.archiver.compress_turns(session=chat.session, layout=chat.layout)
                assert 11_200 < before.before_tokens < 40_000 and not before.triggered
        await chat.turn(24, "What about my last order?")
        done = await chat.archiver.compress_turns(session=chat.session, layout=chat.layout, protect_turn_index=24)
        assert done.triggered and done.before_tokens > 40_000
        assert 6_000 < done.after_tokens <= 11_200
        assert (await chat.store.get_active_messages(chat.session.id))[-1].content == "What about my last order?"
    finally:
        await chat.store.close()
