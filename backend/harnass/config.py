"""Runtime configuration and defaults for the local LLM harness."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import time
import uuid
from contextlib import closing, suppress
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal
from pydantic import BaseModel, Field, PrivateAttr, ValidationError

from harnass.in_place import put_in_place
from harnass.runtime.key_store import MARK, KeyStore

_log = logging.getLogger(__name__)


class ProviderType(StrEnum):
    """Supported local inference backends."""

    LM_STUDIO = "lmstudio"
    UNSLOTH_STUDIO = "unsloth"
    OPENAI_COMPAT = "openai_compat"
    LLAMA_CPP = "llamacpp"  # the built-in engine


class TerminalMode(StrEnum):
    """What the model may do without asking. Commands that could destroy the system never run."""

    BASIC = "basic"  # only read and run tests
    ADVANCED = "advanced"  # ask before edits, and before commands that are not clearly harmless
    ACCEPT_EDITS = "accept_edits"  # the same, but files in the project change without asking
    BYPASS = "bypass"  # full access


class ReasoningMode(StrEnum):
    """User-selectable reasoning effort per message."""

    FAST = "fast"
    THINK = "think"


NO_LIMIT = 1_000_000  # steps
BENCHMARK_MAX_STEPS = 1_000  # the task's own time limit ends a run, not the number of its steps
BENCHMARK_SOFT_TOKEN_CAP = 40_000
_TRUTHY_ENV = frozenset({"1", "true", "yes", "on"})


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUTHY_ENV


class RolloverMode(StrEnum):
    """Controls 10k-token automatic archival rollover behavior."""

    AUTO = "auto"
    ASK = "ask"
    OFF = "off"


# How the app shortens a chat by itself when `rollover_mode` is auto. Smart compress asks the model, the others do not
AutoStrategy = Literal["archive", "fast_compress", "smart_compress"]


# What a user can change; saved in settings.json
USER_SETTINGS = (
    "default_provider",
    "lmstudio_url",
    "lmstudio_api_key",
    "unsloth_url",
    "unsloth_api_key",
    "custom_url",
    "custom_api_key",
    "cloud_keys",
    "model_folders",
    "download_folder",
    "default_engine",
    "custom_engines",
    "engine_channel",
    "engine_auto_update",
    "check_app_updates",
    "keep_read_chats",
    "keep_read_chats_gb",
    "prefer_anthropic_endpoint",
    "soft_token_cap",
    "online_token_cap",
    "rollover_floor_tokens",
    "checkpoint_floor_tokens",
    "rollover_mode",
    "auto_rollover_strategy",
    "rollover_keep_recent_turns",
    "max_output_tokens",
    "max_steps_per_turn",
    "online_max_steps",
    "max_skills",
    "help_when_stuck",
    "chat_instructions",
    "profile_name",
    "profile_call",
    "profile_work",
    "profile_in_code",
    "disabled_skills",
    "ignored_notes",
    "fs_read_line_cap",
    "scratch_line_cap",
    "recall_line_cap",
    "web_line_cap",
    "auto_index_graph",
    "second_look",
    "test_after_answer",
    "verify_after_edit",
    "explore_tool",
    "code_craft_review",
    "page_check",
    "browser_tool",
    "rule_check",
    "verification_level",
    "repair_max_tries",
    "repair_max_minutes",
    "repair_max_tokens",
    "repair_max_cost",
    "terminal_mode",
    "saved_workspaces",
    "memory_enabled",
    "data_analysis_enabled",
    "voice_speaker",
    "voice_person",
    "voice_listener",
    "voice_language",
    "voice_speed",
    "voice_cues",
    "voice_pause_ms",
    "voice_programs",
    # 0.9.4 phase 02: language servers
    "lsp_enabled",
    "lsp_idle_seconds",
    # 0.9.4 phase 03: code retrieval
    "retrieval_context",
    "retrieval_embeddings",
    # 0.9.4 phase 05: tool calls that the engine keeps to their schema
    "constrained_tool_calls",
    # 0.9.4 phase 07: adaptive reasoning
    "adaptive_reasoning",
    # 0.9.4 phase 09: mutation testing
    "mutation_testing",
    "mutation_max_mutants",
    "mutation_max_seconds",
    # 0.9.4 phase 10: the browser as a step of the checks, and real frame numbers
    "browser_gpu",
    # 0.9.4 phase 11: cloud-only Multi-Agent Mode
    "multi_agent_enabled",
    "multi_agent_confirmed",
    "multi_agent_mode",
    "multi_agent_max_agents",
    "multi_agent_max_parallel",
    "multi_agent_max_tokens",
    "multi_agent_max_cost",
    "multi_agent_max_minutes",
    "multi_agent_seal",
)


# Keys that are settings of their own. Those of cloud services are in `cloud_keys`
KEY_SETTINGS = ("lmstudio_api_key", "unsloth_api_key", "custom_api_key")


def _open_marks(data: dict[str, Any], folder: Path) -> tuple[KeyStore | None, dict[str, str], set[str]]:
    """Replace the marks in the settings by the keys from the password store.

    Returns the store if it is in use, what it holds, and what it did not give out because it is locked.
    """
    cloud = data.get("cloud_keys") if isinstance(data.get("cloud_keys"), dict) else {}
    marked = [name for name in KEY_SETTINGS if data.get(name) == MARK]
    marked += [f"cloud_keys.{service}" for service, key in cloud.items() if key == MARK]
    if not marked:
        return None, {}, set()
    store = KeyStore(str(folder))
    found = store.get(marked)
    for name in marked:
        first, _, service = name.partition(".")
        place, key = (cloud, service) if service else (data, first)
        if name in found:
            place[key] = found[name]
        else:
            del place[key]
    return store, found, set(marked) - set(found)


# Somebody who changes a file by hand easily leaves a comma behind the last entry
_LAST_COMMA_RE = re.compile(r'("(?:\\.|[^"\\])*")|,(?=\s*[}\]])')


def _read_json(path: Path) -> tuple[dict[str, Any], Path | None]:
    """Read a JSON object from disk, and return it with the copy that was made because the file is damaged."""
    try:
        raw = path.read_bytes()
    except OSError:
        return {}, None
    text = raw.decode("utf-8-sig", errors="replace")
    for attempt in (text, _LAST_COMMA_RE.sub(lambda m: m[1] or "", text)):
        try:
            data = json.loads(attempt)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data, None
    if not text.strip():
        return {}, None
    when = time.strftime("%Y-%m-%d-%H%M%S", time.localtime(path.stat().st_mtime))
    copy = path.with_name(f"{path.stem}.damaged-{when}{path.suffix}")
    with suppress(OSError):
        if not copy.exists():
            shutil.copy2(path, copy)
        return {}, copy
    return {}, None


def read_json_object(path: Path) -> dict[str, Any]:
    """Read a JSON object from disk. A missing or damaged file counts as empty.

    Of a damaged one, a copy stays beside it: the next change is written over it, and it can hold keys and projects.
    """
    return _read_json(path)[0]


def _without_wrong_values(data: dict[str, Any], problem: ValidationError) -> dict[str, Any]:
    """Leave out what is not possible, so that one wrong value does not stop the whole app."""
    kept = {name: dict(value) if isinstance(value, dict) else value for name, value in data.items()}
    for error in problem.errors():
        name, *inner = [str(part) for part in error["loc"]] or [""]
        if inner and isinstance(kept.get(name), dict):
            kept[name].pop(inner[0], None)
        else:
            kept.pop(name, None)
        _log.warning("The setting %s has a value that is not possible, so its standard counts: %s", name, error["msg"])
    return kept


def _merged(before: Any, here: Any, in_file: Any) -> Any:
    """What belongs into the file when a setting was changed here from `before` to `here`.

    The app can be open twice. What the other window has written meanwhile stays.
    """
    if here == before:
        return in_file
    if isinstance(here, dict) and isinstance(in_file, dict):
        before = before if isinstance(before, dict) else {}
        kept = {name: value for name, value in in_file.items() if name in here or name not in before}
        return kept | {name: value for name, value in here.items() if value != before.get(name)}
    if isinstance(here, list) and isinstance(in_file, list) and isinstance(before, list) and in_file != before:
        kept = [value for value in in_file if value in here or value not in before]
        return kept + [value for value in here if value not in before and value not in kept]
    return here


def mask_key(secret: str) -> str:
    """Show just enough of a key to recognise it."""
    return f"{secret[:4]}...{secret[-4:]}" if len(secret) > 8 else "*" * len(secret)


def write_private(path: Path, text: str) -> None:
    """Replace a file in one step. Only the user can read it, because it can hold keys."""
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")  # another window may write at the same time
    with open(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
        fh.write(text)
    put_in_place(draft, path)


def _provider_of_last_chat(database: Path) -> str | None:
    """Return where the model of the newest chat ran, or None if there are no chats yet."""
    if not database.is_file():
        return None
    try:
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as chats:
            newest = chats.execute("SELECT provider FROM sessions ORDER BY updated_at DESC LIMIT 1").fetchone()
    except sqlite3.Error:
        return None
    return newest[0] if newest and newest[0] in ProviderType else None


class HarnessConfig(BaseModel):
    """Top-level configuration tuned for iGPU 26B-36B MoE execution."""

    workspace_root: Path = Field(default_factory=Path.cwd)
    global_config_dir: Path = Field(
        default_factory=lambda: Path.home() / ".config" / "local-harness"
    )

    # Provider endpoints
    default_provider: ProviderType = ProviderType.LLAMA_CPP
    lmstudio_url: str = "http://localhost:1234"
    lmstudio_api_key: str = "lmstudio"
    unsloth_url: str = "http://127.0.0.1:8888"
    unsloth_api_key: str = ""
    custom_url: str = "http://127.0.0.1:8080"  # any other server that speaks OpenAI's language
    custom_api_key: str = ""
    cloud_keys: dict[str, str] = Field(default_factory=dict)  # by service, see providers/cloud_services.py
    # The password store of the system, what it holds, and what it did not give out
    _store: KeyStore | None = PrivateAttr(default=None)
    _stored: dict[str, str] = PrivateAttr(default_factory=dict)
    _locked: set[str] = PrivateAttr(default_factory=set)
    _saved: dict[str, Any] = PrivateAttr(default_factory=dict)  # the settings when they were last read or written
    _problem: str = PrivateAttr(default="")  # what the user should know about the file
    prefer_anthropic_endpoint: bool = False

    # Built-in engine
    model_folders: list[str] | None = None  # None means the folders of other apps on this computer
    download_folder: str = ""  # where new models are saved; empty means the app's own folder
    hub_url: str = "https://huggingface.co"  # tests use a stand-in
    default_engine: str = ""  # path of a llama-server; empty picks the best one
    custom_engines: list[str] = Field(default_factory=list)
    # Which official llama.cpp builds are offered, and whether the app gets newer ones itself
    engine_channel: Literal["stable", "nightly"] = "stable"
    engine_auto_update: bool = False
    releases_url: str = "https://api.github.com/repos/ggml-org/llama.cpp/releases"  # tests use a stand-in
    # Whether the engine keeps what it has read on the disk, and how much room that may take
    keep_read_chats: bool = True
    keep_read_chats_gb: int = Field(default=4, ge=1, le=100)
    # Whether the app looks once a day for a newer version of itself, and where
    check_app_updates: bool = True
    app_releases_url: str = "https://api.github.com/repos/Arpit104147/harnassLLM/releases/latest"
    request_timeout_s: float = 300.0
    # Unlimited per-chunk streaming read wait (`None`) so CPU/iGPU prefill on long prompts never aborts at 300s
    stream_read_timeout_s: float | None = None

    # iGPU Hot-Prompt & Rollover thresholds
    soft_token_cap: int = 10_000
    online_token_cap: int = 0  # the same for models at a service. 0: the app decides, see `chat_limits`
    rollover_floor_tokens: int = 2_800
    checkpoint_floor_tokens: int = 1_500
    max_output_tokens: int = 3_072
    cache_prompt: bool = True
    # For a headless run on somebody's server: ask only for what every OpenAI compatible server knows, and
    # leave temperature and thinking to it. Never saved
    plain_server: bool = False
    reasoning_effort: str = ""
    temperature: float | None = None
    igpu_ctx_warn_threshold: int = 32_768
    recommended_ctx_min: int = 16_384
    recommended_ctx_max: int = 24_576
    rollover_mode: RolloverMode = RolloverMode.AUTO
    auto_rollover_strategy: AutoStrategy = "archive"
    rollover_keep_recent_turns: int = 2
    auto_rollover_silent: bool = True

    # Bounded tool / scratch / recall limits
    fs_read_line_cap: int = 110
    scratch_line_cap: int = 100
    scratch_char_cap: int = 1_500
    recall_line_cap: int = 80
    web_line_cap: int = 75

    # Graphify AST pipeline bounds
    auto_index_graph: bool = True
    graph_max_code_files: int = 4_000
    graph_max_total_files: int = 12_000
    graph_refresh_debounce_s: float = 5.0

    # Safety & loop defaults
    web_enabled: bool = False
    terminal_mode: TerminalMode = TerminalMode.ADVANCED
    max_steps_per_turn: int = 60  # only a safety limit: a message that goes in circles ends sooner. 0: no limit
    online_max_steps: int = 60  # the same for models at a service. Every step costs money there, so there is always a limit
    # The app takes only skills that fit, mostly one to three. More of them make a small model worse
    max_skills: int = 5
    doom_loop_threshold: int = 2
    # After the third same step, the app tells the model what went wrong. If that is not enough, it gets one fresh start
    help_when_stuck: bool = True
    benchmark_mode: bool = False  # headless eval override (never persisted to settings.json)
    saved_workspaces: list[str] = Field(default_factory=list)
    # The user's profile. The longer text keeps its old name, so that saved instructions stay
    profile_name: str = ""
    profile_call: str = ""  # what the model should call the user
    profile_work: str = ""
    chat_instructions: str = ""  # how to answer, and what else the model should know
    profile_in_code: bool = True
    second_look: bool = True  # look over finished work again: a task of a long job, a Code answer that changed code
    test_after_answer: bool = False  # run the project's tests after an answer that changed files
    verify_after_edit: bool = True  # prompt once to verify code edits with `run` when no tests ran
    explore_tool: bool = True  # expose the isolated read-only `explore` sub-agent in Code mode
    code_craft_review: bool = False  # opt-in one-pass craft self-review on multi-file/large edits
    page_check: bool = True  # open a web page the model has built once, in a hidden browser without internet
    browser_tool: bool = False  # in Code, the model may drive a hidden browser on the project and its dev servers
    rule_check: bool = True  # compare finished work with the rules of the task
    # How carefully finished work is checked, apart from how long the model thinks. See engine/verification.py.
    # "auto" lets the app pick, but it never picks more than "balanced" by itself for a model at a service
    verification_level: Literal["auto", "fast", "balanced", "deep", "extreme"] = "balanced"
    # Limits for repairs of one task of a long job. 0: the level decides, or there is no limit
    repair_max_tries: int = Field(default=0, ge=0, le=10)
    repair_max_minutes: int = Field(default=0, ge=0, le=1_440)
    repair_max_tokens: int = Field(default=0, ge=0, le=100_000_000)
    repair_max_cost: float = Field(default=0.0, ge=0.0, le=1_000.0)  # in the currency of the service
    # 0.9.4 phase 02: language servers that are already installed (tools/lsp.py). Nothing is downloaded
    lsp_enabled: bool = True
    lsp_idle_seconds: int = Field(default=300, ge=10, le=86_400)  # a server nobody asked for this long ends
    # 0.9.4 phase 03: one search over the code (words, names, the map, a language server), see engine/retrieval.py
    retrieval_context: bool = True  # in Code, name the few places in the code that fit a question, behind it
    retrieval_embeddings: bool = False  # also compare meanings, only with an embedding model the user already has
    # 0.9.4 phase 05: tool calls that the engine keeps to their schema, by a grammar made of the tools.
    # "auto" only for engines known to do it (the built-in engine and LM Studio). It can slow a small model
    constrained_tool_calls: Literal["off", "auto"] = "off"
    # 0.9.4 phase 07: adaptive reasoning. Where no effort is picked, the app may choose one for each message.
    # Off: an unset effort stays the model's usual one, and the app only suggests. Auto in the composer always lets it choose
    adaptive_reasoning: bool = False
    # 0.9.4 phase 09: mutation testing. Off by default; "deep" runs it at Deep and Extreme, "extreme" only at Extreme
    mutation_testing: Literal["off", "deep", "extreme"] = "off"
    mutation_max_mutants: int = Field(default=20, ge=1, le=500)  # small mistakes tried in one run
    mutation_max_seconds: int = Field(default=300, ge=10, le=3_600)  # for the whole run, the first test run included
    # 0.9.4 phase 10: the browser as a step of the checks, and real frame numbers
    browser_evidence: bool = False  # what the browser found counts in the checks of finished work; Deep and Extreme turn it on
    browser_gpu: bool = False  # the model's hidden browser draws with the graphics card, not the processor
    # 0.9.4 phase 11: cloud-only Multi-Agent Mode. Off until the user turns it on in Settings and accepts its warning.
    # Only the route in server/routes_agents.py changes these; models never can, see engine/agent_policy.py
    multi_agent_enabled: bool = False
    multi_agent_confirmed: str = ""  # when the user accepted the warning, as an ISO time. Empty: never
    multi_agent_mode: Literal["sequential", "parallel"] = "sequential"
    multi_agent_max_agents: int = Field(default=4, ge=1, le=12)
    multi_agent_max_parallel: int = Field(default=2, ge=1, le=6)  # agents at work at the same time
    multi_agent_max_tokens: int = Field(default=200_000, ge=1_000, le=100_000_000)
    multi_agent_max_cost: float = Field(default=1.0, ge=0.01, le=1_000.0)  # estimated, in the currency of the service
    multi_agent_max_minutes: int = Field(default=30, ge=1, le=1_440)
    multi_agent_seal: str = ""  # the signature of these settings. Without the right one they do not count at the next start
    _agents_confirmed: str = PrivateAttr(default="")  # the confirmation that this process knows to be the user's own
    disabled_skills: list[str] = Field(default_factory=list)
    ignored_notes: list[str] = Field(default_factory=list)  # projects whose AGENTS.md is not used
    # Cross-chat memory, data sandbox, and voice mode preferences (v0.4.9)
    memory_enabled: bool = True
    data_analysis_enabled: bool = False
    voice_speaker: str = "kokoro"  # which model reads out, see voice/catalog.py
    voice_person: str = ""  # which of its voices, empty for its first one
    voice_listener: str = "moonshine-tiny"  # which model writes down what is said
    voice_language: str = ""  # what is spoken into the microphone, empty when the model should find out
    voice_speed: float = Field(default=1.0, ge=0.7, le=1.5)
    voice_cues: bool = True  # say aloud when the app waits for the user
    voice_pause_ms: int = Field(default=1200, ge=500, le=3000)  # so long a pause ends what was said
    voice_programs: dict[str, str] = Field(default_factory=dict)  # engines the user built, by the name of the engine
    voice_releases_url: str = "https://api.github.com/repos"  # tests use a stand-in
    auth_token: str | None = Field(default=None, repr=False, exclude=True)

    @property
    def spaces_dir(self) -> Path:
        """Folder holding shared Chat Spaces documents."""
        return self.global_config_dir.expanduser().resolve() / "spaces"

    @property
    def voice_dir(self) -> Path:
        """Folder of the engines and models for speaking and listening."""
        return self.global_config_dir.expanduser().resolve() / "voice"

    def resolve_workspace(self) -> Path:
        """Return resolved absolute workspace path."""
        return self.workspace_root.expanduser().resolve()

    @property
    def chats_dir(self) -> Path:
        """Folder that Chat mode uses in place of a project."""
        return self.global_config_dir.expanduser().resolve() / "chats"

    @property
    def settings_json_path(self) -> Path:
        """Path to persisted user settings JSON under global config directory."""
        return self.global_config_dir.expanduser().resolve() / "settings.json"

    @classmethod
    def load_with_user_settings(
        cls,
        *,
        workspace_root: Path | None = None,
        global_config_dir: Path | None = None,
        **overrides: Any,
    ) -> HarnessConfig:
        """Instantiate HarnessConfig merged with persisted `~/.config/local-harness/settings.json`."""
        env_cfg_dir = os.environ.get("HARNASS_CONFIG_DIR", "").strip()
        cfg_dir = (
            global_config_dir.expanduser().resolve()
            if global_config_dir is not None
            else (
                Path(env_cfg_dir).expanduser().resolve()
                if env_cfg_dir
                else (Path.home() / ".config" / "local-harness").resolve()
            )
        )
        data, damaged = _read_json(cfg_dir / "settings.json")
        store, stored, locked = _open_marks(data, cfg_dir)
        if "default_provider" not in data and (used := _provider_of_last_chat(cfg_dir / "sessions.db")):
            # The app once started with LM Studio. Who used it like that keeps it.
            data["default_provider"] = used
        if workspace_root is not None:
            data["workspace_root"] = workspace_root
        data["global_config_dir"] = cfg_dir
        if "benchmark_mode" not in overrides and _env_truthy("HARNASS_BENCHMARK_MODE"):
            data["benchmark_mode"] = True
        for k, v in overrides.items():
            if v is not None:
                data[k] = v
        if "online_token_cap" not in data and isinstance(data.get("soft_token_cap"), int):
            # Up to 0.8.11, one number was for all models. Who chose it keeps it for the ones at a service, too
            chosen = data["soft_token_cap"] != cls.model_fields["soft_token_cap"].default
            data["online_token_cap"] = data["soft_token_cap"] if chosen else 0
        if "online_max_steps" not in data and isinstance(data.get("max_steps_per_turn"), int):
            data["online_max_steps"] = data["max_steps_per_turn"]  # up to 0.9.0, there was one number, too
        try:
            cfg = cls(**data)
        except ValidationError as problem:
            cfg = cls(**_without_wrong_values(data, problem))
        cfg._store, cfg._stored, cfg._locked = store, stored, locked
        if damaged:
            cfg._problem = f"The file with your settings is damaged, so the app started with the standard ones. A copy of it is in {damaged}."
        if cfg.benchmark_mode:
            if overrides.get("max_steps_per_turn") is None:
                cfg.max_steps_per_turn = cfg.online_max_steps = BENCHMARK_MAX_STEPS
            if overrides.get("soft_token_cap") is None:
                cfg.soft_token_cap = cfg.online_token_cap = BENCHMARK_SOFT_TOKEN_CAP
            if overrides.get("test_after_answer") is None:
                cfg.test_after_answer = True
            if overrides.get("verify_after_edit") is None:
                cfg.verify_after_edit = True
            if overrides.get("explore_tool") is None:
                cfg.explore_tool = True
            # Not measured with a benchmark yet, and a false alarm costs more there than it helps
            cfg.page_check = cfg.rule_check = False
        cfg._saved = cfg._settings_now()
        return cfg

    def most_steps(self, *, online: bool) -> int:
        """How many steps one message may take, with a model at a service or on this computer."""
        most = self.online_max_steps if online else self.max_steps_per_turn
        return most if most > 0 else NO_LIMIT

    def with_benchmark_overrides(
        self,
        *,
        benchmark_mode: bool | None = None,
        max_steps: int | None = None,
        soft_token_cap: int | None = None,
        test_after_answer: bool | None = None,
        verify_after_edit: bool | None = None,
        explore_tool: bool | None = None,
    ) -> HarnessConfig:
        """Return a copy with benchmark-mode overrides applied without touching persisted settings."""
        active = self.benchmark_mode if benchmark_mode is None else benchmark_mode
        updates: dict[str, Any] = {"benchmark_mode": active}
        if max_steps is not None:
            updates["max_steps_per_turn"] = updates["online_max_steps"] = max_steps
        elif active:
            updates["max_steps_per_turn"] = updates["online_max_steps"] = BENCHMARK_MAX_STEPS
        if soft_token_cap is not None:
            updates["soft_token_cap"] = updates["online_token_cap"] = soft_token_cap
        elif active:
            updates["soft_token_cap"] = updates["online_token_cap"] = BENCHMARK_SOFT_TOKEN_CAP
        if test_after_answer is not None:
            updates["test_after_answer"] = test_after_answer
        elif active:
            updates["test_after_answer"] = True
        if verify_after_edit is not None:
            updates["verify_after_edit"] = verify_after_edit
        elif active:
            updates["verify_after_edit"] = True
        if explore_tool is not None:
            updates["explore_tool"] = explore_tool
        elif active:
            updates["explore_tool"] = True
        copy = self.model_copy(update=updates)
        copy._saved = copy._settings_now()  # these are only for this run
        return copy

    def with_openai_env(
        self,
        *,
        base_url: str = "",
        api_key: str = "",
        provider: str | None = None,
    ) -> tuple[HarnessConfig, ProviderType]:
        """Resolve OpenAI-compatible endpoint from CLI flags > env vars > settings.json."""
        eff_url = (base_url or os.environ.get("OPENAI_BASE_URL", "")).strip()
        eff_key = (api_key or os.environ.get("OPENAI_API_KEY", "")).strip()
        updates: dict[str, Any] = {}
        if eff_url:
            updates["custom_url"] = eff_url
        if eff_key:
            updates["custom_api_key"] = eff_key
        chosen_provider = (
            ProviderType(provider)
            if provider
            else (ProviderType.OPENAI_COMPAT if eff_url else self.default_provider)
        )
        return (self.model_copy(update=updates) if updates else self), chosen_provider

    @property
    def problem(self) -> str:
        """What the user should know about the file with the settings, or nothing."""
        return self._problem

    def _settings_now(self) -> dict[str, Any]:
        return self.model_dump(mode="json", include=set(USER_SETTINGS))

    def save_user_settings(self) -> Path:
        """Write what was changed here. What else is in the file stays, also names that this version does not know."""
        path = self.settings_json_path
        payload, now = read_json_object(path), self._settings_now()
        for name, value in now.items():
            payload[name] = _merged(self._saved.get(name), value, payload[name]) if name in payload else value
        if self._store:
            self._put_keys_away(payload)
        write_private(path, json.dumps(payload, indent=2) + "\n")
        self._saved = now
        return path

    def _keys(self) -> dict[str, str]:
        """Every key the user gave, by the name it has in the store."""
        fields = type(self).model_fields
        own = {name: getattr(self, name) for name in KEY_SETTINGS if getattr(self, name) not in ("", fields[name].default)}
        return own | {f"cloud_keys.{service}": key for service, key in self.cloud_keys.items() if key}

    def _put_keys_away(self, payload: dict[str, Any]) -> None:
        """Move keys into the password store and leave a mark in the file. What does not get there stays in the file."""
        assert self._store
        keys = self._keys()
        if new := {name: key for name, key in keys.items() if self._stored.get(name) != key}:
            self._stored |= {name: keys[name] for name in self._store.put(new)}
        if gone := [name for name in self._stored if name not in keys]:
            self._store.delete(gone)
            self._stored = {name: key for name, key in self._stored.items() if name in keys}
        for name, key in keys.items():
            first, _, service = name.partition(".")
            place, at = (payload[first], service) if service else (payload, first)
            if place.get(at) == key and self._stored.get(name) == key:
                place[at] = MARK

    def use_key_store(self) -> None:
        """Keep keys in the password store of the system from now on, and move those that are still in the file."""
        self._store = self._store or KeyStore(str(self.global_config_dir))
        if any(self._stored.get(name) != key for name, key in self._keys().items()):
            self.save_user_settings()

    def is_encrypted(self, name: str) -> bool:
        """Whether a key is in the password store of the system, and not in the file."""
        key = self._keys().get(name)
        return self._store is not None and key is not None and self._stored.get(name) == key
