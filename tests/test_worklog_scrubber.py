"""Tests for secret scrubbing, disk WORKLOG.md / HANDOFF.md, and iGPU preflight."""

from pathlib import Path

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.worklog import EnginePreflightCheck, SecretScrubber, WorklogManager
from harnass.models import LoadedModelInfo, ModelDialect, StepRecord
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk


def test_secret_scrubber_redacts_keys_and_tokens() -> None:
    raw = (
        "OPENAI_API_KEY=sk-proj-abc1234567890xyz\n"
        "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9\n"
        "ghp_1234567890abcdef1234567890abcdef\n"
        "AKIAIOSFODNN7EXAMPLE\n"
        "-----BEGIN RSA PRIVATE KEY-----\nSECRET_BODY\n-----END RSA PRIVATE KEY-----"
    )
    scrubbed = SecretScrubber.scrub(raw)
    assert "sk-proj-abc1234567890xyz" not in scrubbed
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in scrubbed
    assert "ghp_1234567890abcdef" not in scrubbed
    assert "AKIAIOSFODNN7EXAMPLE" not in scrubbed
    assert "SECRET_BODY" not in scrubbed
    assert "[REDACTED" in scrubbed


def test_worklog_and_handoff_append_scrubbed_steps(tmp_path: Path) -> None:
    worklog = tmp_path / "WORKLOG.md"
    handoff = tmp_path / "HANDOFF.md"

    step1 = StepRecord(
        step_number=1,
        model_id="google/gemma-4-26b-a4b-qat",
        intent="Edit auth middleware",
        action="fs_edit",
        target="src/auth.py",
        status="OK",
    )
    step2 = StepRecord(
        step_number=2,
        model_id="google/gemma-4-26b-a4b-qat",
        intent="Run auth unit tests",
        action="exec_cmd",
        target="pytest tests/test_auth.py",
        status="ERROR",
        mistake_diagnosis="Forgot to handle ExpiredSignatureError",
        error_snippet="AssertionError with token=sk-unsloth-secretkey999999",
        scratch_log_path=".harness/scratch/cmd_002.log",
    )

    WorklogManager.append_step(worklog, handoff, step1, [step1])
    WorklogManager.append_step(worklog, handoff, step2, [step1, step2])

    wl_text = worklog.read_text(encoding="utf-8")
    ho_text = handoff.read_text(encoding="utf-8")
    assert "### Step 2" in wl_text
    assert "Mistake / Diagnosis:" in wl_text
    assert "Forgot to handle ExpiredSignatureError" in wl_text
    assert "sk-unsloth-secretkey999999" not in wl_text
    assert ".harness/scratch/cmd_002.log" in wl_text
    assert "Unresolved Errors / Blockers" in ho_text
    assert "google/gemma-4-26b-a4b-qat" in ho_text


class _DummyPreflightAdapter(BaseProviderAdapter):
    def __init__(self, models: list[LoadedModelInfo]) -> None:
        self._models = models

    async def list_models(self) -> list[LoadedModelInfo]:
        return self._models

    async def health_check(self) -> bool:
        return True

    async def stream_chat(self, request: ProviderRequest, cancel_event=None):
        if False:
            yield ProviderStreamChunk()


async def test_igpu_preflight_warns_above_32k_and_high_ram(tmp_path: Path) -> None:
    cfg = HarnessConfig(workspace_root=tmp_path)
    adapter = _DummyPreflightAdapter(
        [
            LoadedModelInfo(
                model_id="unsloth/qwen4-35b-a3b",
                provider=ProviderType.LM_STUDIO,
                context_length=250_000,
                dialect=ModelDialect.QWEN4_HYBRID,
                igpu_warning="Loaded context_length=250,000 exceeds iGPU safe limit (32,768)",
                is_loaded=True,
            )
        ]
    )
    report = await EnginePreflightCheck.run(
        adapter, ProviderType.LM_STUDIO, "unsloth/qwen4-35b-a3b", cfg
    )
    assert report.ok is True
    assert report.loaded_context_length == 250_000
    assert len(report.warnings) == 2
    assert "250,000" in report.warnings[0]
    assert "36.5 GB" in report.warnings[1]
