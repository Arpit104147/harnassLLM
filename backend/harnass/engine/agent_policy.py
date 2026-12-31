"""Who may start extra model agents: only the user, only for a model at a cloud service, only after the warning.

Multi-Agent Mode and the Explore sub-agent that asks the model are both extra model calls. A model on this
computer never gets them, and no model can turn them on: only the Settings route of the app does, with the
user's own confirmation of `WARNING_TITLE` and `WARNING_TEXT`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from harnass.config import HarnessConfig, ProviderType
from harnass.models import SessionInfo
from harnass.providers.cloud_services import split_id

WARNING_TITLE = "WARNING — HIGH API CREDIT CONSUMPTION"
WARNING_TEXT = (
    "Multi-Agent Mode may significantly increase API credit usage, token consumption and execution costs by "
    "running multiple independent AI agents. Enable this feature only if you understand and accept the additional costs."
)
SPEND_NOTE = "estimated; the provider may bill slightly more"

#: Where a change of the settings comes from. Only "ui" is the user at the Settings page
Source = Literal["ui", "model", "tool", "command"]

#: The settings of the mode, apart from turning it on
LIMIT_NAMES = (
    "multi_agent_mode",
    "multi_agent_max_agents",
    "multi_agent_max_parallel",
    "multi_agent_max_tokens",
    "multi_agent_max_cost",
    "multi_agent_max_minutes",
)
SETTING_NAMES = ("multi_agent_enabled", "multi_agent_confirmed", *LIMIT_NAMES)

_LOCAL = "Multi-Agent Mode and the model's Explore helper are only for models at a cloud service, not for one on this computer."


class MultiAgentRefused(PermissionError):
    """A change or a start that the rules do not allow. The message is written for the user."""


def is_cloud_model(config: HarnessConfig, session: SessionInfo) -> bool:
    """Whether the session's model runs at a cloud service. LM Studio, llama.cpp, Unsloth and a local server never do."""
    if session.provider != ProviderType.OPENAI_COMPAT or config.plain_server:
        return False
    return split_id(session.active_model_id) is not None


def confirmed(config: HarnessConfig) -> bool:
    """Whether the user accepted the warning. A time that is not one does not count."""
    try:
        datetime.fromisoformat(config.multi_agent_confirmed)
    except (TypeError, ValueError):
        return False
    return True


def may_use_llm_agents(config: HarnessConfig, session: SessionInfo) -> tuple[bool, str]:
    """Whether extra model agents may run for this session, and if not, why. True only for a cloud model,
    with Multi-Agent Mode on and its warning accepted by the user."""
    if not is_cloud_model(config, session):
        return False, _LOCAL
    if not config.multi_agent_enabled:
        return False, "Multi-Agent Mode is off. Only you can turn it on, in Settings."
    if not confirmed(config):
        return False, "Multi-Agent Mode was not confirmed with its warning in Settings."
    return True, ""


def refuse_from_model(source: Source) -> None:
    """Refuse a change of these settings that a model, a tool or a command asks for."""
    if source != "ui":
        raise MultiAgentRefused("Only you can change Multi-Agent Mode, in Settings. A model, a tool or a command cannot.")


def change_settings(
    config: HarnessConfig,
    *,
    source: Source,
    enabled: bool | None = None,
    confirmation: str = "",
    limits: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> None:
    """Change the settings of Multi-Agent Mode as the user asked. Turning it on needs the warning, word for word."""
    refuse_from_model(source)
    limits = {name: value for name, value in (limits or {}).items() if value is not None}
    if unknown := set(limits) - set(LIMIT_NAMES):
        raise MultiAgentRefused(f"These are no limits of Multi-Agent Mode: {', '.join(sorted(unknown))}.")
    if enabled and not config.multi_agent_enabled and " ".join(confirmation.split()) != " ".join(f"{WARNING_TITLE} {WARNING_TEXT}".split()):
        raise MultiAgentRefused("Multi-Agent Mode is turned on only after you confirm its warning.")
    checked = HarnessConfig.model_validate(config.model_dump(include=set(LIMIT_NAMES)) | limits)  # the same bounds
    for name in limits:
        setattr(config, name, getattr(checked, name))
    if enabled is True and not config.multi_agent_enabled:
        config.multi_agent_enabled = True
        config.multi_agent_confirmed = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    elif enabled is False:
        config.multi_agent_enabled = False
        config.multi_agent_confirmed = ""  # the next time, the warning comes again
