"""Core domain models shared across daemon, providers, loop, and API."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated, Any, Literal
from pydantic import AfterValidator, BaseModel, Field

from harnass.config import ProviderType, ReasoningMode, RolloverMode, TerminalMode
from harnass.letters import WholeText, whole_in


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ModelDialect(StrEnum):
    """Supported local MoE model output/template dialects."""

    INKLING_LOOP = "inkling_loop"
    QWEN_MOE = "qwen_moe"
    QWEN4_HYBRID = "qwen4_hybrid"
    K2_HORIZON = "k2_horizon"
    GEMMA4 = "gemma4"
    GENERIC_OPENAI = "generic_openai"


class ModelProfile(BaseModel):
    """Dialect metadata and iGPU footprint profile for a local model family."""

    dialect: ModelDialect
    family_name: str
    thinking_style: Literal[
        "xml_think",
        "gemma4_channel",
        "ifm_think",
        "reasoning_field",
    ]
    tool_style: Literal[
        "openai_json",
        "qwen_xml",
        "ifm_xml_json",
        "gemma4_call",
    ]
    approx_ram_gb: float | None = None
    igpu_note: str = ""
    supports_reasoning_effort: bool = False
    reasoning_ui_mode: Literal["slider", "toggle"] = "toggle"
    reasoning_levels: list[str] = Field(default_factory=lambda: ["off", "on"])
    default_reasoning_level: str = "off"
    level_variables: dict[str, dict[str, Any]] = Field(default_factory=dict)
    supports_preserve_thinking: bool = True


class ModelPrice(BaseModel):
    """What a service asks for a million tokens, without taxes."""

    currency: str = "USD"
    read: float
    write: float
    # For text that the service has read before and still remembers. None when its list does not say it
    cached: float | None = None

    def cost(self, read: int, cached: int, written: int) -> float:
        """What one answer costs. `cached` is a part of `read`."""
        again = self.read if self.cached is None else self.cached
        return ((read - cached) * self.read + cached * again + written * self.write) / 1e6


class CloudUse(BaseModel):
    """What one question to a service on the internet took."""

    session_id: str = ""
    model_id: str
    read_tokens: int = 0
    cached_tokens: int = 0
    written_tokens: int = 0
    currency: str = ""  # empty when the service does not publish its prices
    cost: float = 0.0
    # The service did not say how many tokens it took, because the answer was stopped, so the app guessed
    estimated: bool = False


class CloudSpending(BaseModel):
    """What several questions took together. Costs are by currency, without taxes."""

    costs: dict[str, float] = Field(default_factory=dict)
    read_tokens: int = 0
    cached_tokens: int = 0
    written_tokens: int = 0
    # A part went to a service that does not publish its prices, so the costs are higher than they say
    unpriced: bool = False


class LoadedModelInfo(BaseModel):
    """Discovered model instance from LM Studio or Unsloth Studio."""

    model_id: str
    # From how many tokens on a chat with it is long, when it runs at a service. 0: like one on this computer
    long_chat: int = 0
    provider: ProviderType
    context_length: int | None = None
    max_context_length: int | None = None
    # What a model that is not loaded would get if it was loaded now
    planned_context_length: int | None = None
    dialect: ModelDialect = ModelDialect.GENERIC_OPENAI
    igpu_warning: str | None = None
    is_loaded: bool = True
    approx_ram_gb: float | None = None
    capability_source: Literal["api", "profile"] = "profile"
    reasoning_ui_mode: Literal["slider", "toggle"] = "toggle"
    reasoning_levels: list[str] = Field(default_factory=lambda: ["off", "on"])
    default_reasoning_level: str = "off"
    # What to tell the chat template for each level, where that is known exactly
    level_variables: dict[str, dict[str, Any]] = Field(default_factory=dict, exclude=True)
    supports_preserve_thinking: bool = True
    supports_vision: bool | None = None  # None when the engine does not say
    supports_tools: bool | None = None  # only services say it
    display_name: str | None = None
    # Only for a model on the internet: who runs it, how long an answer may be, and what it costs
    service: str = ""
    max_answer_tokens: int | None = None
    price: ModelPrice | None = None


class PreflightReport(BaseModel):
    """iGPU health and readiness check for an active provider/model."""

    ok: bool
    provider: ProviderType
    model_id: str
    dialect: ModelDialect
    loaded_context_length: int | None = None
    warnings: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)


class ToolCall(BaseModel):
    """Normalized tool invocation extracted from model output."""

    id: str
    name: WholeText
    arguments: Annotated[dict[str, Any], AfterValidator(whole_in)] = Field(default_factory=dict)
    raw_text: WholeText = ""
    repaired: bool = False
    repair_reason: str | None = None

    def argument(self, *names: str) -> Any:
        """Return the first of these arguments that was given. Models mix up their names."""
        return next((self.arguments[n] for n in names if self.arguments.get(n) is not None), None)


class ParsedModelOutput(BaseModel):
    """Structured separation of thinking, visible content, intent, and tools."""

    thinking: str = ""
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    intent: str | None = None
    mistake_diagnosis: str | None = None
    raw_content: str = ""


IMAGE_TOKENS = 1_000  # typical for the size the interface scales pictures to


class Attachment(BaseModel):
    """A file added to a message. The file itself is kept in the chat's own folder."""

    id: str
    name: str
    kind: Literal["image", "text", "document"]
    mime: str
    size: int
    path: str
    # Of text files and documents. Pages are known for PDF only
    pages: int = 0
    tokens: int = 0
    # How the model gets it: whole in the message, or the passages that fit each question.
    # Empty before the app has decided, and in chats from before there was the choice
    use: Literal["", "whole", "parts"] = ""


