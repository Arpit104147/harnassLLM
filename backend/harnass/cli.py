"""CLI runner for preflight checks, REPL chat, and FastAPI daemon hosting."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import shutil
import signal
import socket
import sys
from contextlib import suppress
from enum import StrEnum
from pathlib import Path
from typing import Any, TypeVar

import uvicorn

import harnass
from harnass.config import (
    BENCHMARK_MAX_STEPS,
    BENCHMARK_SOFT_TOKEN_CAP,
    HarnessConfig,
    ProviderType,
    ReasoningMode,
    RolloverMode,
    TerminalMode,
)
from harnass.engine import memory_notes
from harnass.engine.agent_policy import check_saved
from harnass.engine.analytics import SessionAnalytics, add_run, build_analytics, comparison_csv
from harnass.engine.analytics import compare as compare_analytics
from harnass.engine.analytics import from_file as analytics_from_file
from harnass.engine.analytics import price_as_paid
from harnass.engine.analytics import to_csv as analytics_csv
from harnass.engine.archive import ChunkArchiver, strategy_of
from harnass.engine.atif import AtifLog
from harnass.engine.loop import AgentLoop
from harnass.engine.reasoning_budget import is_auto
from harnass.engine.skills import SkillRegistry
from harnass.engine.worklog import EnginePreflightCheck
from harnass.models import AnswerTiming, ModelPrice, SessionInfo
from harnass.permissions.broker import (
    ApprovalScope,
    PermissionDecision,
    PermissionPromptRequest,
)
from harnass.providers import ProviderError, create_provider_adapter
from harnass.runtime.own_password import hide, take_password
from harnass.runtime.ram_use import RamSampler
from harnass.server import create_app
from harnass.storage import ProjectGone, SessionStore, WorkspaceLayout
from harnass.text_files import read_text, text_of
from harnass.tools import build_phase2_bundle, wire_code_loop


_E = TypeVar("_E", bound=StrEnum)
_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_NO_MODEL = "There is no model yet. Get one in the app under Models."
_STOP_LIMIT_S = 20  # stopping the engine takes up to 10
NOT_FINISHED = 3  # how a headless run ends when the app stopped it, or when tests fail that passed before
# `/rollover archive|fast|smart`: how a chat shortens itself
_STYLES = {"archive": "archive", "fast": "fast_compress", "smart": "smart_compress"}
_SMART_COSTS = (
    "Each time, the model of this chat writes a summary of the older messages. On this computer, that takes extra time and "
    "compute. With an online model, it uses extra tokens and API credits."
)


def _say_rollover(cfg: HarnessConfig, session: SessionInfo) -> None:
    """Say how the chat shortens itself now, and what that costs."""
    if session.rollover_mode != RolloverMode.AUTO:
        print(f"Rollover mode: {session.rollover_mode.value}")
        return
    style = strategy_of(cfg, session)
    print(f"Rollover mode: auto, {style.replace('_', ' ')}")
    if style == "smart_compress":
        print(_SMART_COSTS)


def _choice(kind: type[_E], raw: str) -> _E | None:
    """Read a mode name typed by the user; explain the options when it is not one of them."""
    try:
        return kind(raw.strip().lower())
    except ValueError:
        print(f"Unknown option `{raw.strip()}`. Use one of: {', '.join(kind)}.")
        return None


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="harnassllm",
        description="harnassLLM: chat and code with language models that run on your own computer",
    )
    parser.add_argument("--version", action="version", version=f"harnassllm {harnass.__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_models = sub.add_parser("models", help="List your models")
    p_models.add_argument(
        "--provider",
        choices=[p.value for p in ProviderType],
        help="Where the model runs. Default: your choice in Settings",
    )

    p_pre = sub.add_parser("preflight", help="Check whether a model is ready to use")
    p_pre.add_argument(
        "--provider",
        choices=[p.value for p in ProviderType],
        help="Where the model runs. Default: your choice in Settings",
    )
    p_pre.add_argument("--model", required=True, help="Name of the model")

    p_chat = sub.add_parser("chat", help="Chat in the terminal")
    p_chat.add_argument(
        "--provider",
        choices=[p.value for p in ProviderType],
        help="Where the model runs. Default: your choice in Settings",
    )
    p_chat.add_argument("--model", default="", help="Name of the model. Default: the one that is loaded")
    p_chat.add_argument("--workspace", default=".", help="Project folder. Default: this folder")
    p_chat.add_argument("--web", action="store_true", help="Let the model search the web")
    p_chat.add_argument(
        "--chat-only",
        action="store_true",
        help="Only chat, without a project, files or commands",
    )
    p_chat.add_argument("--think", action="store_true", help="Let the model think before it answers")
    p_chat.add_argument(
        "--terminal-mode",
        choices=[m.value for m in TerminalMode],
        default=TerminalMode.ADVANCED.value,
        help="What the model may do: only read and test, ask first, change files, or everything",
    )
    p_chat.add_argument(
        "--auto-approve",
        action="store_true",
        help="Change files in the project without asking, like --terminal-mode accept_edits",
    )
    p_chat.add_argument("-m", "--message", default="", help="Send this one message, print the answer and stop")

    p_run = sub.add_parser(
        "run",
        help="Run a single non-interactive coding task headlessly and exit with a status code",
        epilog="It ends with 0 when the work is finished, with 1 after an error, with 2 when you stopped it, and with "
        f"{NOT_FINISHED} when the work is not finished: the app ended the run, or tests fail that passed before. "
        f"With --benchmark-mode, it ends with 0 instead of {NOT_FINISHED}, because a benchmark judges the work itself.",
    )
    p_run.add_argument("--workspace", default=".", help="Project folder. Default: this folder")
    prompt_group = p_run.add_mutually_exclusive_group(required=True)
    prompt_group.add_argument("--prompt", help="Task prompt text (or '-' to read from stdin)")
    prompt_group.add_argument("--prompt-file", help="Path to a UTF-8 file containing the task prompt (e.g. instruction.md)")
    p_run.add_argument(
        "--provider",
        choices=[p.value for p in ProviderType],
        help="Inference backend (auto-selects openai_compat when OPENAI_BASE_URL or --base-url is set)",
    )
    p_run.add_argument(
        "--base-url",
        default="",
        help="OpenAI-compatible base URL (overrides OPENAI_BASE_URL)",
    )
    p_run.add_argument(
        "--api-key",
        default="",
        help="API key for the OpenAI-compatible server (overrides OPENAI_API_KEY)",
    )
    p_run.add_argument(
        "--model",
        default="",
        help="Model ID (overrides OPENAI_MODEL; auto-selects first model from /v1/models if omitted)",
    )
    p_run.add_argument(
        "--full-access",
        action="store_true",
        help="Grant full non-interactive file-edit and shell permissions (TerminalMode.BYPASS)",
    )
    p_run.add_argument(
        "--terminal-mode",
        choices=[m.value for m in TerminalMode],
        default=TerminalMode.ACCEPT_EDITS.value,
        help="Permission mode when --full-access is not set. Default: accept_edits",
    )
    p_run.add_argument("--web", action="store_true", help="Enable web search tool")
    p_run.add_argument("--think", action="store_true", help="Enable thinking/reasoning mode")
    p_run.add_argument(
        "--no-graph",
        action="store_true",
        help="Skip AST code-map indexing at startup for faster container runs",
    )
    p_run.add_argument(
        "--benchmark-mode",
        action="store_true",
        help=f"For benchmarks: up to {BENCHMARK_MAX_STEPS:,} steps, older messages are put away from "
        f"{BENCHMARK_SOFT_TOKEN_CAP:,} tokens on, the project's tests run before and after the change, "
        "and a large overwrite is refused only once",
    )
    p_run.add_argument(
        "--test-after-answer",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Run baseline + post-edit project tests automatically (on by default in --benchmark-mode)",
    )
    p_run.add_argument(
        "--verify-after-edit",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Nudge once to verify code edits with `run` when no test suite ran",
    )
    p_run.add_argument(
        "--explore",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Expose the isolated read-only `explore` sub-agent in Code mode",
    )
    p_run.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help="The most steps for the task, also with --benchmark-mode. 0 means no limit. Without it, your setting counts",
    )
    p_run.add_argument(
        "--soft-token-cap",
        type=int,
        default=None,
        help="Explicitly override long-chat compaction threshold in tokens",
    )
    p_run.add_argument(
        "--context-window",
        type=int,
        default=None,
        metavar="TOKENS",
        help="How much the model can hold. Without it, the server is asked",
    )
    p_run.add_argument(
        "--max-output",
        type=int,
        default=None,
        metavar="TOKENS",
        help="The longest reply of the model, with its thinking. Without it, 3,072",
    )
    p_run.add_argument(
        "--effort",
        default="",
        help="How much the model thinks, such as low, high or max, sent as reasoning_effort. auto: the app chooses. "
        "An OpenAI-compatible server gets no effort with auto unless you add --think",
    )
    p_run.add_argument(
        "--temperature",
        type=float,
        default=None,
        help="Without it, an OpenAI-compatible server uses its own",
    )
    p_run.add_argument(
        "--atif",
        default="",
        metavar="FILE",
        help="Write the steps of the run as an ATIF file, the format of Harbor, also when it is stopped",
    )
    p_run.add_argument(
        "--trajectory-out",
        default="",
        help="Write structured execution trajectory JSON (messages, tool calls, tokens, status) to this path",
    )
    p_run.add_argument(
        "--quiet",
        action="store_true",
        help="Write only the final assistant answer to stdout (progress goes to stderr)",
    )

    p_serve = sub.add_parser("serve", help="Start the server that the app window talks to")
    p_serve.add_argument("--host", default="127.0.0.1", help="Address to listen on. Default: this computer only")
    p_serve.add_argument("--port", type=int, default=8765, help="Default: 8765")
    p_serve.add_argument("--workspace", default=".", help="Project folder for Code mode. Default: this folder")
    p_serve.add_argument(
        "--auth-token",
        default="",
        help="Password for the API (or HARNASS_AUTH_TOKEN). Default: a new random one each start",
    )
    p_serve.add_argument(
        "--no-auth",
        action="store_true",
        help="Run without a password. Any program on this computer can then use the API",
    )
    p_serve.add_argument(
        "--verbose", action="store_true", help="Print a line for every request, for finding faults"
    )
    p_serve.add_argument(
        "--print-ready-json",
        action="store_true",
        help="Print one line of JSON with the port as soon as the server is ready",
    )
    p_serve.add_argument(
        "--stop-with-app",
        action="store_true",
        help="Stop as soon as the input closes, which happens when the app that started it is gone",
    )

    p_use = sub.add_parser(
        "analytics",
        help="Show what a chat used and cost, or compare two",
        description="Every number says where it comes from: provider (the server said it), counted, measured, "
        "estimated or mixed. Thinking tokens are part of the output tokens and are never added to them again.",
    )
    p_use.add_argument("session", help="The ID of a chat, or a JSON file: an export, or the --trajectory-out file of a run")
    p_use.add_argument("--compare", default="", metavar="OTHER", help="Put a second chat or file beside it")
    p_use.add_argument(
        "--run",
        action="append",
        default=[],
        metavar="FILE",
        help="The --trajectory-out or --atif file of the run that made SESSION. It adds what the chat does not keep: "
        "whole token counts and test results of 0.9.3, and the memory. Can be given twice",
    )
    p_use.add_argument("--csv", action="store_true", help="Write CSV, one metric on each line, instead of JSON")
    p_use.add_argument("--out", default="", metavar="FILE", help="Write to this file instead of the terminal")
    p_use.add_argument(
        "--strict",
        action="store_true",
        help="With --compare: end with 1 when model, reasoning settings or task differ, or the tokens were counted in another way",
    )
    p_use.add_argument(
        "--paid-price",
        default="",
        metavar="READ,WRITE[,CACHED]",
        help="Also show what the same tokens would cost at this price for a million tokens, as paid_equivalent. "
        "Never added to the real cost, which stays 0 for a free or local model",
    )
    p_use.add_argument("--paid-currency", default="USD", metavar="CODE", help="The currency of --paid-price")

    p_eval = sub.add_parser("eval", help="Measure how well a model solves 21 small tasks")
    p_eval.add_argument(
        "--mode",
        choices=["deterministic", "live"],
        default="deterministic",
        help="deterministic: a scripted stand-in, without a model. live: your own model",
    )
    p_eval.add_argument(
        "--provider",
        choices=[p.value for p in ProviderType],
        help="Where the model runs. Default: your choice in Settings",
    )
    p_eval.add_argument("--model", default="google/gemma-4-26b-a4b-qat")
    p_eval.add_argument(
        "--category",
        action="append",
        default=[],
        help="Only tasks of this kind. Can be given several times",
    )
    p_eval.add_argument(
        "--dialect-compare",
        action="store_true",
        help="Also compare two ways of describing the tools to a model",
    )
    p_eval.add_argument(
        "--tune",
        action="store_true",
        help="Also check how skills are chosen, and when old messages are put away",
    )
    p_eval.add_argument("--out-json", default="", help="Save the results as JSON in this file")
    p_eval.add_argument("--out-md", default="", help="Save the results as Markdown in this file")

    return parser


async def _cmd_models(provider: ProviderType, cfg: HarnessConfig) -> int:
    adapter = create_provider_adapter(provider, cfg)
    try:
        models = await adapter.list_models()
        if not models:
            print(_NO_MODEL)
            return 0
        for m in models:
            ctx = f"{m.context_length:,}" if m.context_length else "unknown"
            state = "LOADED" if m.is_loaded else "on-disk"
            warn = f" | WARNING: {m.igpu_warning}" if m.igpu_warning else ""
            print(f"- {m.model_id} [{state}] dialect={m.dialect.value} ctx={ctx}{warn}")
        return 0
    finally:
        close_fn = getattr(adapter, "close", None)
        if callable(close_fn):
            await close_fn()


async def _cmd_preflight(
    provider: ProviderType, model_id: str, cfg: HarnessConfig
) -> int:
    adapter = create_provider_adapter(provider, cfg)
    try:
        report = await EnginePreflightCheck.run(adapter, provider, model_id, cfg)
        lines = [*report.warnings, *report.recommendations] or ["Ready to use."]
        print("\n".join([report.model_id, *lines]))
        return 0 if report.ok else 1
    finally:
        close_fn = getattr(adapter, "close", None)
        if callable(close_fn):
            await close_fn()


async def _cmd_chat(args: argparse.Namespace, cfg: HarnessConfig) -> int:
    provider = ProviderType(args.provider or cfg.default_provider)
    adapter = create_provider_adapter(provider, cfg)
    layout = WorkspaceLayout(cfg.resolve_workspace(), cfg.global_config_dir)
    layout.ensure_initialized()
    store = SessionStore(layout.sessions_db_path, config=cfg)
    await store.initialize()
    adapter.on_use = store.add_cloud_use

    prompt_lock = asyncio.Lock()

    async def _cli_approval(req: PermissionPromptRequest) -> PermissionDecision:
        async with prompt_lock:
            print(f"\n[PERMISSION REQUIRED | {req.action.value} | risk={req.risk_level}] {req.summary}")
            for name, value in req.arguments.items():
                print(f"  {name}: {value}")
            if req.diff_preview:
                diff_lines = req.diff_preview.splitlines()
                preview = "\n".join(diff_lines[:25])
                print(preview)
                if len(diff_lines) > 25:
                    print(f"... ({len(diff_lines) - 25} more diff lines)")
            try:
                raw = await asyncio.to_thread(
                    input,
                    "Allow? [y] once / [s] session / [a] always / [n] deny (or n:reason): ",
                )
            except (EOFError, KeyboardInterrupt):
                return PermissionDecision(
                    allowed=False,
                    scope=ApprovalScope.DENY,
                    reason="Permission prompt interrupted.",
                )
            choice = raw.strip()
            lower = choice.lower()
            if lower in ("y", "yes"):
                return PermissionDecision(
                    allowed=True, scope=ApprovalScope.ONCE, reason="Approved once in CLI."
                )
            if lower in ("s", "session"):
                return PermissionDecision(
                    allowed=True,
                    scope=ApprovalScope.SESSION,
                    reason="Approved for session in CLI.",
                )
            if lower in ("a", "always"):
                return PermissionDecision(
                    allowed=True,
                    scope=ApprovalScope.ALWAYS,
                    reason="Approved always in CLI.",
                )
            if lower.startswith("n:"):
                return PermissionDecision(
                    allowed=False,
                    scope=ApprovalScope.DENY,
                    reason="Denied in CLI.",
                    user_note=choice[2:].strip() or None,
                )
            return PermissionDecision(
                allowed=False,
                scope=ApprovalScope.DENY,
                reason="Denied in CLI.",
            )

    bundle = build_phase2_bundle(
        cfg,
        layout,
        store=store,
        approval_callback=_cli_approval,
    )
    await bundle.initialize()

    try:
        model_id = args.model
        loaded_ctx: int | None = None
        if not model_id:
            models = await adapter.list_models()
            loaded = next((m for m in models if m.is_loaded), None) or (
                models[0] if models else None
            )
            if loaded is None:
                print(_NO_MODEL)
                return 1
            model_id = loaded.model_id
            loaded_ctx = loaded.context_length

        report = await EnginePreflightCheck.run(adapter, provider, model_id, cfg)
        if loaded_ctx is None:
            loaded_ctx = report.loaded_context_length
        for w in report.warnings:
            print(f"[Note] {w}", file=sys.stderr)

        session = await store.create_session(
            workspace_root=cfg.resolve_workspace(),
            provider=provider,
            active_model_id=model_id,
            web_enabled=bool(args.web),
            chat_only=bool(args.chat_only),
            terminal_mode=(
                TerminalMode.ACCEPT_EDITS if args.auto_approve else TerminalMode(args.terminal_mode)
            ),
            reasoning_mode=(
                ReasoningMode.THINK if args.think else ReasoningMode.FAST
            ),
            rollover_mode=cfg.rollover_mode,
        )
        if cfg.auto_index_graph and not session.chat_only:
            await bundle.graph_manager.ensure_graph(cfg.resolve_workspace())
        loop = AgentLoop(config=cfg, layout=layout, store=store, adapter=adapter)
        told: dict[str, Any] = {}  # the last line about the memory, for /memory

        async def run_one(
            text: str,
            *,
            plan_mode: bool = False,
            forced_skill: str | None = None,
        ) -> None:
            in_think = False
            cancel_ev = asyncio.Event()
            # Ctrl-C stops the answer, not the whole chat
            running = asyncio.get_running_loop()
            with suppress(NotImplementedError):  # Windows has no such handlers, and there it ends the chat
                running.add_signal_handler(signal.SIGINT, cancel_ev.set)
            wire_code_loop(
                loop,
                lambda: session,
                bundle,
                store,
                cancel_event=cancel_ev,
                terminal_mode=TerminalMode.BASIC if plan_mode else None,
            )
            try:
                async for ev in loop.run_turn(
                    session=session,
                    user_text=text,
                    cancel_event=cancel_ev,
                    forced_skill=forced_skill,
                    plan_mode=plan_mode,
                    engine_context_length=loaded_ctx,
                ):
                    if ev.type == "thinking_delta":
                        if not in_think:
                            print("\n[thinking] ", end="", flush=True)
                            in_think = True
                        print(ev.data.get("delta", ""), end="", flush=True)
                    elif ev.type == "content_delta":
                        if in_think:
                            print("\n[/thinking]\n", flush=True)
                            in_think = False
                        print(ev.data.get("delta", ""), end="", flush=True)
                    elif ev.type == "tool_call":
                        if in_think:
                            print("\n[/thinking]", flush=True)
                            in_think = False
                        print(
                            f"\n[tool] {ev.data.get('name')}({ev.data.get('arguments')})"
                        )
                    elif ev.type == "tool_result":
                        status = "ok" if ev.data.get("ok") else "ERR"
                        scratch = ev.data.get("scratch_path")
                        extra = f" | scratch={scratch}" if scratch else ""
                        msg = (ev.data.get("error") or "")[:160]
                        tail = f": {msg}" if msg else ""
                        print(f"[tool_result:{status}] {ev.data.get('tool_name')}{tail}{extra}")
                    elif ev.type == "skill_routed":
                        print(
                            f"\n[skill] {ev.data.get('name')} ({ev.data.get('reason')})"
                        )
                    elif ev.type == "rollover":
                        print(
                            f"\n[{ev.data.get('kind', 'rollover').upper()}] {ev.data.get('reason')} "
                            f"({ev.data.get('before_tokens')} -> {ev.data.get('after_tokens')} tok)"
                        )
                    elif ev.type == "status" and ev.data.get("stage") == "waiting":
                        print(f"\n[{ev.data.get('label')}]", flush=True)
                    elif ev.type == "memory":
                        told.update(ev.data)
                        print("\n" + "\n".join(f"[{said}]" for said in memory_notes.spoken(told, can_type=not args.message)))
                    elif ev.type == "telemetry":
                        print(f"\n[{AnswerTiming.model_validate(ev.data['timing']).summary()}]")
                    elif ev.type == "content_recalled":
                        print("\n[the text above was the model thinking]\n")
                    elif ev.type == "done" and ev.data.get("cut_off"):
                        print("\n[stopped at the length limit; type 'continue' for the rest]")
                    elif ev.type == "done" and ev.data.get("stopped_by"):
                        print(f"\n[{ev.data['message']} Type 'continue' to go on.]")
                    elif ev.type == "aborted":
                        print("\n[Aborted]")
                    elif ev.type == "error":
                        print(f"\n[ERROR] {ev.data.get('message')}", file=sys.stderr)
            finally:
                with suppress(NotImplementedError):
                    running.remove_signal_handler(signal.SIGINT)

        if args.message:
            await run_one(args.message)
            return 0

        print(
            f"harnassLLM REPL | model={model_id} | web={'ON' if session.web_enabled else 'OFF'} | "
            f"chat_only={'ON' if session.chat_only else 'OFF'} | "
            f"term={session.terminal_mode.value} | mode={session.reasoning_mode.value}"
        )
        print(
            f"Commands: /chat, /web, /fast, /think, /model <id>, /mode {'|'.join(TerminalMode)}, "
            "/rollover auto|ask|off|archive|fast|smart, /checkpoint [note], /archive [all], /fast-compress [focus], /compress [focus], /archives, "
            "/plan <task>, /skills, /skill <name> <prompt>, "
            "/graph [rebuild], /snapshots, /undo <step_id>, /memory undo|true|remove, /rules, /quit"
        )
        while True:
            try:
                line = input("\n> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not line:
                continue
            if line in ("/quit", "/exit"):
                break
            if line == "/help":
                print(
                    "Commands: /chat, /web, /fast, /think, /model <id>, "
                    f"/mode {'|'.join(TerminalMode)}, /rollover auto|ask|off|archive|fast|smart, "
                    "/checkpoint [note], /archive [all], /fast-compress [focus], /compress [focus], /archives, "
                    "/plan <task>, /skills, /skill <name> <prompt>, "
                    "/graph [rebuild], /snapshots, /undo <step_id>, /memory undo|true|remove, /rules, /quit"
                )
                continue
            if line == "/skills":
                for sk in SkillRegistry.load_all(layout, cfg.disabled_skills).values():
                    print(f"- {sk.name} ({sk.source if sk.enabled else 'off'}): {sk.description}")
                continue
            if line.startswith("/plan "):
                task_text = line[6:].strip()
                if task_text:
                    await run_one(task_text, plan_mode=True)
                    session = await store.get_session(session.id) or session
                continue
            if line.startswith("/skill "):
                parts = line[7:].strip().split(None, 1)
                if len(parts) < 2:
                    print("Usage: /skill <skill-name> <prompt>")
                    continue
                await run_one(parts[1], forced_skill=parts[0])
                session = await store.get_session(session.id) or session
                continue
            if line == "/checkpoint" or line.startswith("/checkpoint "):
                note = line[11:].strip() if len(line) > 11 else ""
                out = await ChunkArchiver(config=cfg, store=store).checkpoint(
                    session=session, layout=layout, note=note, context_length=loaded_ctx
                )
                session = await store.get_session(session.id) or session
                print(f"[CHECKPOINT] {out.reason} ({out.before_tokens} -> {out.after_tokens} tok)")
                continue
            if line == "/archive" or line.startswith("/archive "):
                arg = line[8:].strip()
                out, _ = await ChunkArchiver(config=cfg, store=store).archive_turns(
                    session=session,
                    layout=layout,
                    force=True,
                    all_turns=(arg.lower() == "all"),
                    context_length=loaded_ctx,
                )
                session = await store.get_session(session.id) or session
                print(f"[ARCHIVE] {out.reason} ({out.before_tokens} -> {out.after_tokens} tok)")
                continue
            if line == "/fast-compress" or line.startswith("/fast-compress "):
                arg = line[14:].strip()
                all_turns = arg.lower() == "all" or arg.lower().startswith("all ")
                focus = arg[4:].strip() if arg.lower().startswith("all ") else ("" if arg.lower() == "all" else arg)
                out = await ChunkArchiver(config=cfg, store=store).fast_compress(
                    session=session, layout=layout, focus=focus, all_turns=all_turns, context_length=loaded_ctx
                )
                session = await store.get_session(session.id) or session
                print(f"[FAST-COMPRESS] {out.reason} ({out.before_tokens} -> {out.after_tokens} tok)")
                continue
            if line == "/compress" or line.startswith("/compress "):
                arg = line[9:].strip()
                use_fast = arg.lower() == "fast" or arg.lower().startswith("fast ")
                if use_fast:
                    arg = arg[4:].strip()
                all_turns = arg.lower() == "all" or arg.lower().startswith("all ")
                focus = arg[4:].strip() if arg.lower().startswith("all ") else ("" if arg.lower() == "all" else arg)
                archiver = ChunkArchiver(config=cfg, store=store)
                out = (
                    await archiver.fast_compress(session=session, layout=layout, focus=focus, all_turns=all_turns, context_length=loaded_ctx)
                    if use_fast
                    else await archiver.llm_compress(
                        session=session, layout=layout, adapter=adapter, focus=focus, all_turns=all_turns, context_length=loaded_ctx
                    )
                )
                session = await store.get_session(session.id) or session
                print(f"[COMPRESS] {out.reason} ({out.before_tokens} -> {out.after_tokens} tok)")
                continue
            if line == "/archives":
                chunks = await store.list_archive_chunks(session.id)
                if session.compressed_summary:
                    print(f"[COMPRESSED SUMMARY ({session.compressed_summary_mode or 'fast'})]\n{session.compressed_summary}\n")
                if not chunks:
                    print("No archived chunks or checkpoints yet.")
                for ch in chunks:
                    print(
                        f"- {ch.chunk_name} ({ch.kind}, turns {ch.turn_start}-{ch.turn_end}, {ch.line_count}L): {ch.summary}"
                    )
                continue
            if line.startswith("/rollover ") and (style := _STYLES.get(line[10:].strip())):
                # One of the three ways to shorten by itself. Smart asks the model each time, which costs time or credits
                session = await store.update_session_settings(
                    session.id, rollover_mode=RolloverMode.AUTO, auto_rollover_strategy=style
                )
                _say_rollover(cfg, session)
                continue
            if line.startswith("/rollover "):
                rollover_mode = _choice(RolloverMode, line[10:])
                if rollover_mode is None:
                    continue
                session = await store.update_session_settings(
                    session.id, rollover_mode=rollover_mode
                )
                _say_rollover(cfg, session)
                continue
            if line in ("/graph", "/graph rebuild"):
                force_graph = line == "/graph rebuild"
                g_res = await bundle.graph_manager.ensure_graph(
                    Path(session.workspace_root), force=force_graph
                )
                print(f"[Graph] {g_res.message}")
                if g_res.ok:
                    from harnass.models import ToolCall

                    ov = await bundle.graph_manager.graph_query(
                        session,
                        ToolCall(id="cli_graph", name="graph_query", arguments={"mode": "overview"}),
                    )
                    if ov.ok:
                        print(ov.output)
                continue
            if line == "/snapshots":
                ws_tools = bundle.for_workspace(session.workspace_root)
                snaps = ws_tools.snapshots.list_snapshots(session.id)
                if not snaps:
                    print("No snapshots saved in this session.")
                for s in snaps:
                    kind = "created" if s.created_new else "modified"
                    print(f"- step {s.step_id}: {s.target_path} ({kind})")
                continue
            if line.startswith("/undo "):
                raw_step = line[6:].strip()
                ws_tools = bundle.for_workspace(session.workspace_root)
                try:
                    entry = ws_tools.snapshots.restore_snapshot(session.id, int(raw_step))
                    bundle.graph_manager.invalidate(Path(session.workspace_root))
                    print(f"Restored step {entry.step_id}: {entry.target_path}")
                    if entry.kept_copy:
                        print(f"What was changed after that step is kept in {entry.kept_copy}")
                except (ValueError, OSError) as exc:
                    print(f"Undo failed: {exc}")
                continue
            if line == "/memory" or line.startswith("/memory "):
                print(await memory_notes.typed(store, line[7:], told))
                continue
            if line == "/rules":
                rules = await bundle.permissions.list_rules()
                if not rules:
                    print("No persistent permission rules stored.")
                for r in rules:
                    print(f"- [{r.id}] {r.action.value} | {r.workspace_root} | {r.pattern}")
                continue
            if line == "/chat":
                session = await store.update_session_settings(
                    session.id, chat_only=not session.chat_only
                )
                print(
                    f"Chat-only mode is now {'ON (minimal prompt, workspace tools off)' if session.chat_only else 'OFF (coding/agent tools active)'}."
                )
                continue
            if line == "/web":
                session = await store.update_session_settings(
                    session.id, web_enabled=not session.web_enabled
                )
                print(f"Web search is now {'ON' if session.web_enabled else 'OFF'}.")
                continue
            if line == "/fast":
                session = await store.update_session_settings(
                    session.id, reasoning_mode=ReasoningMode.FAST
                )
                print("Reasoning mode: FAST")
                continue
            if line == "/think":
                session = await store.update_session_settings(
                    session.id, reasoning_mode=ReasoningMode.THINK
                )
                print("Reasoning mode: THINK")
                continue
            if line.startswith("/model "):
                new_model = line[7:].strip()
                session = await store.update_session_settings(
                    session.id, active_model_id=new_model
                )
                loaded_ctx = None  # the previous model may have a different capacity
                print(f"Switched active model to {new_model} (handoff active).")
                continue
            if line.startswith("/mode "):
                terminal_mode = _choice(TerminalMode, line[6:])
                if terminal_mode is None:
                    continue
                session = await store.update_session_settings(
                    session.id, terminal_mode=terminal_mode
                )
                print(f"Terminal mode: {session.terminal_mode.value}")
                continue
            await run_one(line)
            session = await store.get_session(session.id) or session
        return 0
    finally:
        await bundle.close()
        await store.close()
        close_fn = getattr(adapter, "close", None)
        if callable(close_fn):
            await close_fn()


def _stop_with_app(server: uvicorn.Server) -> None:
    """Stop when the input closes: the app holds its other end, so that also works after a crash."""
    loop = asyncio.get_running_loop()

    def _trigger_exit() -> None:
        if hasattr(signal, "alarm"):
            signal.alarm(_STOP_LIMIT_S)  # the system ends this program if tidying up gets stuck
        server.should_exit = True

    if sys.platform == "win32":
        import threading

        def _watch_stdin() -> None:
            while True:
                try:
                    data = os.read(0, 1024)
                except OSError:
                    break
                if not data:
                    break
            try:
                loop.call_soon_threadsafe(_trigger_exit)
            except RuntimeError:
                pass

        threading.Thread(target=_watch_stdin, name="harnass-stdin-watch", daemon=True).start()
        return

    def _on_input() -> None:
        if not os.read(0, 1024):
            loop.remove_reader(0)
            _trigger_exit()

    loop.add_reader(0, _on_input)


async def _run_daemon_server(
    cfg: HarnessConfig,
    *,
    host: str,
    port: int,
    auth_token: str | None,
    print_ready_json: bool,
    stop_with_app: bool = False,
    verbose: bool = False,
) -> None:
    """Bind socket (supporting ephemeral port 0), signal readiness, and serve FastAPI."""
    # Names other than this computer's own are refused, unless the user opened it to a network
    cfg.use_key_store()  # keys are encrypted from the first start on
    app = create_app(
        cfg,
        auth_token=auth_token or "",
        allowed_hosts=_LOCAL_HOSTS if host in _LOCAL_HOSTS else None,
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # On Windows, the usual option would let two programs answer at the same address
    alone = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
    sock.setsockopt(socket.SOL_SOCKET, alone or socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError as problem:
        print(f"harnassllm: {host}:{port} cannot be used: {problem.strerror or problem}. Choose another one with --port.", file=sys.stderr)
        raise SystemExit(1) from None
    sock.listen(128)
    sock.setblocking(False)
    actual_port = int(sock.getsockname()[1])

    u_cfg = uvicorn.Config(
        app,
        host=host,
        port=actual_port,
        # A line for every request would soon push the link below out of sight
        log_level="info" if verbose and not print_ready_json else "warning",
        access_log=verbose,
        timeout_graceful_shutdown=3,  # an answer that is still coming is saved as far as it came
    )
    server = uvicorn.Server(u_cfg)
    if stop_with_app:
        _stop_with_app(server)

    async def _announce_when_started() -> None:
        while not server.started and not server.should_exit:
            await asyncio.sleep(0.01)
        if server.started and not print_ready_json:
            print(f"harnassLLM is running on http://{host}:{actual_port}")
            if auth_token:
                port_part = "" if actual_port == 8765 else f"&port={actual_port}"
                print("Press Ctrl+C to stop.")
                print("Browser mode: start `npm --prefix frontend run dev`, then open")
                print(f"  http://127.0.0.1:5173/#token={auth_token}{port_part}", flush=True)
        if server.started and print_ready_json:
            payload = {
                "event": "harnassllm_ready",
                "host": host,
                "port": actual_port,
                "auth_required": bool(auth_token),
            }
            print(json.dumps(payload), flush=True)

    announcer = asyncio.create_task(_announce_when_started())
    try:
        await server.serve(sockets=[sock])
    finally:
        announcer.cancel()
        sock.close()


async def _cmd_eval(args: argparse.Namespace, cfg: HarnessConfig) -> int:
    repo_root = Path(__file__).resolve().parents[2]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    from evals.dialect_compare import run_dialect_comparison
    from evals.runner import EvalMode, format_markdown_report, run_eval_suite
    from evals.suite import EvalCategory
    from evals.tuning import benchmark_igpu_thresholds, benchmark_skill_router

    categories = [EvalCategory(c) for c in args.category] if args.category else None
    mode = EvalMode(args.mode)
    provider = ProviderType(args.provider or cfg.default_provider)

    suite_rep = await run_eval_suite(
        mode=mode,
        provider=provider,
        model_id=args.model,
        categories=categories,
        config=cfg,
    )
    dialect_rep = (
        await run_dialect_comparison(
            mode="live" if mode == EvalMode.LIVE else "deterministic",
            provider=provider,
            config=cfg,
        )
        if args.dialect_compare
        else None
    )
    skill_rep = benchmark_skill_router() if args.tune else None
    threshold_rep = benchmark_igpu_thresholds() if args.tune else None

    md_text = format_markdown_report(suite_rep, dialect_rep, skill_rep, threshold_rep)
    print(md_text)

    if args.out_md:
        out_md = Path(args.out_md)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(md_text, encoding="utf-8")

    if args.out_json:
        out_json = Path(args.out_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "suite": suite_rep.model_dump(mode="json"),
            "dialect_compare": dialect_rep.model_dump(mode="json") if dialect_rep else None,
            "skill_router": skill_rep.model_dump(mode="json") if skill_rep else None,
            "threshold_tuning": threshold_rep.model_dump(mode="json") if threshold_rep else None,
        }
        out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    return 0 if suite_rep.pass_rate == 1.0 else 1


def _paid_price(text: str, currency: str) -> ModelPrice | None:
    """Read `READ,WRITE[,CACHED]`, prices for a million tokens. Raises ValueError for anything else."""
    parts = [float(p) for p in text.replace(" ", "").split(",")]
    if len(parts) not in (2, 3) or any(p < 0 for p in parts):
        raise ValueError("--paid-price wants READ,WRITE or READ,WRITE,CACHED: prices for a million tokens, 0 or more.")
    return ModelPrice(
        currency=currency.strip().upper() or "USD", read=parts[0], write=parts[1], cached=parts[2] if len(parts) == 3 else None
    )


async def _cmd_analytics(args: argparse.Namespace, cfg: HarnessConfig) -> int:
    """Print the analytics of a chat, or of two side by side."""
    price: ModelPrice | None = None
    if args.paid_price.strip():
        try:
            price = _paid_price(args.paid_price, args.paid_currency)
        except ValueError as exc:
            message = str(exc) if "--paid-price" in str(exc) else f"--paid-price: {exc}"
            print(f"harnassllm: {message}", file=sys.stderr)
            return 1
    db_path = WorkspaceLayout(Path.cwd(), cfg.global_config_dir).sessions_db_path
    store: SessionStore | None = None

    async def record(name: str) -> SessionAnalytics | None:
        nonlocal store
        if (path := Path(name)).is_file():
            try:
                return analytics_from_file(path)
            except ValueError as exc:  # json's own errors are ValueErrors too
                print(f"harnassllm: {exc}", file=sys.stderr)
                return None
        if store is None and db_path.is_file():
            store = SessionStore(db_path, config=cfg)
            await store.initialize()
        session = await store.get_session(name) if store is not None else None
        if store is None or session is None:
            print(f"harnassllm: there is no chat or file `{name}`.", file=sys.stderr)
            return None
        return await build_analytics(store, session)

    try:
        first = await record(args.session)
        for name in args.run if first is not None else ():
            try:
                add_run(first, json.loads(Path(name).read_text(encoding="utf-8")))
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                print(f"harnassllm: {name} is no file that a run wrote with --trajectory-out or --atif.", file=sys.stderr)
                return 1
        second = await record(args.compare) if args.compare and first is not None else None
    finally:
        if store is not None:
            await store.close()
    if first is None or (args.compare and second is None):
        return 1
    if price is not None:
        for found in (first, second):
            if found is not None:
                price_as_paid(found, price)
    code = 0
    if second is not None:
        both = compare_analytics(first, second)
        for warning in both.warnings:
            print(f"[analytics] {warning}", file=sys.stderr)
        if not both.equivalent:
            print("[analytics] These runs are not equivalent, so the differences are not about the model alone.", file=sys.stderr)
            code = 1 if args.strict else 0
        text = comparison_csv(both) if args.csv else both.model_dump_json(indent=2) + "\n"
    else:
        text = analytics_csv(first) if args.csv else first.model_dump_json(indent=2) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return code


async def _cmd_run(args: argparse.Namespace, cfg: HarnessConfig) -> int:
    """Execute one completely non-interactive task and exit cleanly."""
    if args.prompt_file:
        prompt_path = Path(args.prompt_file)
        if not prompt_path.is_file():
            print(f"harnassllm: prompt file not found: {prompt_path}", file=sys.stderr)
            return 1
        prompt_text = read_text(prompt_path)
    elif args.prompt == "-":
        prompt_text = text_of(sys.stdin.buffer.read())
    else:
        prompt_text = str(args.prompt or "")

    if not prompt_text.strip():
        print("harnassllm: prompt is empty", file=sys.stderr)
        return 1

    eff_cfg = cfg.with_benchmark_overrides(
        benchmark_mode=True if args.benchmark_mode else None,
        max_steps=args.max_steps,
        soft_token_cap=args.soft_token_cap,
        test_after_answer=args.test_after_answer,
        verify_after_edit=args.verify_after_edit,
        explore_tool=args.explore,
    )
    if args.no_graph:
        eff_cfg = eff_cfg.model_copy(update={"auto_index_graph": False})
    eff_cfg, provider = eff_cfg.with_openai_env(
        base_url=args.base_url,
        api_key=args.api_key,
        provider=args.provider,
    )
    ours: dict[str, object] = {"reasoning_effort": args.effort.strip(), "temperature": args.temperature}
    if args.max_output:
        ours["max_output_tokens"] = args.max_output
    # With --think, the app itself switches the thinking on, which only some servers understand
    ours["plain_server"] = provider == ProviderType.OPENAI_COMPAT and not args.think
    if ours["plain_server"] and is_auto(args.effort):
        print("[effort] auto: this server gets no effort, only a longer answer for big tasks. Add --think, or name an effort.", file=sys.stderr)
    if eff_cfg.benchmark_mode:  # no task may learn from another one
        ours["memory_enabled"] = False
    eff_cfg = eff_cfg.model_copy(update=ours)

    ws = eff_cfg.resolve_workspace()
    layout = WorkspaceLayout(ws, eff_cfg.global_config_dir)
    # Who judges the folder afterwards must only find the work in it, not the app's own notes
    clean_up_notes = eff_cfg.benchmark_mode and not layout.harness_dir.exists()
    layout.ensure_initialized()
    if clean_up_notes:
        (layout.harness_dir / ".gitignore").write_text("*\n", encoding="utf-8")
    store = SessionStore(layout.sessions_db_path, config=eff_cfg)
    await store.initialize()

    async def _deny_prompt(req: PermissionPromptRequest) -> PermissionDecision:
        return PermissionDecision(
            allowed=False,
            scope=ApprovalScope.DENY,
            reason=f"Non-interactive run denied {req.action.value} without --full-access.",
        )

    adapter = create_provider_adapter(provider, eff_cfg)
    adapter.on_use = store.add_cloud_use
    bundle = build_phase2_bundle(
        eff_cfg,
        layout,
        store=store,
        approval_callback=_deny_prompt,
        auto_allow_workspace_edits=bool(args.full_access),
    )
    await bundle.initialize()

    out_stream = sys.stderr if args.quiet else sys.stdout
    trajectory: dict[str, Any] = {
        "model": "",
        "provider": provider.value,
        "workspace": str(ws),
        "benchmark_mode": eff_cfg.benchmark_mode,
        "test_after_answer": eff_cfg.test_after_answer,
        "verify_after_edit": eff_cfg.verify_after_edit,
        "explore_tool": eff_cfg.explore_tool,
        "max_steps_per_turn": eff_cfg.max_steps_per_turn,
        "soft_token_cap": eff_cfg.soft_token_cap,
        "prompt": prompt_text,
        "status": "error",
        "stopped_by": None,
        "exit_code": 1,
        "final_response": "",
        # All calls of the model together, with those of `explore`
        "prompt_tokens": 0,
        "cached_tokens": 0,  # part of the prompts, as far as the server tells
        "completion_tokens": 0,
        "thinking_tokens": 0,
        "largest_prompt_tokens": 0,  # how full the context became
        "explore_calls": 0,
        "explore_prompt_tokens": 0,
        "explore_completion_tokens": 0,
        "test_checks": 0,
        "tests": None,  # what the project's tests said last: passed, failed, failed_before or not_checked
        "verify_nudges": 0,
        "reports": 0,  # how often the app told the model that it goes in circles
        "steps": 0,
        "events": [],
    }
    events_log: list[dict[str, Any]] = trajectory["events"]
    final_parts: list[str] = []
    exit_code = 1
    fatal_error = ""
    aborted = False
    stopped_by: str | None = None
    done_seen = False
    tests_good = True
    created_graph_dir = False
    atif: AtifLog | None = None
    session: SessionInfo | None = None
    ram = RamSampler()  # what the app's own process takes, measured, not the model server's
    ram.start()

    def _write_trajectory() -> None:
        if not args.trajectory_out:
            return
        dest = Path(args.trajectory_out)
        dest.parent.mkdir(parents=True, exist_ok=True)
        trajectory["exit_code"] = exit_code
        trajectory["stopped_by"] = stopped_by
        trajectory["final_response"] = "".join(final_parts)
        dest.write_text(json.dumps(trajectory, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    try:
        model_id = (args.model or os.environ.get("OPENAI_MODEL", "")).strip()
        loaded_ctx: int | None = None
        if not model_id:
            models = await adapter.list_models()
            loaded = next((m for m in models if m.is_loaded), None) or (
                models[0] if models else None
            )
            if loaded is None:
                print(_NO_MODEL, file=sys.stderr)
                trajectory["error"] = _NO_MODEL
                return 1
            model_id = loaded.model_id
            loaded_ctx = loaded.context_length
        else:
            # Best-effort lookup for context window length without failing if /v1/models is restricted
            try:
                models = await adapter.list_models()
                match = next((m for m in models if m.model_id == model_id), None)
                if match is not None:
                    loaded_ctx = match.context_length
            except ProviderError:
                pass

        if args.context_window:
            loaded_ctx = args.context_window
        if args.atif:
            atif = AtifLog(Path(args.atif), task=prompt_text, model=model_id, effort=args.effort.strip())
        trajectory["model"] = model_id
        term_mode = TerminalMode.BYPASS if args.full_access else TerminalMode(args.terminal_mode)
        session = await store.create_session(
            workspace_root=ws,
            provider=provider,
            active_model_id=model_id,
            web_enabled=bool(args.web),
            chat_only=False,
            terminal_mode=term_mode,
            reasoning_mode=ReasoningMode.THINK if args.think else ReasoningMode.FAST,
        )
        graph_dir = ws / "graphify-out"
        graph_existed = graph_dir.exists()
        if eff_cfg.auto_index_graph:
            try:
                await asyncio.wait_for(bundle.graph_manager.ensure_graph(ws), timeout=10.0)
            except (asyncio.TimeoutError, Exception) as exc:
                print(
                    f"[harnassllm run] AST map skipped ({type(exc).__name__}: {exc})",
                    file=sys.stderr,
                )
            if eff_cfg.benchmark_mode and not graph_existed and graph_dir.exists():
                created_graph_dir = True

        loop = AgentLoop(config=eff_cfg, layout=layout, store=store, adapter=adapter)
        cancel_ev = asyncio.Event()
        running = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                running.add_signal_handler(sig, cancel_ev.set)
            except (NotImplementedError, RuntimeError):
                pass

        def _add(name: str, more: Any) -> None:
            trajectory[name] += int(more or 0)

        def _add_tokens(used: dict[str, Any]) -> None:
            for name in ("prompt_tokens", "cached_tokens", "completion_tokens", "thinking_tokens"):
                _add(name, used.get(name))

        def _on_explore_step(payload: dict[str, Any]) -> None:
            if not payload.get("done"):
                return
            _add_tokens(payload)
            _add("explore_calls", 1)
            _add("explore_prompt_tokens", payload.get("prompt_tokens"))
            _add("explore_completion_tokens", payload.get("completion_tokens"))
            if atif is not None:
                atif.count_helper(payload)
            events_log.append({"type": "explore_step", **payload})

        wire_code_loop(
            loop,
            lambda: session,
            bundle,
            store,
            cancel_event=cancel_ev,
            on_explore_step=_on_explore_step,
        )

        try:
            async for ev in loop.run_turn(
                session=session,
                user_text=prompt_text,
                cancel_event=cancel_ev,
                engine_context_length=loaded_ctx,
            ):
                if atif is not None:
                    atif.see(ev.type, ev.data)
                if ev.type == "content_delta":
                    delta = str(ev.data.get("delta", ""))
                    final_parts.append(delta)
                    if not args.quiet:
                        print(delta, end="", flush=True)
                elif ev.type == "content_recalled":
                    final_parts.clear()
                elif ev.type == "tool_call":
                    _add("steps", 1)
                    events_log.append(
                        {
                            "type": "tool_call",
                            "id": ev.data.get("id", ""),
                            "name": ev.data.get("name", ""),
                            "arguments": ev.data.get("arguments", {}),
                        }
                    )
                    print(f"\n[tool] {ev.data.get('name')}", file=out_stream, flush=True)
                elif ev.type == "tool_result":
                    ok = bool(ev.data.get("ok"))
                    events_log.append(
                        {
                            "type": "tool_result",
                            "tool_call_id": ev.data.get("tool_call_id", ""),
                            "tool_name": ev.data.get("tool_name", ""),
                            "ok": ok,
                            "output": str(ev.data.get("output", ""))[:4000],
                            "error": str(ev.data.get("error", ""))[:1000],
                        }
                    )
                    print(
                        f"[tool_result:{'ok' if ok else 'ERR'}] {ev.data.get('tool_name')}",
                        file=out_stream,
                        flush=True,
                    )
                elif ev.type == "skill_routed":
                    events_log.append(
                        {
                            "type": "skill_routed",
                            "name": ev.data.get("name", ""),
                            "reason": ev.data.get("reason", ""),
                        }
                    )
                elif ev.type == "test_check":
                    good = bool(ev.data.get("good"))
                    for_user = str(ev.data.get("for_user", ""))
                    seen = {"type": "test_check", "good": good, "for_user": for_user}
                    word = "pass" if good else "fail"
                    if outcome := ev.data.get("outcome"):  # the project's own tests, and not a look of the app
                        seen["outcome"] = trajectory["tests"] = outcome
                        tests_good = good
                        word = word if outcome in ("passed", "failed") else str(outcome)
                    _add("test_checks", 1)
                    events_log.append(seen)
                    print(f"\n[test_check:{word}] {for_user}", file=out_stream, flush=True)
                elif ev.type == "report":  # the model went in circles, and the app told it so
                    events_log.append({"type": "report", **ev.data})
                    _add("reports", 1)
                    print(f"\n[report] {ev.data.get('for_user', '')}", file=out_stream, flush=True)
                elif ev.type == "verify_nudge":
                    files = ev.data.get("files") or []
                    _add("verify_nudges", 1)
                    events_log.append({"type": "verify_nudge", "files": files})
                    print(
                        f"\n[verify_nudge] {', '.join(str(f) for f in files)}",
                        file=out_stream,
                        flush=True,
                    )
                elif ev.type == "telemetry":  # comes once after each reply
                    _add_tokens(ev.data)
                    largest = max(trajectory["largest_prompt_tokens"], ev.data.get("prompt_tokens") or 0)
                    trajectory["largest_prompt_tokens"] = largest
                elif ev.type == "done":
                    done_seen = True
                    stopped_by = ev.data.get("stopped_by")
                    if stopped_by:
                        print(f"\n[harnassllm run] {ev.data.get('message', stopped_by)}", file=sys.stderr)
                elif ev.type == "aborted":
                    aborted = True
                    print("\n[harnassllm run] Aborted.", file=sys.stderr)
                elif ev.type == "error":
                    fatal_error = str(ev.data.get("message", "Unknown error"))
                    print(f"\n[ERROR] {fatal_error}", file=sys.stderr)
        finally:
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    running.remove_signal_handler(sig)
                except (NotImplementedError, RuntimeError):
                    pass

        if args.quiet and final_parts:
            print("".join(final_parts), flush=True)
        elif final_parts and not "".join(final_parts).endswith("\n"):
            print(flush=True)

        if fatal_error:
            trajectory["status"] = "error"
            trajectory["error"] = fatal_error
            exit_code = 1
        elif aborted:
            trajectory["status"] = "aborted"
            exit_code = 2
        elif done_seen:
            finished = not stopped_by and tests_good
            trajectory["status"] = f"stopped:{stopped_by}" if stopped_by else "completed" if tests_good else "tests_failed"
            # A benchmark judges the work itself, and takes every other number for a crash
            exit_code = 0 if finished or eff_cfg.benchmark_mode else NOT_FINISHED
        else:
            trajectory["status"] = "error"
            exit_code = 1

        print(
            f"[harnassllm run] status={trajectory['status']} steps={trajectory['steps']} "
            f"prompt_tokens={trajectory['prompt_tokens']} largest_prompt_tokens={trajectory['largest_prompt_tokens']} "
            f"cached_tokens={trajectory['cached_tokens']} completion_tokens={trajectory['completion_tokens']}",
            file=sys.stderr,
        )
        return exit_code
    except ProviderError as exc:
        trajectory["status"] = "error"
        trajectory["error"] = str(exc)
        print(f"harnassllm: {exc}", file=sys.stderr)
        return 1
    finally:
        ram_use = await ram.stop()
        trajectory["process_ram"] = ram_use.model_dump()
        if session is not None and (args.trajectory_out or atif is not None):
            try:  # a record of what the run used must never make it fail
                used = await build_analytics(store, session, reasoning_effort=args.effort.strip(), ram=ram_use)
                trajectory["analytics"] = used.model_dump(mode="json")
                if atif is not None:
                    atif.add_analytics(used)
            except Exception as exc:
                print(f"[harnassllm run] analytics skipped ({type(exc).__name__}: {exc})", file=sys.stderr)
        _write_trajectory()
        if atif is not None:
            atif.extra["exit_code"] = exit_code
            atif.save()
        if created_graph_dir:
            shutil.rmtree(ws / "graphify-out", ignore_errors=True)
        await bundle.close()
        await store.close()
        if clean_up_notes:
            shutil.rmtree(layout.harness_dir, ignore_errors=True)
        close_fn = getattr(adapter, "close", None)
        if callable(close_fn):
            await close_fn()


def main() -> None:
    """CLI entrypoint."""
    try:
        try:
            _main()
        finally:
            sys.stdout.flush()
    except BrokenPipeError:  # as in `harnassllm models | head -1`
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        raise SystemExit(1) from None


def _main() -> None:
    parser = _build_parser()
    args = parser.parse_args()
    ws = Path(getattr(args, "workspace", ".")).resolve()
    cfg = HarnessConfig.load_with_user_settings(workspace_root=ws)
    check_saved(cfg)

    try:
        _run_command(parser, args, cfg)
    except (ProviderError, ProjectGone) as exc:
        print(f"harnassllm: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None


def _run_command(
    parser: argparse.ArgumentParser, args: argparse.Namespace, cfg: HarnessConfig
) -> None:
    if args.command == "serve":
        handed_over = take_password()
        token = (args.auth_token.strip() or handed_over) or None
        if args.no_auth:
            if token or args.host not in _LOCAL_HOSTS:
                parser.error("--no-auth only works on this computer and without --auth-token")
        elif token is None:
            token = secrets.token_urlsafe(24)
        hide(token or "")
        asyncio.run(
            _run_daemon_server(
                cfg,
                host=args.host,
                port=args.port,
                auth_token=token,
                print_ready_json=bool(args.print_ready_json),
                stop_with_app=bool(args.stop_with_app),
                verbose=bool(args.verbose),
            )
        )
        return
    if args.command == "models":
        eff_cfg, provider = cfg.with_openai_env(provider=args.provider)
        raise SystemExit(asyncio.run(_cmd_models(provider, eff_cfg)))
    if args.command == "preflight":
        eff_cfg, provider = cfg.with_openai_env(provider=args.provider)
        raise SystemExit(asyncio.run(_cmd_preflight(provider, args.model, eff_cfg)))
    if args.command == "chat":
        eff_cfg, provider = cfg.with_openai_env(provider=args.provider)
        args.provider = provider.value
        raise SystemExit(asyncio.run(_cmd_chat(args, eff_cfg)))
    if args.command == "run":
        raise SystemExit(asyncio.run(_cmd_run(args, cfg)))
    if args.command == "analytics":
        raise SystemExit(asyncio.run(_cmd_analytics(args, cfg)))
    if args.command == "eval":
        eff_cfg, provider = cfg.with_openai_env(provider=args.provider)
        args.provider = provider.value
        raise SystemExit(asyncio.run(_cmd_eval(args, eff_cfg)))


if __name__ == "__main__":
    main()
