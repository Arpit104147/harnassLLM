"""What the app knows while it works on one message of the user. All phases of a turn share it."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import TYPE_CHECKING, Any

from harnass.engine.attempts import Attempts
from harnass.engine.context_budget import ContextBudget
from harnass.engine.parser import parse_model_output
from harnass.engine.progress import TurnProgress
from harnass.engine.reasoning_budget import Advice
from harnass.engine.prompt import AssembledPrompt, estimate_tokens
from harnass.engine.skills import RoutedSkill
from harnass.engine.worklog import WorklogManager
from harnass.models import (
    JOB_CHECK,
    JOB_TASK,
    TEST_CHECK,
    AnswerTiming,
    Attachment,
    ChatMessage,
    DocumentSource,
    MemoryNote,
    ModelDialect,
    ParsedModelOutput,
    RolloverOutcome,
    SessionInfo,
    StepRecord,
    StoredMessage,
    StreamEvent,
    ToolExecutionResult,
)
from harnass.providers.base import BaseProviderAdapter, EngineTiming, ProviderRequest, ProviderStreamChunk
from harnass.scrubber import SecretScrubber
from harnass.storage import SessionPaths, SessionStore, TranscriptLogger, WorkspaceLayout

if TYPE_CHECKING:  # they need the loop, which needs this module
    from harnass.config import HarnessConfig
    from harnass.engine.answer_tests import AnswerTests
    from harnass.engine.archive import ChunkArchiver
    from harnass.engine.chat_grounding import CalcCheck
    from harnass.engine.finish_checks import FinishChecks
    from harnass.engine.loop import AgentLoop
    from harnass.engine.second_look import Proof
    from harnass.models import ArchiveChunkRecord

# Why the app ended a message before the model was done. The user reads this below the answer
_STOP_REASONS = {
    "max_steps_per_turn": "Stopped after {steps} steps.",
    "circling": "Stopped, because it was going in circles.",
    "doom_loop_breaker": "Stopped, because the same error kept coming back.",
    "only_thought": "Stopped, because the model only thought and gave no answer.",
    "repeats": "Stopped, because the model wrote the same lines again and again.",
}
# Added to it when the app has done what it can
_ALSO_AFTER_A_FRESH_START = " It had a fresh start before that."


class Then(Enum):
    """What comes after a phase."""

    GO_ON = auto()  # the next phase
    NEXT_STEP = auto()  # the model is asked again
    END = auto()  # the message is finished


@dataclass
class Reply:
    """What has come back from the model in one step so far."""

    away: bool  # it comes from a service on the internet
    unread_tokens: int  # what the engine has to read first
    calls_as_code: bool  # a call that is written as code counts. In a plan and in Chat it is only an example
    raw_content_parts: list[str] = field(default_factory=list)
    api_thinking_parts: list[str] = field(default_factory=list)
    tool_deltas: list[dict[str, Any]] = field(default_factory=list)
    shown: str = ""  # what the user sees of it
    finish_reason: str | None = None
    looped: bool = False  # the brake stopped it, because it wrote the same again and again
    usage_prompt: int | None = None
    usage_completion: int | None = None
    usage_thinking: int | None = None
    usage_cached: int | None = None
    engine_timing: EngineTiming | None = None
    approx_out_chars: int = 0
    t_start: float = field(default_factory=time.perf_counter)
    t_first_token: float | None = None
    timing: AnswerTiming = field(default_factory=AnswerTiming)

    def take_numbers(self, chunk: ProviderStreamChunk) -> None:
        """Keep what a piece of the answer says about itself, and when the first word came."""
        if chunk.prompt_tokens is not None:
            self.usage_prompt = chunk.prompt_tokens
        if chunk.completion_tokens is not None:
            self.usage_completion = chunk.completion_tokens
        if chunk.thinking_tokens is not None:
            self.usage_thinking = chunk.thinking_tokens
        if chunk.cached_tokens is not None:
            self.usage_cached = chunk.cached_tokens
        self.engine_timing = chunk.timing or self.engine_timing
        self.finish_reason = chunk.finish_reason or self.finish_reason
        self.approx_out_chars += len(chunk.thinking_delta) + len(chunk.content_delta)
        if self.t_first_token is None and (chunk.tool_call_deltas or chunk.thinking_delta or chunk.content_delta):
            self.t_first_token = time.perf_counter()

    def read(self, dialect: ModelDialect, *, calls_as_code: bool = False) -> ParsedModelOutput:
        """Take apart what came so far: the text, the thinking and the calls."""
        return parse_model_output(
            raw_content="".join(self.raw_content_parts),
            api_thinking="".join(self.api_thinking_parts),
            api_tool_call_deltas=self.tool_deltas,
            dialect=dialect,
            calls_as_code=calls_as_code,
        )


@dataclass
class Turn:
    """One message of the user, worked on step by step."""

    # ---------------------------------------------------------------- what was asked
    loop: AgentLoop
    session: SessionInfo  # read again whenever its settings change
    user_text: str
    cancel: asyncio.Event | None = None
    forced_skill: str | None = None
    plan_mode: bool = False
    context_length: int | None = None  # of the model, if it is known
    attachments: list[Attachment] | None = None
    # For the messages of a long job: the kind of message, the part that picks the skill and what comes
    # back from earlier, and what the model reads last, behind the skill
    name: str | None = None
    about: str = ""
    closing: str = ""

    # ---------------------------------------------------------------- the session
    ws_layout: WorkspaceLayout = field(init=False)
    paths: SessionPaths = field(init=False)
    dialect: ModelDialect = field(init=False)
    basis: dict[str, Any] = field(init=False)  # of the prompt: what stays the same for the whole session
    prior_messages: list[ChatMessage] = field(default_factory=list)
    recent_steps: list[StepRecord] = field(default_factory=list)
    model_switched: bool = False  # another model than the one that answered before
    handoff_block: str = ""

    # ---------------------------------------------------------------- what is found for the question
    index: int = 0  # the number of the turn in its session
    chunks: list[ArchiveChunkRecord] = field(default_factory=list)  # messages that were put away
    earlier: str = ""  # what fits from them
    space_instructions: str = ""
    space_extra_docs: list[tuple[str, Attachment]] = field(default_factory=list)
    pinned_memory_block: str = ""
    matched_memory_block: str = ""
    memory_notes: list[MemoryNote] = field(default_factory=list)  # what the chat says about it, only for the user
    attached: list[Attachment] = field(default_factory=list)
    rows_before: list[StoredMessage] = field(default_factory=list)
    from_files: str = ""
    from_code: str = ""  # places in the code that the question names, see engine/retrieval.py
    sources: list[DocumentSource] = field(default_factory=list)
    data_enabled: bool = False
    servers_enabled: bool = False
    in_plain_chat: bool = False
    calc_check: CalcCheck | None = None  # what the app worked out itself
    freshness_nudge: bool = False
    web_note: str = ""
    grounding_note: str = ""
    routed: list[RoutedSkill] = field(default_factory=list)
    skill_note: str = ""
    emitted_skill: str = ""  # for the first answer: the skills it was given
    still_open: str = ""  # from the work before this message
    user_message_id: int = 0

    # ---------------------------------------------------------------- how far it is
    step: int = 0
    most_steps: int = 0
    last_step: int = 0  # moves on when the app gives work back
    very_last_step: int = 0
    then: Then = Then.GO_ON
    long_from: int = 0  # from how many tokens on the chat is shortened, and how short it gets
    shorten_to: int = 0
    budget: ContextBudget = field(init=False)  # how the whole window of the model is shared out
    reminded: bool = False  # that the chat is long, with "Remind me first". Once in a message
    prev_prefix_hash: str = ""  # what the engine has read already
    prev_prefix_len: int = 0
    pending_skill_note: str = ""
    pending_handoff: str = ""
    pruned_tool_stubs: dict[str, str] = field(default_factory=dict)
    call_ids: set[str] = field(default_factory=set)
    web_outputs: list[str] = field(default_factory=list)
    progress: TurnProgress = field(default_factory=TurnProgress)
    attempts: Attempts = field(default_factory=Attempts)
    failures: dict[str, int] = field(default_factory=dict)  # how often each call failed
    recent_errors: list[str] = field(default_factory=list)
    warned: bool = False  # that the same call failed again and again
    began_again: bool = False  # it had its fresh start, see `stuck.py`
    last_check: str = ""  # what the app found in the work last
    said_notes: set[str] = field(default_factory=set)  # what the model was told once about its slips in calls

    # ---------------------------------------------------------------- what the app checks before the end
    checking: AnswerTests | None = None
    finishing: FinishChecks | None = None
    must_act: bool = False  # a change was asked for. A long job looks for itself whether something was changed
    only_thought: bool = False
    think_shortly_to: int = 0  # up to this step, because a thought before has filled the whole answer
    looped_before: bool = False
    broken_off: int = 0  # answers that a lost connection cut in half
    repair_asked: bool = False
    verify_nudged: bool = False
    unverified_code_files: set[str] = field(default_factory=set)
    craft_reviewed: bool = False
    craft_changed_files: set[str] = field(default_factory=set)
    craft_changed_lines: int = 0
    tests_good: bool | None = None  # what the project's tests said last, if they ran
    tests_passed: bool = False  # and whether they really all passed
    second_looked: bool = False  # once in a message
    proven: list[Proof] = field(default_factory=list)  # by the second look, to try again after the repair

    # ---------------------------------------------------------------- this step
    rollover: RolloverOutcome = field(init=False)
    assembled: AssembledPrompt = field(init=False)
    kv_status: str = ""
    effective_level: str = ""
    advice: Advice | None = None  # how much the app suggests the model thinks, see engine/reasoning_budget.py
    reasoning_auto: bool = False  # the app chose the effort by itself
    budget_left: float | None = None  # what may still be spent at a service on this repair, read once in a message
    failed_before: int = 0  # in the messages that this one goes on with
    request: ProviderRequest = field(init=False)
    prompt_size: int = 0
    reply: Reply = field(init=False)
    parsed: ParsedModelOutput = field(init=False)
    cut_off: bool = False
    think_toks: int = 0
    prompt_toks: int = 0
    mended: list[dict[str, Any]] | None = None  # a call of which only the good part was kept
    results_by_id: dict[str, ToolExecutionResult] = field(default_factory=dict)
    blocked_calls: set[str] = field(default_factory=set)
    same_calls: dict[str, str] = field(default_factory=dict)  # a call sent twice, and the first of the two
    call_notes: dict[str, list[str]] = field(default_factory=dict)  # what the check fixed in a call
    stopped: bool = False

    @property
    def config(self) -> HarnessConfig:
        return self.loop.config

    @property
    def store(self) -> SessionStore:
        return self.loop.store

    @property
    def adapter(self) -> BaseProviderAdapter:
        return self.loop.adapter

    @property
    def archiver(self) -> ChunkArchiver:
        return self.loop.archiver

    @property
    def in_job(self) -> bool:
        return self.name in (JOB_TASK, JOB_CHECK)

    @property
    def stop_wanted(self) -> bool:
        """Whether the user pressed Stop."""
        return self.cancel is not None and self.cancel.is_set()

    @property
    def room(self) -> int | None:
        """How many tokens fit into the model behind the last prompt, if that is known."""
        return self.context_length - self.prompt_toks if self.context_length else None

    @property
    def thinks_shortly(self) -> bool:
        """Whether the model may think only shortly in this step, whatever the user has chosen."""
        return self.step <= self.think_shortly_to

    def forget_prefix(self) -> None:
        """The prompt begins differently now, so the engine has to read it from the start."""
        self.prev_prefix_hash, self.prev_prefix_len = "", 0

    def note_for_question(self) -> str:
        """Return everything that was found for the question. The model reads it right behind the question."""
        found = (
            self.skill_note, self.grounding_note, self.matched_memory_block, self.from_code, self.from_files, self.earlier,
            self.still_open,
        )  # fmt: skip
        return "\n\n".join(part for part in found if part)

    def work_again(self) -> None:
        """Ask the model again. The steps are counted from here, because the app itself found more to do."""
        self.last_step = min(self.step + self.most_steps, self.very_last_step)
        self.then = Then.NEXT_STEP

    async def save(self, message: ChatMessage) -> int:
        """Keep a message in the session and in its transcript, without the user's secrets there."""
        message_id = await self.store.append_message(self.session.id, message, self.index)
        TranscriptLogger.append_message(self.paths.transcript_path, self.index, message)
        return message_id

    async def tell_model(self, kind: str, content: str) -> None:
        """Say something to the model in the place of the user, who sees it as a line of the app."""
        if kind == TEST_CHECK:
            self.last_check = content
        await self.save(ChatMessage(role="user", name=kind, content=content, model_id=self.session.active_model_id))

    async def give_back(self, found: Any) -> StreamEvent:
        """Tell the model what the app found in its work, and return the event that says so."""
        await self.tell_model(TEST_CHECK, f"{found.for_user}\n\n{found.for_model}")
        good = getattr(found, "only_hint", False)
        return StreamEvent(
            type="test_check", data={"good": good, "for_user": found.for_user, "detail": SecretScrubber.scrub(found.for_model)}
        )

    async def end_because(self, stopped_by: str, content: str = "", reason: str = "") -> StreamEvent:
        """Save why the app ends this message, and return the event that says so."""
        self.then = Then.END
        reason = reason or _STOP_REASONS[stopped_by].format(steps=self.step)
        if self.began_again and stopped_by in ("circling", "doom_loop_breaker", "repeats"):
            reason += _ALSO_AFTER_A_FRESH_START
        await self.save(
            ChatMessage(role="assistant", name="stream_stopped", content=f"[{reason}]", model_id=self.session.active_model_id)
        )
        return StreamEvent(
            type="done",
            data={"content": content, "stopped_by": stopped_by, "message": reason, "steps_executed": self.step},
        )

    async def end_with_error(self, message: str, content: str = "", thinking: str = "") -> StreamEvent:
        """Save that the engine gave no whole answer, with what there is of it, and return the event that says so."""
        self.then = Then.END
        failed = StepRecord(
            step_number=await self.store.next_step_number(self.session.id),
            model_id=self.session.active_model_id,
            intent=self.user_text[:120],
            action="provider_stream",
            target=self.session.active_model_id,
            status="ERROR",
            error_snippet=message,
        )
        await self.store.append_step(self.session.id, failed)
        WorklogManager.append_step(self.paths.worklog_path, self.ws_layout.handoff_path, failed, self.recent_steps)
        said = f"[Stream error: {message}]"
        await self.save(
            ChatMessage(
                role="assistant",
                name="stream_error",
                content=f"{content.strip()}\n\n{said}" if content.strip() else said,
                thinking=thinking,
                thinking_tokens=estimate_tokens(thinking) if thinking.strip() else None,
                model_id=self.session.active_model_id,
            )
        )
        return StreamEvent(type="error", data={"message": message})

    def end_stopped(self) -> StreamEvent:
        """The user pressed Stop."""
        self.then = Then.END
        return StreamEvent(type="aborted", data={"reason": "cancelled_by_user"})