class Passage(BaseModel):
    """A passage of a file that was given to the model with a question."""

    place: str  # the page, the heading or the lines
    text: str


class DocumentSource(BaseModel):
    """What of one attached file was looked up for a question."""

    file: str
    unit: Literal["page", "section", "lines", "sheet"]
    # Fitting the question, from all over the file for a summary, or its beginning
    how: Literal["found", "spread", "beginning"]
    passages: list[Passage]


class ReportedUsage(BaseModel):
    """What the server itself said about the tokens of one reply. None where it said nothing."""

    prompt_tokens: int | None = None  # the whole prompt, with what the engine still remembered
    cached_tokens: int | None = None  # part of `prompt_tokens`
    completion_tokens: int | None = None  # the whole reply, with its thinking
    reasoning_tokens: int | None = None  # part of `completion_tokens`, never to be added to it

    def told(self) -> bool:
        """Return whether the server said anything at all."""
        return any(v is not None for v in (self.prompt_tokens, self.cached_tokens, self.completion_tokens, self.reasoning_tokens))


class AnswerTiming(BaseModel):
    """How much a model read and wrote for one reply, and how long it took."""

    read_tokens: int = 0  # without what the engine still remembered
    read_ms: float | None = None
    first_token_ms: float | None = None
    written_tokens: int = 0
    write_ms: float | None = None
    guessed_tokens: int = 0  # written faster because the engine guessed them right
    # The engine did not report reading, so it was worked out from the time to the first token
    estimated: bool = True
    # The whole prompt as the app counted it. None in chats from before it was kept
    prompt_estimate: int | None = None
    # What the server said. None in older chats, and when it said nothing
    usage: ReportedUsage | None = None
    # How much the model was asked to think for this answer, as it was sent. Empty: nothing was said. None in older chats
    effort: str | None = None
    # The memory of the app's own process when the answer was there. None in older chats, and where the system does not say it
    ram_mb: float | None = None

    @property
    def read_speed(self) -> float | None:
        """Tokens read per second."""
        return self.read_tokens / self.read_ms * 1000 if self.read_tokens and self.read_ms else None

    @property
    def write_speed(self) -> float | None:
        """Tokens written per second."""
        return self.written_tokens / self.write_ms * 1000 if self.write_ms else None

    def summary(self) -> str:
        """Return one line such as `6.2 tok/s, 184 tokens, 4.1 s to first token`."""
        parts = [f"{self.written_tokens:,} tokens"]
        if self.write_speed:
            parts.insert(0, f"{self.write_speed:.1f} tok/s")
        if self.first_token_ms is not None:
            parts.append(f"{self.first_token_ms / 1000:.1f} s to first token")
        if self.read_speed:
            about = "~" if self.estimated else ""
            parts.append(f"read {self.read_tokens:,} tokens at {about}{self.read_speed:.0f} tok/s")
        if self.first_token_ms is not None and self.write_ms is not None:
            parts.append(f"{(self.first_token_ms + self.write_ms) / 1000:.1f} s in total")
        return ", ".join(parts)


