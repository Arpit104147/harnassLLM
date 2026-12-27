"""Isolated read-only codebase explorer sub-call for Code mode.

Runs a short, strictly read-only mini-loop (`read`, `search`, optional `map`) in an
ephemeral in-memory context so broad repository exploration never pollutes the main
coding trajectory or disturbs its KV prefix.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.parser import StreamSegmenter, parse_model_output
from harnass.engine.prompt import estimate_tokens
from harnass.engine.tool_schemas import tool_name
from harnass.models import SessionInfo, ToolCall, ToolExecutionResult
from harnass.providers.base import BaseProviderAdapter, ProviderError, ProviderRequest
from harnass.tools.fs import FileSystemTools
from harnass.engine.constitution import with_constitution
from harnass.tools.graph import GraphManager


EXPLORE_SYSTEM_PROMPT = with_constitution(
    "Read-only codebase explorer. Use search, map, and read to answer with exact "
    "relative file paths, line numbers, and symbol names. Do not propose edits. Be concise."
)

EXPLORE_MAX_OUTPUT_CHARS = 3_000
EXPLORE_MAX_TOOL_CHARS = 3_500
EXPLORE_MAX_SUB_TOKENS = 1_200
EXPLORE_TIMEOUT_S = 90.0
EXPLORE_TIMEOUT_LOCAL_S = 300.0  # a laptop needs up to 45 seconds for one step
EXPLORE_NORMAL_STEPS = 6
EXPLORE_BENCHMARK_STEPS = 8

_EXPLORE_READ_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "read",
        "description": "Read a file, or only lines start to end",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start": {"type": "integer"},
                "end": {"type": "integer"},
            },
            "required": ["path"],
        },
    },
}
_EXPLORE_SEARCH_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "search",
        "description": "Find a regex in files, or files by name like *.py",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string"},
            },
            "required": ["pattern"],
        },
    },
}
_EXPLORE_MAP_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "map",
        "description": "Who uses a name and what it uses, or a -> b. Empty: overview",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
        },
    },
}

_ALLOWED_TOOLS = frozenset({"read", "search", "map"})

ExploreStepCallback = Callable[[dict[str, Any]], Awaitable[None] | None]


@dataclass
class ExploreResult:
    """Outcome and token accounting of one isolated `explore` call."""

    output: str
    ok: bool = True
    error: str | None = None
    reads: int = 0
    searches: int = 0
    maps: int = 0
    steps: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    thinking_tokens: int = 0

    def header(self) -> str:
        parts = [f"{self.reads} read{'s' if self.reads != 1 else ''}", f"{self.searches} search{'es' if self.searches != 1 else ''}"]
        if self.maps > 0:
            parts.append(f"{self.maps} map{'s' if self.maps != 1 else ''}")
        return f"[Explore: {', '.join(parts)}]"

    def format_output(self, body: str) -> str:
        head = self.header()
        cleaned = body.strip()
        if not cleaned:
            return f"{head}\nNo matching details found."
        room = max(200, EXPLORE_MAX_OUTPUT_CHARS - len(head) - 1)
        if len(cleaned) > room:
            cleaned = cleaned[: room - 24].rsplit("\n", 1)[0].rstrip() + "\n... (explore truncated)"
        return f"{head}\n{cleaned}"


async def _emit(callback: ExploreStepCallback | None, payload: dict[str, Any]) -> None:
    if callback is None:
        return
    res = callback(payload)
    if inspect.isawaitable(res):
        await res


async def _call_model_once(
    adapter: BaseProviderAdapter,
    request: ProviderRequest,
    cancel_event: asyncio.Event | None,
) -> tuple[str, str, list[dict[str, Any]], int, int, int]:
    """Run one non-streaming accumulation pass over `adapter.stream_chat`, honoring cancel."""
    raw_parts: list[str] = []
    api_thinking: list[str] = []
    tool_deltas: list[dict[str, Any]] = []
    usage_prompt: int | None = None
    usage_completion: int | None = None
    usage_thinking: int | None = None
    segmenter = StreamSegmenter(dialect=request.dialect)

    async def _collect() -> None:
        nonlocal usage_prompt, usage_completion, usage_thinking
        async for chunk in adapter.stream_chat(request, cancel_event):
            if cancel_event is not None and cancel_event.is_set():
                break
            if chunk.prompt_tokens is not None:
                usage_prompt = chunk.prompt_tokens
            if chunk.completion_tokens is not None:
                usage_completion = chunk.completion_tokens
            if chunk.thinking_tokens is not None:
                usage_thinking = chunk.thinking_tokens
            if chunk.thinking_delta:
                api_thinking.append(chunk.thinking_delta)
            if chunk.tool_call_deltas:
                tool_deltas.extend(chunk.tool_call_deltas)
            if chunk.content_delta:
                raw_parts.append(chunk.content_delta)
                segmenter.feed(chunk.content_delta)

    if cancel_event is None:
        await _collect()
    else:
        collect_task = asyncio.create_task(_collect())
        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            done, pending = await asyncio.wait(
                {collect_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            if collect_task in done:
                collect_task.result()
        finally:
            if not collect_task.done():
                collect_task.cancel()
            if not cancel_task.done():
                cancel_task.cancel()

    segmenter.flush()
    raw_content = "".join(raw_parts)
    think_text = "".join(api_thinking)
    prompt_toks = usage_prompt if usage_prompt is not None else sum(
        estimate_tokens(str(m.get("content", ""))) for m in request.messages
    )
    completion_toks = (
        usage_completion if usage_completion is not None else estimate_tokens(raw_content)
    )
    thinking_toks = (
        usage_thinking
        if usage_thinking is not None
        else (estimate_tokens(think_text) if think_text.strip() else 0)
    )
    return raw_content, think_text, tool_deltas, prompt_toks, completion_toks, thinking_toks


async def _exec_readonly_call(
    tc: ToolCall,
    *,
    session: SessionInfo,
    fs_tools: FileSystemTools,
    graph_manager: GraphManager,
    has_map: bool,
) -> ToolExecutionResult:
    canonical = tool_name(tc.name)
    if canonical not in _ALLOWED_TOOLS or (canonical == "map" and not has_map):
        return ToolExecutionResult(
            tool_call_id=tc.id,
            tool_name=tc.name,
            ok=False,
            output="",
            error=f"Explore is read-only; `{tc.name}` is not allowed here. Use read, search, or map.",
        )
    if canonical == "read":
        return await fs_tools.fs_read(session, tc, record_state=False)
    if canonical == "search":
        return await fs_tools.fs_search(session, tc)
    return await graph_manager.graph_query(session, tc)


def _describe_action(calls: list[ToolCall]) -> str:
    if not calls:
        return "Summarizing findings"
    first = calls[0]
    name = tool_name(first.name)
    if name == "read":
        return f"Reading {first.argument('path', 'file_path') or 'file'}"
    if name == "search":
        return f"Searching {first.argument('pattern') or ''}".strip()
    if name == "map":
        return f"Checking map {first.argument('query') or ''}".strip()
    return f"Checking {name}"


async def run_explore(
    adapter: BaseProviderAdapter,
    session: SessionInfo,
    *,
    question: str,
    scope_path: str = "",
    fs_tools: FileSystemTools,
    graph_manager: GraphManager,
    has_map: bool,
    config: HarnessConfig,
    cancel_event: asyncio.Event | None = None,
    call_id: str = "",
    on_step: ExploreStepCallback | None = None,
) -> ExploreResult:
    """Execute one bounded, read-only codebase exploration pass in an isolated context."""
    result = ExploreResult(output="")
    cleaned_q = question.strip()
    if not cleaned_q:
        return ExploreResult(output="", ok=False, error="Missing required `question` argument.")

    ws_root = Path(session.workspace_root).resolve()
    dialect = ModelDialectRegistry.detect(session.active_model_id)
    tools: list[dict[str, Any]] = [_EXPLORE_READ_SCHEMA, _EXPLORE_SEARCH_SCHEMA]
    if has_map:
        tools.append(_EXPLORE_MAP_SCHEMA)

    user_prompt = cleaned_q
    if scope_path.strip():
        user_prompt = f"{cleaned_q}\nStart in: {scope_path.strip()}"

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": f"{EXPLORE_SYSTEM_PROMPT}\n\nCWD: {ws_root}"},
        {"role": "user", "content": user_prompt},
    ]
    max_steps = EXPLORE_BENCHMARK_STEPS if config.benchmark_mode else EXPLORE_NORMAL_STEPS

    async def _run_loop() -> ExploreResult:
        # On somebody's server, the thinking counts as well, and nobody knows how much of it comes
        most = config.max_output_tokens if config.plain_server else EXPLORE_MAX_SUB_TOKENS
        quick_body = ModelDialectRegistry.build_reasoning_extra_body(
            session.active_model_id,
            session.reasoning_mode,
            reasoning_level="low",
        )
        final_text = ""
        for step_idx in range(1, max_steps + 1):
            if cancel_event is not None and cancel_event.is_set():
                result.ok = False
                result.error = "Explore cancelled."
                return result
            result.steps = step_idx
            req = ProviderRequest(
                model_id=session.active_model_id,
                messages=list(messages),
                tools=tools,
                max_tokens=most,
                reasoning_mode=session.reasoning_mode,
                dialect=dialect,
                use_anthropic_endpoint=config.prefer_anthropic_endpoint,
                cache_prompt=config.cache_prompt,
                extra_body=quick_body,
                chat_id=f"{session.id}:explore:{call_id or step_idx}",
            )
            raw_content, think_text, tool_deltas, p_tok, c_tok, t_tok = await _call_model_once(
                adapter, req, cancel_event
            )
            result.prompt_tokens += p_tok
            result.completion_tokens += c_tok
            result.thinking_tokens += t_tok

            parsed = parse_model_output(
                raw_content=raw_content,
                api_thinking=think_text,
                api_tool_call_deltas=tool_deltas,
                dialect=dialect,
                calls_as_code=True,
            )
            if not parsed.tool_calls:
                final_text = parsed.content or ""
                break

            # Ensure unique call IDs inside this sub-loop
            norm_calls: list[ToolCall] = []
            for idx, tc in enumerate(parsed.tool_calls):
                tc_id = tc.id or f"exp_s{step_idx}_{idx}"
                if any(prev.id == tc_id for prev in norm_calls):
                    tc_id = f"exp_s{step_idx}_{idx}"
                norm_calls.append(tc.model_copy(update={"id": tc_id}))

            await _emit(
                on_step,
                {
                    "tool_call_id": call_id,
                    "question": cleaned_q[:120],
                    "step": step_idx,
                    "reads": result.reads,
                    "searches": result.searches,
                    "maps": result.maps,
                    "current_action": _describe_action(norm_calls),
                    "done": False,
                },
            )

            exec_results = await asyncio.gather(
                *(
                    _exec_readonly_call(
                        tc,
                        session=session,
                        fs_tools=fs_tools,
                        graph_manager=graph_manager,
                        has_map=has_map,
                    )
                    for tc in norm_calls
                )
            )
            messages.append(
                {
                    "role": "assistant",
                    "content": parsed.content,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                            },
                        }
                        for tc in norm_calls
                    ],
                }
            )
            for tc, res in zip(norm_calls, exec_results, strict=True):
                canon = tool_name(tc.name)
                if res.ok:
                    if canon == "read":
                        result.reads += 1
                    elif canon == "search":
                        result.searches += 1
                    elif canon == "map":
                        result.maps += 1
                payload = res.output if res.ok else f"ERROR: {res.error}"
                if len(payload) > EXPLORE_MAX_TOOL_CHARS:
                    payload = payload[: EXPLORE_MAX_TOOL_CHARS - 24].rsplit("\n", 1)[0] + "\n... (cut)"
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": payload,
                    }
                )
            await _emit(
                on_step,
                {
                    "tool_call_id": call_id,
                    "question": cleaned_q[:120],
                    "step": step_idx,
                    "reads": result.reads,
                    "searches": result.searches,
                    "maps": result.maps,
                    "current_action": "Reviewing results",
                    "done": False,
                },
            )
        else:
            # Step budget reached with pending tool observations -> one tool-free synthesis turn
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Summarize what you found with exact relative file paths, line numbers, "
                        "and symbol names. Be concise."
                    ),
                }
            )
            synth_req = ProviderRequest(
                model_id=session.active_model_id,
                messages=list(messages),
                tools=[],
                max_tokens=most,
                reasoning_mode=session.reasoning_mode,
                dialect=dialect,
                use_anthropic_endpoint=config.prefer_anthropic_endpoint,
                cache_prompt=config.cache_prompt,
                extra_body=quick_body,
                chat_id=f"{session.id}:explore:{call_id or 'synth'}",
            )
            raw_content, think_text, _, p_tok, c_tok, t_tok = await _call_model_once(
                adapter, synth_req, cancel_event
            )
            result.prompt_tokens += p_tok
            result.completion_tokens += c_tok
            result.thinking_tokens += t_tok
            parsed = parse_model_output(
                raw_content=raw_content,
                api_thinking=think_text,
                dialect=dialect,
                calls_as_code=False,
            )
            final_text = parsed.content or ""

        result.output = result.format_output(final_text)
        await _emit(
            on_step,
            {
                "tool_call_id": call_id,
                "question": cleaned_q[:120],
                "step": result.steps,
                "reads": result.reads,
                "searches": result.searches,
                "maps": result.maps,
                "current_action": "Done",
                "done": True,
                "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
                "thinking_tokens": result.thinking_tokens,
            },
        )
        return result

    seconds = EXPLORE_TIMEOUT_S if session.provider == ProviderType.OPENAI_COMPAT else EXPLORE_TIMEOUT_LOCAL_S
    try:
        return await asyncio.wait_for(_run_loop(), timeout=seconds)
    except asyncio.TimeoutError:
        result.ok = False
        result.error = f"Explore timed out after {int(seconds)}s ({result.header()})."
        return result
    except ProviderError as exc:
        result.ok = False
        result.error = f"Explore failed: {exc}"
        return result
