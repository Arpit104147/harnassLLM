"""What stays when a chat gets shorter: the task of the user word for word, the newest steps, and a true display."""

from collections.abc import AsyncIterator, Awaitable, Callable
import json
from pathlib import Path
from typing import Any

import pytest

from harnass.config import HarnessConfig, ProviderType, RolloverMode
from harnass.engine.archive import ChunkArchiver, build_archive_manifest, chat_limits, user_words
from harnass.engine.compress import build_fast_summary, steps_done
from harnass.engine.dialects import SHORT_THOUGHT
from harnass.engine.loop import AgentLoop
from harnass.engine.prompt import PromptAssembler, estimate_messages_tokens, estimate_tokens
from harnass.models import ArchiveChunkRecord, ChatMessage, RolloverOutcome, SessionInfo, ToolCall, ToolExecutionResult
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


async def test_one_huge_message_can_be_made_shorter_and_a_small_chat_stays(tmp_path: Path) -> None:
    chat = await Chat(tmp_path, 10_000).start()
    await chat.turn(1, TASK, answer="Fine, I begin.")
    for way in (archive, fast, smart):
        model = Model()
        outcome = await way(chat, model)
        assert not outcome.triggered and not model.asked and outcome.before_tokens == outcome.after_tokens
    await chat.turn(2, "Now build it.", steps=20, answer="It drives. The sound is missing.")
    outcome = await smart(chat, Model())
    text, messages = await chat.prompt()
    await chat.store.close()
    assert outcome.triggered and outcome.after_tokens < 3_000 and len(messages) == 1
    assert "[YOUR LAST ANSWER]\nIt drives. The sound is missing." in text and "node --test" in text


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
