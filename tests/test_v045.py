"""Targeted regression and feature tests for harnassLLM v0.4.5."""

from __future__ import annotations

import ast
import io
import json
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from harnass.config import HarnessConfig, ProviderType, TerminalMode
from harnass.engine import parser as engine_parser
from harnass.engine.second_look import find_runner
from harnass.models import ChatMessage
from harnass.permissions.broker import ApprovalScope, PermissionDecision, PermissionManager
from harnass.permissions.policy import TerminalPolicyEngine, is_elevated_package_command
from harnass.permissions.shell_parse import parse_shell
from harnass.runtime.manager import EngineStatus
from harnass.runtime.system import CpuMeter
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools import documents
from tests.fakes.pdf import make_pdf
from tests.test_chat_features import _App


def test_phase0_shell_parse_and_policy_hardening(tmp_path: Path) -> None:
    parsed = parse_shell(r"echo $'hello\nworld' 'a\'")
    assert parsed is not None
    assert parsed[0].argv[1] == "hello\nworld"

    policy = TerminalPolicyEngine()
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    sessions_db = policy.evaluate("cat local-harness/sessions.db", tmp_path, tmp_path, TerminalMode.ADVANCED)
    assert sessions_db.allowed is False and sessions_db.risk == "sensitive"
    read_chats = policy.evaluate(
        "cat ~/.local/share/local-harness/read_chats/a", tmp_path, tmp_path, TerminalMode.ADVANCED
    )
    assert read_chats.allowed is False and read_chats.risk == "sensitive"
    assert policy.evaluate("rg -u -u secret", tmp_path, tmp_path, TerminalMode.ADVANCED).requires_approval
    assert policy.evaluate("cargo --config foo.toml test", tmp_path, tmp_path, TerminalMode.ADVANCED).requires_approval
    assert policy.evaluate("ruff check --fix-only .", tmp_path, tmp_path, TerminalMode.ADVANCED).requires_approval
    assert policy.evaluate("bash <<< 'rm -rf /tmp/x'", tmp_path, tmp_path, TerminalMode.ADVANCED).allowed is False


def test_phase0_parser_and_second_look_fixes() -> None:
    node = ast.parse("not_a_tool(x=1)").body[0]
    assert engine_parser._call_from_code(node) is None

    set_call = ast.parse("read_file(paths={1, 2})").body[0]
    assert engine_parser._call_from_code(set_call) is None

    runner = find_runner("(cd backend && pytest -q)", Path("."))
    assert runner is not None and runner.kind == "pytest" and runner.folder == "backend" and runner.program == "pytest -q"


def test_phase0_cpu_meter_keeps_engine_baseline() -> None:
    meter = CpuMeter()
    with patch.object(CpuMeter, "_busy_seconds", side_effect=[1.0, 2.0, 3.0]):
        meter.percent(pid=42)
        meter.percent()  # system-only read must not prune pid 42
        assert 42 in meter._last


def test_phase1_chat_system_readers_and_elevated_package_commands(tmp_path: Path) -> None:
    policy = TerminalPolicyEngine()
    for cmd in ("free -h", "df -h", "uname -a", "lscpu", "uptime", "nproc"):
        res = policy.evaluate(cmd, tmp_path, tmp_path, TerminalMode.ADVANCED, allow_elevated=True, relax_cwd=True)
        assert res.allowed and not res.requires_approval, cmd

    assert policy.evaluate("inxi -U", tmp_path, tmp_path, TerminalMode.ADVANCED, allow_elevated=True, relax_cwd=True).requires_approval

    elevated = policy.evaluate(
        "sudo apt install htop", tmp_path, tmp_path, TerminalMode.ADVANCED, allow_elevated=True, relax_cwd=True
    )
    assert elevated.allowed and elevated.requires_approval
    assert elevated.risk == "elevated"
    rewritten = is_elevated_package_command("sudo apt install htop")
    assert rewritten is not None and rewritten[0] == "pkexec"
    assert is_elevated_package_command("sudo rm -rf /") is None


async def test_phase1_broker_elevated_never_persists_always_or_session(tmp_path: Path) -> None:
    seen: list[str] = []

    async def ask(prompt) -> PermissionDecision:
        seen.append(prompt.risk_level)
        return PermissionDecision(allowed=True, scope=ApprovalScope.ALWAYS)

    broker = PermissionManager(tmp_path / "permissions.db", approval_callback=ask)
    await broker.initialize()
    try:
        assert (tmp_path / "permissions.db").stat().st_mode & 0o777 == 0o600
        first = await broker.authorize_command(
            session_id="s1",
            workspace_root=tmp_path,
            cwd=tmp_path,
            command="sudo apt install htop",
            terminal_mode=TerminalMode.ADVANCED,
            allow_elevated=True,
            relax_cwd=True,
        )
        assert first.allowed is True
        # Calling again must prompt again even though the caller chose "always"
        await broker.authorize_command(
            session_id="s1",
            workspace_root=tmp_path,
            cwd=tmp_path,
            command="sudo apt install htop",
            terminal_mode=TerminalMode.ADVANCED,
            allow_elevated=True,
            relax_cwd=True,
        )
        assert seen == ["elevated", "elevated"]
    finally:
        await broker.close()


