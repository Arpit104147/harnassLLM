"""Who may start extra model agents: only the user, only for a model at a cloud service, only after the warning.

Multi-Agent Mode and the Explore sub-agent that asks the model are both extra model calls. A model on this
computer never gets them, and no model can turn them on: only the Settings route of the app does, with the
user's own confirmation of `WARNING_TITLE` and `WARNING_TEXT`.

A program that a model has started, such as a test, can write files and reach the server. So a confirmation counts
only when this process has seen the user give it, or when it is signed with a key from the password store of the
system. And the route asks for a key that only the window has, see `WindowKeys`.
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
from datetime import UTC, datetime
from typing import Any, Literal

from harnass.config import HarnessConfig, ProviderType
from harnass.models import SessionInfo
from harnass.providers.cloud_services import split_id
from harnass.runtime.key_store import KeyStore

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

NO_PASSWORD = "This server runs without a password (--no-auth), so any program could turn on Multi-Agent Mode. Start it with one."
NOT_THE_WINDOW = (
    "The app cannot tell that this comes from you, because this window was opened after a chat had begun to work. "
    "Close harnassLLM, start it again, and do this from its window."
)
_SEAL_KEY = "multi_agent_seal"  # its name in the password store
_LOCAL = "Multi-Agent Mode and the model's Explore helper are only for models at a cloud service, not for one on this computer."


class MultiAgentRefused(PermissionError):
    """A change or a start that the rules do not allow. The message is written for the user."""


def is_cloud_model(config: HarnessConfig, session: SessionInfo) -> bool:
    """Whether the session's model runs at a cloud service. LM Studio, llama.cpp, Unsloth and a local server never do."""
    if session.provider != ProviderType.OPENAI_COMPAT or config.plain_server:
        return False
    return split_id(session.active_model_id) is not None


def confirmed(config: HarnessConfig) -> bool:
    """Whether the user accepted the warning, as far as this process knows for sure. What a file says does not count."""
    return bool(config.multi_agent_confirmed) and config.multi_agent_confirmed == config._agents_confirmed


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
    is_on = config.multi_agent_enabled and confirmed(config)
    if enabled and not is_on and " ".join(confirmation.split()) != " ".join(f"{WARNING_TITLE} {WARNING_TEXT}".split()):
        raise MultiAgentRefused("Multi-Agent Mode is turned on only after you confirm its warning.")
    checked = HarnessConfig.model_validate(config.model_dump(include=set(LIMIT_NAMES)) | limits)  # the same bounds
    for name in limits:
        setattr(config, name, getattr(checked, name))
    if enabled is True and not is_on:
        config.multi_agent_enabled = True
        config.multi_agent_confirmed = config._agents_confirmed = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    elif enabled is False:
        config.multi_agent_enabled = False
        config.multi_agent_confirmed = config._agents_confirmed = ""  # the next time, the warning comes again


# ---------------------------------------------------------------------- what the settings file may say


def _sealed(config: HarnessConfig, key: str) -> str:
    said = json.dumps(config.model_dump(mode="json", include=set(SETTING_NAMES)), sort_keys=True)
    return hmac.new(key.encode(), said.encode(), "sha256").hexdigest()


def seal(config: HarnessConfig) -> None:
    """Sign these settings, so that they still count at the next start.

    With a new key each time, so that an older file cannot be put back. Without a password store of the system they
    count only until the app closes.
    """
    key, store = secrets.token_urlsafe(32), config._store
    config.multi_agent_seal = _sealed(config, key) if store and store.put({_SEAL_KEY: key}) else ""


def check_saved(config: HarnessConfig) -> None:
    """At the start: what the file says of Multi-Agent Mode counts only with its signature. Else the mode is off."""
    standard = HarnessConfig.model_fields
    raised = [n for n in LIMIT_NAMES if getattr(config, n) != standard[n].default]
    if not config.multi_agent_enabled and not raised:
        return
    if config.multi_agent_seal:
        store = config._store or KeyStore(str(config.global_config_dir))
        key = store.get([_SEAL_KEY]).get(_SEAL_KEY, "")
        if key and hmac.compare_digest(_sealed(config, key), config.multi_agent_seal):
            config._agents_confirmed = config.multi_agent_confirmed
            return
    config.multi_agent_enabled, config.multi_agent_confirmed, config.multi_agent_seal = False, "", ""
    for name in raised:
        setattr(config, name, standard[name].default)


# ---------------------------------------------------------------------- the window


class WindowKeys:
    """What shows that a wish comes from the window of the app, and not from a program that knows its password.

    A window gets a key when it opens. Keys are only in the memory of the window and of this process, and none is
    given any more once a chat has begun to work, because from then on a program of the model can be running.
    """

    _WORKS = re.compile(r"/(?:sessions|workspaces/git|mcp|servers)(?:/|$)")

    def __init__(self, has_password: bool) -> None:
        self.has_password = has_password
        self._keys: set[str] = set()
        self._closed = False

    def give(self) -> str:
        """A key for a window that has just opened. Empty when it cannot be told any more who asks."""
        if self._closed or not self.has_password:
            return ""
        key = secrets.token_urlsafe(32)
        self._keys.add(key)
        return key

    def look_at(self, method: str, path: str) -> None:
        """Give no key any more from the first request on that can start a program."""
        if method not in ("GET", "PATCH") and self._WORKS.match(path):
            self._closed = True

    def check(self, key: str) -> None:
        """Refuse what does not come from the window."""
        if not self.has_password:
            raise MultiAgentRefused(NO_PASSWORD)
        if not any([hmac.compare_digest(key.encode(), known.encode()) for known in self._keys]):
            raise MultiAgentRefused(NOT_THE_WINDOW)