# The name of a user message that belongs to a long job (`engine/job_runner.py`)
JOB_GOAL = "job_goal"  # what the user wants, sent to get a plan
JOB_TASK = "job_task"  # one task, written by the app
JOB_CHECK = "job_check"  # what the tests said about it, written by the app
TEST_CHECK = "test_check"  # what the tests said after an answer, written by the app
VERIFY_EDIT = "verify_edit"  # one-time nudge to verify edited code with `run` when no tests ran
CRAFT_REVIEW = "craft_review"  # opt-in one-pass code craft self-review, written by the app
# The name of a user message in which the app asks the model to do what it only described
ACT_NOW = "act_now"
FRESH_START = "fresh_start"  # the model went in circles and begins again. The model itself does not see this message
# One turn that the app writes when the agents of a chat have ended (`engine/agents_report.py`)
AGENTS_GOAL = "agents_goal"  # what the user asked them for, a user message
AGENTS_RESULT = "agents_result"  # what came of it, an assistant message that no model wrote for this chat


class MemoryNote(BaseModel):
    """One thing that the chat says about the app's memory, under the message that it belongs to."""

    memory_id: int
    kind: Literal["kept", "changed"] = "kept"  # "changed": a pinned memory about code that may be out of date
    project: bool = False  # only for this project, else for all of them
    text: str
    why: str = ""  # of a changed one, such as "calc.py changed"
    # For Undo, and never sent to the screen: the memories as they were before, and what the kept one looks like
    before: list[dict[str, Any]] = Field(default_factory=list, exclude=True)
    seal: str = Field(default="", exclude=True)

    def to_store(self) -> dict[str, Any]:
        """Everything, also what is not for the screen."""
        return {**self.model_dump(), "before": self.before, "seal": self.seal}


class ChatMessage(BaseModel):
    """Single message stored in session history."""

    role: Literal["system", "user", "assistant", "tool"]
    content: WholeText = ""
    thinking: WholeText = ""
    thinking_tokens: int | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None
    model_id: str | None = None
    skill_note: str = ""
    attachments: list[Attachment] = Field(default_factory=list)
    timing: AnswerTiming | None = None
    # What an edit changed, for the user. The model does not have to read it
    diff: WholeText = ""
    # On a user's message: which passages of attached files the app added to it
    sources: list[DocumentSource] = Field(default_factory=list)
    # On an assistant message: the skill automatically routed for this turn
    routed_skill: str = ""
    # What the app kept in its memory from it. Only for the user: the model does not read it
    memory_notes: list[MemoryNote] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)


class StoredMessage(BaseModel):
    """Database-backed message row retaining turn index and archive flag."""

    id: int
    session_id: str
    turn_index: int
    message: ChatMessage
    is_archived: bool = False


class ArchiveChunkRecord(BaseModel):
    """Metadata describing an offloaded rollover or checkpoint Markdown chunk."""

    id: int | None = None
    session_id: str
    chunk_name: str
    kind: Literal["rollover", "checkpoint", "offload"] = "rollover"
    turn_start: int
    turn_end: int
    file_path: str
    line_count: int
    summary: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now_iso)
    # The messages of the user in it, by turn. Read from the messages each time, and never sent to the screen
    said: list[tuple[int, str]] = Field(default_factory=list, exclude=True)


class FtsHit(BaseModel):
    """Ranked SQLite FTS5 hit pointing to an exact archive chunk line."""

    chunk_name: str
    file_path: str
    line_no: int
    turn_index: int
    role: str
    snippet: str
    score: float = 0.0


class ToolExecutionResult(BaseModel):
    """Outcome returned by a tool handler to the agent loop."""

    tool_call_id: str
    tool_name: str
    ok: bool
    output: str
    error: str | None = None
    exit_code: int | None = None
    scratch_path: str | None = None
    is_mutating: bool = False
    diff: str = ""  # only shown to the user
    wrote: str = ""  # of an edit: what `task_changes.digest` says about the file it saved
    files: list[str] = Field(default_factory=list, exclude=True)  # of a command: the code files it wrote
    # Pictures for a model that can see, such as a screenshot of the browser
    attachments: list[Attachment] = Field(default_factory=list)


class ContextBreakdown(BaseModel):
    """Estimated token share of each prompt component plus free headroom."""

    system_tokens: int = 0
    tools_tokens: int = 0
    notes_tokens: int = 0
    skills_tokens: int = 0
    files_tokens: int = 0
    history_tokens: int = 0
    free_tokens: int = 0