async def test_phase1_chat_command_endpoint(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        safe = await app.http.post(f"{app.url}/command", json={"command": "uname -s", "confirmed": False})
        assert safe.status_code == 200
        data = safe.json()
        assert data["needs_confirmation"] is False and data["ok"] is True
        assert "Linux" in data["output"]

        elev = await app.http.post(
            f"{app.url}/command", json={"command": "sudo apt install htop", "confirmed": False}
        )
        assert elev.status_code == 200
        elev_data = elev.json()
        assert elev_data["needs_confirmation"] is True and elev_data["risk"] == "elevated"


def test_phase2_pdf_ocr_tesseract_only_and_utf16_xxe(tmp_path: Path) -> None:
    raw = make_pdf(["x"], scanned=True)
    with patch("harnass.tools.documents.shutil.which", return_value=None):
        with pytest.raises(documents.DocumentProblem) as err:
            documents._read_pdf(raw)
        assert str(err.value) == documents.SCANNED

    with patch("harnass.tools.documents.shutil.which", return_value="/usr/bin/tesseract"), patch(
        "harnass.tools.documents._ocr_pdf_pages",
        return_value={1: "Scanned invoice total is 42 euros."},
    ):
        doc = documents._read_pdf(raw)
        assert doc["ocr"] == "tesseract"
        assert doc["ocr_pages"] == 1
        assert "42 euros" in doc["blocks"][0][1]

    many_scans = make_pdf(["x"] * (documents.MAX_OCR_PAGES + 1), scanned=True)
    with patch("harnass.tools.documents.shutil.which", return_value="/usr/bin/tesseract"):
        with pytest.raises(documents.DocumentProblem) as err:
            documents._read_pdf(many_scans)
        assert str(err.value) == documents.TOO_MANY_OCR_PAGES

    xml_buf = io.BytesIO()
    with zipfile.ZipFile(xml_buf, "w") as zf:
        zf.writestr("word/document.xml", '<!DOCTYPE a [<!ENTITY x "y">]><a/>'.encode("utf-16"))
    with zipfile.ZipFile(io.BytesIO(xml_buf.getvalue())) as zf:
        with pytest.raises(documents.DocumentProblem) as err:
            documents._xml(zf, "word/document.xml")
        assert str(err.value) == documents.BROKEN


async def test_phase3_fork_session_and_phase4_routed_skill(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        store: SessionStore = app.app.state.store
        sid = app.session["id"]
        u1 = await store.append_message(sid, ChatMessage(role="user", content="first question"), 1)
        a1 = await store.append_message(
            sid, ChatMessage(role="assistant", content="first answer", routed_skill="linux-help"), 1
        )
        await store.append_message(sid, ChatMessage(role="user", content="later branch"), 2)

        resp = await app.http.post(f"{app.url}/fork", json={"message_id": a1})
        assert resp.status_code == 200, resp.text
        branched = resp.json()
        assert branched["parent_session_id"] == sid
        assert branched["forked_from_message_id"] == a1
        msgs = await store.get_active_messages(branched["id"])
        assert [m.content for m in msgs] == ["first question", "first answer"]
        assert msgs[1].routed_skill == "linux-help"

        await store.mark_messages_archived(sid, [u1])
        bad = await app.http.post(f"{app.url}/fork", json={"message_id": u1})
        assert bad.status_code == 404


def test_phase5_engine_status_has_engine_kind() -> None:
    status = EngineStatus(state="ready", engine_kind="Vulkan")
    assert status.engine_kind == "Vulkan"


async def test_phase6_list_sessions_reports_active_kind(tmp_path: Path) -> None:
    async with _App(tmp_path) as app:
        store: SessionStore = app.app.state.store
        cfg: HarnessConfig = app.app.state.config
        ws = Path(app.session["workspace_root"])
        code_sess = await store.create_session(ws, ProviderType.LLAMA_CPP, "m", chat_only=False)
        res_sess = await store.create_session(ws, ProviderType.LLAMA_CPP, "m", chat_only=True, research=True)
        layout = WorkspaceLayout(ws, cfg.global_config_dir)
        (layout.sessions_dir / code_sess.id).mkdir(parents=True, exist_ok=True)
        (layout.sessions_dir / code_sess.id / "job.json").write_text(json.dumps({}), encoding="utf-8")
        (layout.sessions_dir / res_sess.id).mkdir(parents=True, exist_ok=True)
        (layout.sessions_dir / res_sess.id / "research.json").write_text(json.dumps({}), encoding="utf-8")

        listing = (await app.http.get("/sessions")).json()
        by_id = {row["id"]: row["active_kind"] for row in listing}
        assert by_id[code_sess.id] == "job"
        assert by_id[res_sess.id] == "research"
        assert by_id[app.session["id"]] == ""
