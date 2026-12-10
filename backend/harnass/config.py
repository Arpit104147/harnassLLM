"""Runtime configuration and defaults for the local LLM harness."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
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
    unsloth_url: str = "http://localhost:8000"
    unsloth_api_key: str = ""
    prefer_anthropic_endpoint: bool = False
    request_timeout_s: float = 300.0

    # iGPU Hot-Prompt & Rollover thresholds
    soft_token_cap: int = 10_000
    rollover_floor_tokens: int = 2_800
    checkpoint_floor_tokens: int = 1_500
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

    def resolve_workspace(self) -> Path:
        """Return resolved absolute workspace path."""
        return self.workspace_root.expanduser().resolve()