class TelemetrySnapshot(BaseModel):
    """Live iGPU inference and KV-cache metrics."""

    provider: ProviderType
    active_model_id: str
    dialect: ModelDialect
    timing: AnswerTiming
    prompt_tokens: int = 0
    cached_tokens: int | None = None  # part of the prompt that was not read again, if the server says so
    completion_tokens: int = 0
    thinking_tokens: int = 0
    hot_tokens_estimate: int = 0  # the whole prompt, counted by the engine if it can
    soft_token_cap: int = 10_000
    engine_context_length: int | None = None
    kv_cache_status: Literal["Warm", "Re-prefilled", "Cold"] = "Cold"
    reasoning_level: str = ""
    # What the app suggests for this message (engine/reasoning_budget.py), and whether it chose by itself
    reasoning_suggested: str = ""
    reasoning_why: str = ""
    reasoning_auto: bool = False
    preserve_thinking: bool = False
    context_breakdown: ContextBreakdown | None = None


class StepRecord(BaseModel):
    """Deterministic per-step entry appended to WORKLOG.md."""

    step_number: int
    timestamp: str = Field(default_factory=utc_now_iso)
    model_id: str
    intent: str
    action: str
    target: str
    status: Literal["OK", "ERROR", "ABORTED", "BLOCKED"]
    mistake_diagnosis: str | None = None
    error_snippet: str | None = None
    scratch_log_path: str | None = None


class StreamEvent(BaseModel):
    """Typed SSE event emitted by AgentLoop for CLI and UI consumers."""

    type: Literal[
        "status",
        "thinking_delta",
        "content_delta",
        "content_recalled",
        "files",
        "memory",
        "tool_writing",
        "tool_call",
        "tool_result",
        "permission_request",
        "terminal_delta",
        "rollover",
        "checkpoint",
        "skill_routed",
        "tasks",
        "mistake_reflection",
        "doom_loop",
        "worklog_appended",
        "telemetry",
        "preflight_warning",
        "model_loading",
        "prompt_progress",
        "job",
        "job_task",
        "job_check",
        "research",
        "test_check",
        "report",
        "verify_nudge",
        "explore_step",
        "done",
        "aborted",
        "error",
    ]
    data: dict[str, Any] = Field(default_factory=dict)


class SessionInfo(BaseModel):
    """Persisted harness session metadata."""

    id: str
    workspace_root: str
    title: str
    provider: ProviderType
    active_model_id: str
    online_context_length: int | None = None
    web_enabled: bool = False
    shell_enabled: bool = False
    chat_only: bool = False
    research: bool = False  # a chat that begins with a research, see `engine/research.py`
    space_id: str = ""
    worktree_branch: str = ""
    worktree_base_root: str = ""
    data_analysis_enabled: bool = False
    terminal_mode: TerminalMode = TerminalMode.ADVANCED
    reasoning_mode: ReasoningMode = ReasoningMode.FAST
    reasoning_level: str = ""
    preserve_thinking: bool = False
    rollover_mode: RolloverMode = RolloverMode.AUTO
    # How this chat shortens itself when `rollover_mode` is auto. Empty: as in the settings
    auto_rollover_strategy: Literal["", "archive", "fast_compress", "smart_compress"] = ""
    active_handoff_note: str = ""
    compressed_summary: str = ""
    compressed_summary_mode: Literal["", "fast", "llm"] = ""
    compressed_summary_updated_at: str = ""
    last_prompt_tokens: int = 0
    last_prefix_hash: str = ""
    last_prefix_len: int = 0
    pinned: bool = False  # the user wants it at the top of the list
    parent_session_id: str = ""
    forked_from_message_id: int | None = None
    active_kind: Literal["", "job", "research"] = ""
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class SummaryUse(BaseModel):
    """What one request for a summary took, whether it worked or not."""

    read_tokens: int = 0
    written_tokens: int = 0
    ms: float = 0.0
    estimated: bool = True  # the server did not say how many tokens it were


class RolloverOutcome(BaseModel):
    """Outcome emitted when auto-rollover, /archive, /fast-compress, /compress, or /checkpoint shortens context."""

    triggered: bool
    kind: Literal["rollover", "checkpoint", "fast_compress", "compress", "suggested", "none"] = "none"
    reason: str = ""
    kept_reason: str = ""
    archived_messages: int = 0
    offloaded_messages: int = 0
    turn_start: int | None = None
    turn_end: int | None = None
    before_tokens: int = 0
    after_tokens: int = 0
    chunk: ArchiveChunkRecord | None = None
    manifest: str = ""
    summary: str = ""
    summary_mode: Literal["", "fast", "llm"] = ""
    fallback_note: str = ""
    stopped: bool = False  # the user stopped the model, and the app wrote the summary itself
    automatic: bool = False  # the app shortened the chat by itself, not on a button or a command
    # What the shorter chat is made of, so that the screen does not go on showing the old one
    context_breakdown: ContextBreakdown | None = None
