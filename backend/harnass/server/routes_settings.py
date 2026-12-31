"""Routes for the settings of the app, and for the question whether the server is there."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from harnass import __version__
from harnass.config import USER_SETTINGS, AutoStrategy, HarnessConfig, ProviderType, RolloverMode, TerminalMode, mask_key
from harnass.engine.prompt import estimate_tokens
from harnass.engine.session_start import profile_text
from harnass.runtime.downloads import DownloadError, usable_folder
from harnass.runtime.manager import EngineManager
from harnass.server.routes_workspaces import dedupe_workspaces


class HealthResponse(BaseModel):
    """Daemon liveness and auth status."""

    status: str
    version: str
    auth_required: bool = False


class RuntimeSettingsResponse(BaseModel):
    """User-editable daemon configuration with masked secret previews."""

    default_provider: ProviderType
    lmstudio_url: str
    lmstudio_api_key_preview: str
    unsloth_url: str
    unsloth_api_key_preview: str
    custom_url: str
    custom_api_key_preview: str
    cloud_connected: int = 0  # services on the internet with a key
    model_folders: list[str] | None
    download_folder: str
    default_engine: str
    custom_engines: list[str]
    engine_channel: Literal["stable", "nightly"]
    engine_auto_update: bool
    check_app_updates: bool
    keep_read_chats: bool
    keep_read_chats_gb: int
    prefer_anthropic_endpoint: bool
    soft_token_cap: int
    online_token_cap: int = 0
    rollover_floor_tokens: int
    checkpoint_floor_tokens: int
    rollover_mode: RolloverMode
    auto_rollover_strategy: AutoStrategy = "archive"
    rollover_keep_recent_turns: int
    max_output_tokens: int
    max_steps_per_turn: int  # 0: no limit
    online_max_steps: int = 60
    help_when_stuck: bool = True
    max_skills: int
    fs_read_line_cap: int
    scratch_line_cap: int
    recall_line_cap: int
    web_line_cap: int
    auto_index_graph: bool
    terminal_mode: TerminalMode
    saved_workspaces: list[str] = Field(default_factory=list)
    profile_name: str = ""
    profile_call: str = ""
    profile_work: str = ""
    chat_instructions: str = ""
    profile_in_code: bool = True
    second_look: bool = True
    test_after_answer: bool = False
    verify_after_edit: bool = True
    explore_tool: bool = True
    code_craft_review: bool = False
    page_check: bool = True
    browser_tool: bool = False
    browser_gpu: bool = False
    rule_check: bool = True
    verification_level: Literal["auto", "fast", "balanced", "deep", "extreme"] = "balanced"
    repair_max_tries: int = 0  # 0: the level decides
    repair_max_minutes: int = 0  # 0: no limit
    repair_max_tokens: int = 0
    repair_max_cost: float = 0.0
    constrained_tool_calls: Literal["off", "auto"] = "off"
    adaptive_reasoning: bool = False
    # 0.9.4 phase 09: mutation testing
    mutation_testing: Literal["off", "deep", "extreme"] = "off"
    mutation_max_mutants: int = 20
    mutation_max_seconds: int = 300
    # 0.9.4 phases 02 and 03: language servers and the search over the code
    lsp_enabled: bool = True
    retrieval_context: bool = True
    memory_enabled: bool = True
    data_analysis_enabled: bool = False
    voice_speaker: str = "kokoro"
    voice_person: str = ""
    voice_listener: str = "moonshine-tiny"
    voice_language: str = ""
    voice_speed: float = 1.0
    voice_cues: bool = True
    voice_pause_ms: int = 1200
    voice_programs: dict[str, str] = Field(default_factory=dict)
    profile_tokens: int = 0  # what the profile adds to every new chat
    ignored_notes: list[str] = Field(default_factory=list)
    settings_path: str
    problem: str = ""  # what the user should know about the file with the settings


class UpdateSettingsRequest(BaseModel):
    """Partial update payload for runtime settings persisted in settings.json."""

    default_provider: ProviderType | None = None
    lmstudio_url: str | None = None
    lmstudio_api_key: str | None = None
    unsloth_url: str | None = None
    unsloth_api_key: str | None = None
    prefer_anthropic_endpoint: bool | None = None
    soft_token_cap: int | None = Field(default=None, ge=2_000, le=1_000_000)
    online_token_cap: Literal[0] | Annotated[int, Field(ge=2_000, le=1_000_000)] | None = None  # 0: the app decides
    rollover_floor_tokens: int | None = Field(default=None, ge=500, le=1_000_000)
    checkpoint_floor_tokens: int | None = Field(default=None, ge=200, le=1_000_000)
    rollover_mode: RolloverMode | None = None
    auto_rollover_strategy: AutoStrategy | None = None
    rollover_keep_recent_turns: int | None = Field(default=None, ge=1, le=50)
    max_output_tokens: int | None = Field(default=None, ge=256, le=131_072)
    max_steps_per_turn: Literal[0] | Annotated[int, Field(ge=10, le=500)] | None = None  # 0: no limit
    online_max_steps: int | None = Field(default=None, ge=10, le=500)
    help_when_stuck: bool | None = None
    max_skills: int | None = Field(default=None, ge=1, le=10)
    fs_read_line_cap: int | None = Field(default=None, ge=20, le=5_000)
    scratch_line_cap: int | None = Field(default=None, ge=20, le=5_000)
    recall_line_cap: int | None = Field(default=None, ge=20, le=5_000)
    web_line_cap: int | None = Field(default=None, ge=20, le=5_000)
    auto_index_graph: bool | None = None
    terminal_mode: TerminalMode | None = None
    saved_workspaces: list[str] | None = None
    profile_name: str | None = Field(default=None, max_length=100)
    profile_call: str | None = Field(default=None, max_length=50)
    profile_work: str | None = Field(default=None, max_length=200)
    chat_instructions: str | None = Field(default=None, max_length=2_000)
    profile_in_code: bool | None = None
    second_look: bool | None = None
    test_after_answer: bool | None = None
    verify_after_edit: bool | None = None
    explore_tool: bool | None = None
    code_craft_review: bool | None = None
    page_check: bool | None = None
    browser_tool: bool | None = None
    browser_gpu: bool | None = None
    rule_check: bool | None = None
    verification_level: Literal["auto", "fast", "balanced", "deep", "extreme"] | None = None
    repair_max_tries: int | None = Field(default=None, ge=0, le=10)
    repair_max_minutes: int | None = Field(default=None, ge=0, le=1_440)
    repair_max_tokens: int | None = Field(default=None, ge=0, le=100_000_000)
    repair_max_cost: float | None = Field(default=None, ge=0.0, le=1_000.0)
    constrained_tool_calls: Literal["off", "auto"] | None = None
    adaptive_reasoning: bool | None = None
    # 0.9.4 phase 09: mutation testing
    mutation_testing: Literal["off", "deep", "extreme"] | None = None
    mutation_max_mutants: int | None = Field(default=None, ge=1, le=500)
    mutation_max_seconds: int | None = Field(default=None, ge=10, le=3_600)
    lsp_enabled: bool | None = None
    retrieval_context: bool | None = None
    memory_enabled: bool | None = None
    data_analysis_enabled: bool | None = None
    voice_speaker: str | None = Field(default=None, max_length=60)
    voice_person: str | None = Field(default=None, max_length=60)
    voice_listener: str | None = Field(default=None, max_length=60)
    voice_language: str | None = Field(default=None, pattern=r"^([a-z]{2,3})?$")
    voice_speed: float | None = Field(default=None, ge=0.7, le=1.5)
    voice_cues: bool | None = None
    voice_pause_ms: int | None = Field(default=None, ge=500, le=3000)
    voice_programs: dict[str, str] | None = None
    disabled_skills: list[str] | None = None
    ignored_notes: list[str] | None = None
    custom_url: str | None = None
    custom_api_key: str | None = None
    model_folders: list[str] | None = None
    download_folder: str | None = None  # empty means the app's own folder
    default_engine: str | None = None
    custom_engines: list[str] | None = None
    engine_channel: Literal["stable", "nightly"] | None = None
    engine_auto_update: bool | None = None
    check_app_updates: bool | None = None
    keep_read_chats: bool | None = None
    keep_read_chats_gb: int | None = Field(default=None, ge=1, le=100)

    @field_validator("profile_name", "profile_call", "profile_work", "chat_instructions", mode="before")
    @classmethod
    def _trim(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


# The key belongs to the server at this address. Another one must not get it
_KEY_OF = {"custom_url": "custom_api_key", "unsloth_url": "unsloth_api_key", "lmstudio_url": "lmstudio_api_key"}


def _host(address: str) -> str:
    """The computer that an address leads to. Another port on this one is still the same computer."""
    try:
        name = urlparse(address if "://" in address else f"http://{address}").hostname or ""
    except ValueError:
        return address
    return "localhost" if name == "::1" or re.fullmatch(r"localhost|127(\.\d+){3}|0\.0\.0\.0", name) else name


def build_settings_router(
    cfg: HarnessConfig, engine_manager: EngineManager, forget_adapters: Callable[[], Awaitable[None]], *, auth_required: bool
) -> APIRouter:
    router = APIRouter()

    @router.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            version=__version__,
            auth_required=auth_required,
        )

    def _settings_response() -> RuntimeSettingsResponse:
        shown = set(USER_SETTINGS) & RuntimeSettingsResponse.model_fields.keys()
        return RuntimeSettingsResponse(
            **cfg.model_dump(include=shown),
            lmstudio_api_key_preview=mask_key(cfg.lmstudio_api_key),
            unsloth_api_key_preview=mask_key(cfg.unsloth_api_key),
            custom_api_key_preview=mask_key(cfg.custom_api_key),
            cloud_connected=len(cfg.cloud_keys),
            settings_path=str(cfg.settings_json_path),
            problem=cfg.problem,
            profile_tokens=estimate_tokens(profile_text(cfg)),
        )

    @router.get("/settings", response_model=RuntimeSettingsResponse)
    async def get_settings() -> RuntimeSettingsResponse:
        return _settings_response()

    @router.patch("/settings", response_model=RuntimeSettingsResponse)
    async def update_settings(body: UpdateSettingsRequest, request: Request) -> RuntimeSettingsResponse:
        # 0.9.4 phase 11: Multi-Agent Mode changes only through its own route, with its warning
        sent = await request.json()
        if isinstance(sent, dict) and any(str(name).startswith("multi_agent") for name in sent):
            raise HTTPException(status_code=403, detail="Multi-Agent Mode is changed only in its own part of Settings.")
        if body.download_folder:
            try:
                body.download_folder = str(usable_folder(body.download_folder))
            except DownloadError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        for url, key in _KEY_OF.items():
            address = getattr(body, url)
            if address is not None and getattr(body, key) is None and _host(address) != _host(getattr(cfg, url)):
                setattr(body, key, HarnessConfig.model_fields[key].default)
        endpoint_changed = False
        library_changed = any(
            changed is not None for changed in (body.model_folders, body.custom_engines, body.download_folder)
        )
        for field_name in USER_SETTINGS:
            val = getattr(body, field_name, None)  # the keys of services have a page of their own
            if val is None:
                continue
            if field_name == "saved_workspaces":
                val = dedupe_workspaces(val)
            endpoint_changed |= field_name.endswith(("_url", "_api_key", "_endpoint"))
            setattr(cfg, field_name, val)

        cfg.save_user_settings()
        if library_changed:
            await engine_manager.rescan()
        if endpoint_changed:
            await forget_adapters()
        return _settings_response()

    return router
