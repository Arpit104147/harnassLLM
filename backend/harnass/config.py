"""Runtime configuration and defaults for the local LLM harness."""

from __future__ import annotations

import json
import os
from enum import StrEnum
from pathlib import Path
from typing import Any
from pydantic import BaseModel, Field


class ProviderType(StrEnum):
    """Supported local inference backends."""

    LM_STUDIO = "lmstudio"
    UNSLOTH_STUDIO = "unsloth"
    OPENAI_COMPAT = "openai_compat"


class TerminalMode(StrEnum):
    """Three-tier deterministic terminal isolation policies."""

    BASIC = "basic"
    ADVANCED = "advanced"
    BYPASS = "bypass"


class ReasoningMode(StrEnum):
    """User-selectable reasoning effort per message."""

    FAST = "fast"
    THINK = "think"


class RolloverMode(StrEnum):
    """Controls 10k-token automatic archival rollover behavior."""

    AUTO = "auto"
    ASK = "ask"
    OFF = "off"


class HarnessConfig(BaseModel):
    """Top-level configuration tuned for iGPU 26B-36B MoE execution."""

    workspace_root: Path = Field(default_factory=Path.cwd)
    global_config_dir: Path = Field(
        default_factory=lambda: Path.home() / ".config" / "local-harness"
    )

    # Provider endpoints
    default_provider: ProviderType = ProviderType.LM_STUDIO
    lmstudio_url: str = "http://localhost:1234"
    lmstudio_api_key: str = "lmstudio"
    unsloth_url: str = "http://127.0.0.1:8888"
    unsloth_api_key: str = ""
    prefer_anthropic_endpoint: bool = False
    request_timeout_s: float = 300.0
    # Unlimited per-chunk streaming read wait (`None`) so CPU/iGPU prefill on long prompts never aborts at 300s
    stream_read_timeout_s: float | None = None

    # iGPU Hot-Prompt & Rollover thresholds
    soft_token_cap: int = 10_000
    rollover_floor_tokens: int = 2_800
    checkpoint_floor_tokens: int = 1_500
    max_output_tokens: int = 3_072
    cache_prompt: bool = True
    igpu_ctx_warn_threshold: int = 32_768
    recommended_ctx_min: int = 16_384
    recommended_ctx_max: int = 24_576
    rollover_mode: RolloverMode = RolloverMode.AUTO
    rollover_keep_recent_turns: int = 2
    auto_rollover_silent: bool = True

    # Bounded tool / scratch / recall limits
    fs_read_line_cap: int = 180
    scratch_line_cap: int = 100
    scratch_char_cap: int = 1_500
    recall_line_cap: int = 80
    web_line_cap: int = 100

    # Graphify AST pipeline bounds
    auto_index_graph: bool = True
    graph_max_code_files: int = 4_000
    graph_max_total_files: int = 12_000
    graph_refresh_debounce_s: float = 5.0

    # Safety & loop defaults
    web_enabled: bool = False
    terminal_mode: TerminalMode = TerminalMode.ADVANCED
    max_steps_per_turn: int = 12
    doom_loop_threshold: int = 2
    saved_workspaces: list[str] = Field(default_factory=list)
    auth_token: str | None = Field(default=None, repr=False, exclude=True)

    def resolve_workspace(self) -> Path:
        """Return resolved absolute workspace path."""
        return self.workspace_root.expanduser().resolve()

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
        data: dict[str, Any] = {}
        settings_path = cfg_dir / "settings.json"
        if settings_path.exists():
            try:
                loaded = json.loads(settings_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data.update(loaded)
            except (OSError, ValueError):
                pass
        if workspace_root is not None:
            data["workspace_root"] = workspace_root
        data["global_config_dir"] = cfg_dir
        for k, v in overrides.items():
            if v is not None:
                data[k] = v
        return cls(**data)

    def save_user_settings(self) -> Path:
        """Persist editable runtime preferences safely with owner-only permissions."""
        path = self.settings_json_path
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "default_provider": self.default_provider.value,
            "lmstudio_url": self.lmstudio_url,
            "lmstudio_api_key": self.lmstudio_api_key,
            "unsloth_url": self.unsloth_url,
            "unsloth_api_key": self.unsloth_api_key,
            "prefer_anthropic_endpoint": self.prefer_anthropic_endpoint,
            "soft_token_cap": self.soft_token_cap,
            "rollover_floor_tokens": self.rollover_floor_tokens,
            "checkpoint_floor_tokens": self.checkpoint_floor_tokens,
            "rollover_mode": self.rollover_mode.value,
            "rollover_keep_recent_turns": self.rollover_keep_recent_turns,
            "fs_read_line_cap": self.fs_read_line_cap,
            "scratch_line_cap": self.scratch_line_cap,
            "recall_line_cap": self.recall_line_cap,
            "web_line_cap": self.web_line_cap,
            "auto_index_graph": self.auto_index_graph,
            "terminal_mode": self.terminal_mode.value,
            "saved_workspaces": self.saved_workspaces,
        }
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return path
