"""Tests for a first start: which model server is used, and what the check of a model says."""

import json
import re
from pathlib import Path

import httpx
import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.worklog import EnginePreflightCheck
from harnass.models import LoadedModelInfo, PreflightReport
from harnass.providers import LMStudioAdapter
from harnass.providers.base import BaseProviderAdapter, ProviderError
from harnass.storage import SessionStore


def _provider(folder: Path) -> ProviderType:
    return HarnessConfig.load_with_user_settings(global_config_dir=folder).default_provider


async def _chat_with(folder: Path, provider: ProviderType) -> None:
    store = SessionStore(folder / "sessions.db")
    await store.initialize()
    await store.create_session(workspace_root=folder, provider=provider, active_model_id="m")
    await store.close()


async def test_a_new_installation_starts_with_the_built_in_engine(tmp_path: Path) -> None:
    assert _provider(tmp_path) == ProviderType.LLAMA_CPP
    await _chat_with(tmp_path, ProviderType.LLAMA_CPP)
    assert _provider(tmp_path) == ProviderType.LLAMA_CPP, "chatting changes nothing"


async def test_somebody_who_used_the_app_before_keeps_their_model_server(tmp_path: Path) -> None:
    await _chat_with(tmp_path, ProviderType.LM_STUDIO)
    assert _provider(tmp_path) == ProviderType.LM_STUDIO
    # The choice is in the settings from the first change on, whatever the chats say later
    HarnessConfig.load_with_user_settings(global_config_dir=tmp_path).save_user_settings()
    await _chat_with(tmp_path, ProviderType.LLAMA_CPP)
    assert _provider(tmp_path) == ProviderType.LM_STUDIO


async def test_a_saved_choice_comes_first(tmp_path: Path) -> None:
    await _chat_with(tmp_path, ProviderType.LM_STUDIO)
    (tmp_path / "settings.json").write_text(json.dumps({"default_provider": "unsloth"}))
    assert _provider(tmp_path) == ProviderType.UNSLOTH_STUDIO


@pytest.mark.parametrize("content", [b"", b"no database at all"])
def test_a_damaged_database_does_not_stop_the_start(tmp_path: Path, content: bytes) -> None:
    (tmp_path / "sessions.db").write_bytes(content)
    assert _provider(tmp_path) == ProviderType.LLAMA_CPP


_JARGON = re.compile(
    r"igpu|context_length|kv|q8|flash attention|provider|preflight|unified|headroom|swap|weights|port \d|http|error",
    re.IGNORECASE,
)


class _Server(BaseProviderAdapter):
    def __init__(self, *models: LoadedModelInfo, failure: Exception | None = None) -> None:
        self._models = list(models)
        self._failure = failure

    async def list_models(self) -> list[LoadedModelInfo]:
        if self._failure:
            raise self._failure
        return self._models

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request, cancel_event=None):  # type: ignore[no-untyped-def]
        yield


async def _check(provider: ProviderType, *models: dict, failure: Exception | None = None) -> PreflightReport:
    server = _Server(*(LoadedModelInfo(provider=provider, **m) for m in models), failure=failure)
    report = await EnginePreflightCheck.run(server, provider, "small-model", HarnessConfig())
    for line in [*report.warnings, *report.recommendations]:
        assert not _JARGON.search(line), line
        assert line[0].isupper() and line.endswith("."), line
    return report


@pytest.mark.parametrize("provider", list(ProviderType))
async def test_the_check_says_what_to_do_when_nothing_answers(provider: ProviderType) -> None:
    failure = ProviderError("Failed to query http://localhost:1234: ConnectError: All attempts failed")
    failure.__cause__ = httpx.ConnectError("refused")
    report = await _check(provider, failure=failure)
    assert not report.ok and report.warnings and report.recommendations


async def test_the_check_passes_on_a_reason_that_only_the_server_knows() -> None:
    report = await _check(ProviderType.OPENAI_COMPAT, failure=ProviderError("The server wants a key."))
    assert report.warnings == ["The server wants a key."]


async def test_the_check_says_what_to_do_about_the_model() -> None:
    ready = {"model_id": "small-model", "context_length": 16_384}
    assert not (await _check(ProviderType.LM_STUDIO, ready)).warnings, "nothing to say about a model that is ready"

    missing = await _check(ProviderType.LM_STUDIO)
    assert missing.warnings and missing.recommendations
    waiting = await _check(ProviderType.LM_STUDIO, {**ready, "is_loaded": False})
    assert waiting.warnings and "LM Studio" in waiting.recommendations[0]
    # The built-in engine loads it by itself, so there is nothing to do
    alone = await _check(ProviderType.LLAMA_CPP, {**ready, "is_loaded": False, "context_length": None})
    assert not alone.warnings and "first message" in alone.recommendations[0]

    long = LMStudioAdapter(HarnessConfig())._make_warning(250_000)
    assert "250,000" in (await _check(ProviderType.LM_STUDIO, {**ready, "igpu_warning": long})).warnings[0]
    short = await _check(ProviderType.LM_STUDIO, {**ready, "context_length": 4_096})
    assert "4,096" in short.recommendations[0]
