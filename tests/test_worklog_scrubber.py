"""Tests for secret scrubbing, disk WORKLOG.md / HANDOFF.md, and iGPU preflight."""

import time
from pathlib import Path

import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.engine.worklog import EnginePreflightCheck, WorklogManager
from harnass.models import LoadedModelInfo, ModelDialect, StepRecord
from harnass.providers.base import BaseProviderAdapter, ProviderRequest, ProviderStreamChunk
from harnass.scrubber import SecretScrubber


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


@pytest.mark.parametrize(
    "code",
    [
        "token = get_token(form)",
        "if token == expected:",
        "password = form.password",
        "self.api_key = api_key",
        "const token = await login();",
        'SECRET = os.environ["SECRET"]',
        "client = Client(user=user, password=password)",
        "    token=self.token,",
        "TOKEN=$(cat /run/token)",
        "API_KEY=${API_KEY:-}",
        'TOKEN = "access_token"',
        'password = "Enter your password"',
        "max_token = 4096",
        "token = None",
        "const isSecret = (x) => secret => x",
    ],
)
def test_scrubber_leaves_ordinary_code_alone(code: str) -> None:
    assert SecretScrubber.scrub(code) == code


@pytest.mark.parametrize(
    ("raw", "scrubbed"),
    [
        ("DB_PASSWORD=postgres", "DB_PASSWORD=[REDACTED]"),
        ("export AUTH_TOKEN=abc", "export AUTH_TOKEN=[REDACTED]"),
        ('SECRET_KEY = "x7!k2-9dq"', 'SECRET_KEY = "[REDACTED]"'),
        ("AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG", "AWS_SECRET_ACCESS_KEY=[REDACTED]"),
        ("api_key = 'a8f5f167f44f4964'", "api_key = '[REDACTED]'"),
        ("GET /v1?token=abc123def&page=2", "GET /v1?token=[REDACTED]&page=2"),
        ("password = Zk39fmQ2xLw81pTd", "password = [REDACTED]"),
    ],
)
def test_scrubber_redacts_literal_secrets_and_keeps_quotes(raw: str, scrubbed: str) -> None:
    assert SecretScrubber.scrub(raw) == scrubbed
    assert SecretScrubber.scrub(scrubbed) == scrubbed


def test_scrubber_redacts_a_private_key_that_was_cut_off() -> None:
    body = "\n".join(f"{i}:a1| {'QUJD' * 16}" for i in range(2, 9))
    text = f"1:49| -----BEGIN OPENSSH PRIVATE KEY-----\n{body}\n[Next: start_line=9]"
    scrubbed = SecretScrubber.scrub(text)
    assert "QUJD" not in scrubbed
    assert scrubbed.endswith("[Next: start_line=9]")


def test_scrubber_stays_fast_on_long_names_and_lines() -> None:
    awkward = "token = " + "a_" * 5000 + "1\n-----BEGIN PRIVATE KEY-----\n" + "x." * 100_000
    started = time.perf_counter()
    SecretScrubber.scrub(awkward)
    assert time.perf_counter() - started < 2.0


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
    assert "What went wrong:" in wl_text
    assert "Forgot to handle ExpiredSignatureError" in wl_text
    assert "sk-unsloth-secretkey999999" not in wl_text
    assert ".harness/scratch/cmd_002.log" in wl_text
    assert "Errors not solved yet" in ho_text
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


def _step(number: int, action: str, target: str, status: str = "OK", intent: str = "") -> StepRecord:
    return StepRecord(step_number=number, model_id="m", intent=intent or f"Invoke {action}", action=action, target=target,
                      status=status, error_snippet=None if status == "OK" else f"error {number}")  # fmt: skip


def test_an_error_that_was_solved_is_not_handed_on(tmp_path: Path) -> None:
    """The notes named an edit as open that had worked two steps later."""
    steps = [
        _step(1, "edit", "a.js", "ERROR"),
        _step(2, "read", "gone.js", "ERROR"),  # looking for a file is no work that is left
        _step(3, "edit", "a.js", intent="Let me make the edits."),
        _step(4, "run", "cd app && node --test tests.cjs 2>&1", "ERROR"),
        _step(5, "run", "python build.py", "ERROR"),
        _step(6, "edit", "b.js", "ERROR"),
        _step(7, "read", "b.js"),  # reading it again repairs nothing
        _step(8, "run", "cd app && node --check a.js && node --test tests.cjs"),
    ]
    worklog, handoff = tmp_path / ".harness" / "WORKLOG.md", tmp_path / ".harness" / "HANDOFF.md"
    for at, step in enumerate(steps, 1):
        WorklogManager.append_step(worklog, handoff, step, steps[:at])
    text = handoff.read_text("utf-8")
    left = text.split("## Errors not solved yet")[1]
    assert [line for line in left.splitlines() if line] == ["- Step 5 (`run`): `error 5`", "- Step 6 (`edit`): `error 6`"]
    assert "Invoke" not in text + worklog.read_text("utf-8") and "`edit` `a.js` — Let me make the edits." in text
    WorklogManager.append_step(worklog, handoff, _step(9, "edit", "b.js"), [*steps[5:], _step(9, "edit", "b.js")])
    assert "not solved yet" not in handoff.read_text("utf-8")


def test_the_notes_name_files_from_the_project_on_and_a_model_only_when_it_changes(tmp_path: Path) -> None:
    worklog, handoff = tmp_path / ".harness" / "WORKLOG.md", tmp_path / ".harness" / "HANDOFF.md"
    steps = [_step(1, "edit", f"{tmp_path}/js/a.js"), _step(2, "read", "/etc/hosts"), _step(3, "run", f"cd {tmp_path} && ls")]
    steps[0].model_id = "older"
    WorklogManager.append_step(worklog, handoff, steps[-1], steps)
    text = handoff.read_text("utf-8")
    assert "- **Step 1** [`older`] `OK`: `edit` `js/a.js`" in text
    assert "- **Step 2** [`m`] `OK`: `read` `/etc/hosts`" in text and f"- **Step 3** `OK`: `run` `cd {tmp_path} && ls`" in text
