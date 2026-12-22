"""Tests for Hashline FS tools, Read-Before-Edit, AST pre-check, and Shadow Snapshots."""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harnass.config import HarnessConfig, ProviderType
from harnass.models import SessionInfo, ToolCall
from harnass.permissions import ApprovalScope, PermissionDecision, PermissionManager
from harnass.storage import WorkspaceLayout
from harnass.tools import (
    FileSystemTools,
    SnapshotManager,
    format_hashline,
    line_hash,
    parse_anchor,
)


async def _make_fs(
    tmp_path: Path,
    *,
    auto_approve_edits: bool = True,
    line_cap: int = 10,
) -> tuple[FileSystemTools, PermissionManager, SnapshotManager, SessionInfo]:
    ws = tmp_path / "repo"
    ws.mkdir(exist_ok=True)
    cfg = HarnessConfig(
        workspace_root=ws,
        global_config_dir=tmp_path / ".global",
        fs_read_line_cap=line_cap,
    )
    layout = WorkspaceLayout(ws, cfg.global_config_dir)
    layout.ensure_initialized()

    async def _allow_or_deny(_req) -> PermissionDecision:
        return PermissionDecision(
            allowed=auto_approve_edits,
            scope=ApprovalScope.ONCE if auto_approve_edits else ApprovalScope.DENY,
            reason="ok" if auto_approve_edits else "User rejected edit.",
        )

    perms = PermissionManager(
        layout.global_config_dir / "permissions.db",
        approval_callback=_allow_or_deny,
        auto_allow_workspace_reads=True,
        auto_allow_workspace_edits=auto_approve_edits,
    )
    await perms.initialize()
    snaps = SnapshotManager(layout)
    fs = FileSystemTools(config=cfg, permissions=perms, snapshots=snaps)
    session = SessionInfo(
        id="sess_fs_1",
        workspace_root=str(ws),
        title="FS Test",
        provider=ProviderType.LM_STUDIO,
        active_model_id="google/gemma-4-26b-a4b-qat",
    )
    return fs, perms, snaps, session


def test_hashline_format_and_anchor_parser() -> None:
    formatted = format_hashline(42, "def hello():\n")
    ln, h = parse_anchor(formatted)
    assert ln == 42
    assert h == line_hash("def hello():")
    assert formatted.startswith(f"42:{h}| def hello():")

    with pytest.raises(ValueError, match="Invalid Hashline anchor"):
        parse_anchor("bad-anchor")


async def test_fs_read_pagination_binary_and_sensitive_gating(tmp_path: Path) -> None:
    fs, perms, _, session = await _make_fs(tmp_path, auto_approve_edits=False, line_cap=5)
    ws = Path(session.workspace_root)
    try:
        long_file = ws / "notes.txt"
        long_file.write_text("\n".join(f"line_{i}" for i in range(1, 13)) + "\n", encoding="utf-8")

        res1 = await fs.fs_read(session, ToolCall(id="1", name="fs_read", arguments={"path": "notes.txt"}))
        assert res1.ok is True
        assert "(lines 1-5 of 12)" in res1.output
        assert "Next: start_line=6" in res1.output

        # Binary rejection
        bin_file = ws / "data.bin"
        bin_file.write_bytes(b"\x00\x01\x02binary")
        res_bin = await fs.fs_read(session, ToolCall(id="2", name="fs_read", arguments={"path": "data.bin"}))
        assert res_bin.ok is False
        assert "binary file" in (res_bin.error or "")

        # Sensitive `.env` triggers approval callback even inside workspace
        env_file = ws / ".env"
        env_file.write_text("SECRET=top\n", encoding="utf-8")
        res_env = await fs.fs_read(session, ToolCall(id="3", name="fs_read", arguments={"path": ".env"}))
        assert res_env.ok is False

        # Truncated Python read appends remainder symbol outline & missing path suggests non-sensitive matches
        big_py = ws / "module_big.py"
        big_py.write_text(
            "\n".join([f"x_{i} = {i}" for i in range(1, 7)] + ["", "def target_handler():", "    return True"]),
            encoding="utf-8",
        )
        trunc_res = await fs.fs_read(
            session, ToolCall(id="4", name="fs_read", arguments={"path": "module_big.py"})
        )
        assert trunc_res.ok is True
        assert "[Next: start_line=6]" in trunc_res.output
        assert "def target_handler:L8" in trunc_res.output

        typo_res = await fs.fs_read(
            session, ToolCall(id="5", name="fs_read", arguments={"path": "module_bgi.py"})
        )
        assert typo_res.ok is False
        assert "module_big.py" in (typo_res.error or "")
        assert ".env" not in (typo_res.error or "")
    finally:
        await perms.close()


async def test_read_before_edit_hashline_patch_ast_check_and_snapshots(tmp_path: Path) -> None:
    fs, perms, snaps, session = await _make_fs(tmp_path, auto_approve_edits=True, line_cap=100)
    ws = Path(session.workspace_root)
    try:
        mod_py = ws / "calc.py"
        original = "def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n"
        mod_py.write_text(original, encoding="utf-8")

        # 1. Read-Before-Edit rejects unread file with fresh Hashline preview
        res_unread = await fs.fs_edit(
            session,
            ToolCall(
                id="e1",
                name="fs_edit",
                arguments={"path": "calc.py", "edits": [{"target": "a + b", "replacement": "a + b + 0"}]},
            ),
        )
        assert res_unread.ok is False
        assert "not been read yet" in (res_unread.error or "")
        assert f"1:{line_hash('def add(a, b):')}|" in (res_unread.error or "")

        # 2. Read file cleanly
        res_read = await fs.fs_read(session, ToolCall(id="r1", name="fs_read", arguments={"path": "calc.py"}))
        assert res_read.ok is True

        # 3. Pre-commit Python AST check rejects invalid syntax WITHOUT modifying disk!
        l2 = f"2:{line_hash('    return a + b')}"
        res_bad_ast = await fs.fs_edit(
            session,
            ToolCall(
                id="e2",
                name="fs_edit",
                arguments={
                    "path": "calc.py",
                    "edits": [{"start_anchor": l2, "end_anchor": l2, "new": "    return (a + b"}],
                },
            ),
        )
        assert res_bad_ast.ok is False
        assert "SyntaxError" in (res_bad_ast.error or "")
        assert mod_py.read_text(encoding="utf-8") == original

        # 4. Stale Hashline anchor fails cleanly
        res_stale = await fs.fs_edit(
            session,
            ToolCall(
                id="e3",
                name="fs_edit",
                arguments={
                    "path": "calc.py",
                    "edits": [{"start_anchor": "2:ff", "end_anchor": "2:ff", "new": "    return a - b"}],
                },
            ),
        )
        assert res_stale.ok is False
        assert "Stale Hashline anchor mismatch" in (res_stale.error or "")

        # 5. Multi-edit reverse-line Hashline patch applies cleanly & records snapshot step_1
        l5 = f"5:{line_hash('    return a * b')}"
        res_ok = await fs.fs_edit(
            session,
            ToolCall(
                id="e4",
                name="fs_edit",
                arguments={
                    "path": "calc.py",
                    "edits": [
                        {"start_anchor": l2, "end_anchor": l2, "new": "    res = a + b\n    return res"},
                        {"start_anchor": l5, "end_anchor": l5, "new": "    return a * b * 1"},
                    ],
                },
            ),
            step_id=1,
        )
        assert res_ok.ok is True
        patched = mod_py.read_text(encoding="utf-8")
        assert "res = a + b" in patched and "return a * b * 1" in patched
        # Fresh anchors returned directly by fs_edit let chained edits proceed without re-reading
        assert "Fresh anchors:" in res_ok.output
        shifted_anchor = f"3:{line_hash('    return res')}"
        assert f"{shifted_anchor}|" in res_ok.output

        # 6. External disk modification invalidates read state
        mod_py.write_text(patched + "# external edit\n", encoding="utf-8")
        res_ext = await fs.fs_edit(
            session,
            ToolCall(
                id="e5",
                name="fs_edit",
                arguments={"path": "calc.py", "edits": [{"target": "res = a + b", "replacement": "res = a"}]},
            ),
        )
        assert res_ext.ok is False
        assert "changed on disk since last read" in (res_ext.error or "")

        # 7. Brand-new file creation (no prior fs_read) + JSON syntax guard + Snapshot undo
        res_bad_json = await fs.fs_edit(
            session,
            ToolCall(
                id="e6",
                name="fs_edit",
                arguments={"path": "config.json", "content": '{"bad": [1, }'},
            ),
        )
        assert res_bad_json.ok is False
        assert "JSON syntax error" in (res_bad_json.error or "")
        assert not (ws / "config.json").exists()

        res_bad_js = await fs.fs_edit(
            session,
            ToolCall(
                id="e6b",
                name="fs_edit",
                arguments={"path": "broken.js", "content": "function x( { return 1; }"},
            ),
        )
        assert res_bad_js.ok is False
        assert not (ws / "broken.js").exists()

        res_new_py = await fs.fs_edit(
            session,
            ToolCall(
                id="e7",
                name="fs_edit",
                arguments={"path": "new_helper.py", "content": "def helper():\n    return 42\n"},
            ),
            step_id=2,
        )
        assert res_new_py.ok is True
        assert (ws / "new_helper.py").exists()

        # Verify snapshots restore both modified and created-new files accurately
        listed = snaps.list_snapshots(session.id)
        assert [s.step_id for s in listed] == [1, 2]
        snaps.restore_snapshot(session.id, 1)
        assert mod_py.read_text(encoding="utf-8") == original
        snaps.restore_snapshot(session.id, 2)
        assert not (ws / "new_helper.py").exists()

        # 8. CRLF line endings are preserved on edits
        crlf_file = ws / "win.txt"
        crlf_file.write_bytes(b"alpha=1\r\nbeta=2\r\ngamma=3\r\n")
        assert (await fs.fs_read(session, ToolCall(id="rcrlf", name="fs_read", arguments={"path": "win.txt"}))).ok
        b_hash = line_hash("beta=2")
        res_crlf = await fs.fs_edit(
            session,
            ToolCall(
                id="ecrlf",
                name="fs_edit",
                arguments={
                    "path": "win.txt",
                    "edits": [{"start_anchor": f"2:{b_hash}", "end_anchor": f"2:{b_hash}", "new": "beta=22"}],
                },
            ),
            step_id=3,
        )
        assert res_crlf.ok is True
        assert crlf_file.read_bytes() == b"alpha=1\r\nbeta=22\r\ngamma=3\r\n"
    finally:
        await perms.close()


async def test_a_busy_computer_does_not_stop_an_edit(tmp_path: Path, monkeypatch) -> None:
    """The first start of node can take seconds. The app waits, stays usable, and does not crash."""
    fs, perms, _, session = await _make_fs(tmp_path, auto_approve_edits=True)
    waited: list[float] = []

    def never_ready(command: list[str], *, timeout: float, **_: object) -> None:
        with pytest.raises(RuntimeError):  # not in the thread that also answers the interface
            asyncio.get_running_loop()
        waited.append(timeout)
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr("harnass.tools.fs.shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("harnass.tools.fs.subprocess.run", never_ready)
    try:
        result = await _call(fs, session, "fs_edit", path="app.js", content="let a = 1;\n")
        assert result.ok, result.error
        assert (Path(session.workspace_root) / "app.js").read_text() == "let a = 1;\n"
        assert waited and waited[0] >= 10
    finally:
        await perms.close()


async def _call(fs: FileSystemTools, session: SessionInfo, tool: str, **arguments):
    return await getattr(fs, tool)(session, ToolCall(id="t", name=tool, arguments=arguments))


async def test_fs_edit_does_not_quote_files_the_user_has_not_approved(tmp_path: Path) -> None:
    fs, perms, _, session = await _make_fs(tmp_path, auto_approve_edits=False)
    ws = Path(session.workspace_root)
    asked: list[str] = []
    approve = False

    async def _record(req) -> PermissionDecision:
        asked.append(req.action.value)
        return PermissionDecision(allowed=approve, scope=ApprovalScope.ONCE, reason="answered")

    perms.approval_callback = _record
    outside = tmp_path / "outside.txt"
    outside.write_text("TOPSECRET outside\n", encoding="utf-8")
    env = ws / ".env"
    env.write_text("".join(f"LINE_{i}: TOPSECRET\n" for i in range(1, 41)), encoding="utf-8")
    try:
        for path in (".env", str(outside)):
            res = await _call(fs, session, "fs_edit", path=path, content="x")
            assert res.ok is False
            assert "TOPSECRET" not in (res.error or "")
            assert "call `fs_read` first" in (res.error or "")
        assert asked == []

        # One approved read covers what it showed, not the rest of the file
        approve = True
        read = await _call(fs, session, "fs_read", path=".env", start_line=1, end_line=2)
        assert read.ok is True
        anchor = f"1:{line_hash('LINE_1: TOPSECRET')}"
        for bad in ("30:aa", "1:00"):
            res = await _call(
                fs, session, "fs_edit", path=".env", edits=[{"start_anchor": bad, "new": "x"}]
            )
            assert res.ok is False
            assert "TOPSECRET" not in (res.error or "")
        assert asked == ["fs_read"]
        res = await _call(
            fs, session, "fs_edit", path=".env", edits=[{"start_anchor": anchor, "new": "LINE_1: y"}]
        )
        assert res.ok is True
        assert asked == ["fs_read", "fs_edit"]
    finally:
        await perms.close()


@pytest.mark.parametrize(
    ("before", "line", "new", "after"),
    [
        (b"# caf\xe9 \xa3\nx = 1\n", 2, "x = 2", b"# caf\xe9 \xa3\nx = 2\n"),
        (b"\xef\xbb\xbfx = 1\ny = 1\n", 2, "y = 2", b"\xef\xbb\xbfx = 1\ny = 2\n"),
        (b"a = 1\n\x0c\nb = 1\n", 3, "b = 2", b"a = 1\n\x0c\nb = 2\n"),
        (b"a = 1\r\nb = 1\nc = 1\r\n", 2, "b = 2", b"a = 1\r\nb = 2\nc = 1\r\n"),
        (b"a = 1\nb = 1", 2, "b = 2\nc = 3", b"a = 1\nb = 2\nc = 3"),
    ],
    ids=["latin-1", "utf-8 bom", "form feed", "mixed line endings", "no final newline"],
)
@pytest.mark.parametrize("style", ["anchor", "target"])
async def test_fs_edit_changes_only_the_edited_lines(
    tmp_path: Path, before: bytes, line: int, new: str, after: bytes, style: str
) -> None:
    fs, perms, snaps, session = await _make_fs(tmp_path, line_cap=100)
    target = Path(session.workspace_root) / "legacy.py"
    target.write_bytes(before)
    old_line = f"{new.split(' ')[0]} = 1"
    try:
        read = await _call(fs, session, "fs_read", path="legacy.py")
        assert f"{line}:{line_hash(old_line)}| {old_line}" in read.output
        assert "\ufffd" not in read.output
        edit = (
            {"start_anchor": f"{line}:{line_hash(old_line)}", "new": new}
            if style == "anchor"
            else {"target": old_line, "replacement": new}
        )
        res = await fs.fs_edit(
            session,
            ToolCall(id="e", name="fs_edit", arguments={"path": "legacy.py", "edits": [edit]}),
            step_id=1,
        )
        assert res.ok is True, res.error
        assert target.read_bytes() == after
        snaps.restore_snapshot(session.id, 1)
        assert target.read_bytes() == before
    finally:
        await perms.close()


async def test_fs_edit_target_can_span_remove_and_append_lines(tmp_path: Path) -> None:
    fs, perms, _, session = await _make_fs(tmp_path, line_cap=100)
    target = Path(session.workspace_root) / "notes.txt"
    cases = [
        ("a\nb\nc\n", "a\nb", "A", "A\nc\n"),
        ("a\nb\nc\n", "b\n", "", "a\nc\n"),
        ("a\nb\nc\n", "c", "", "a\nb\n"),
        ("a\nb\nc\n", "b", "b1\nb2", "a\nb1\nb2\nc\n"),
        ("a\nbXc\nd\n", "X", "\n", "a\nb\nc\nd\n"),
        ("a  \nb\n", "a\nb", "z", "z\n"),
        ("", "", "first", "first\n"),
    ]
    try:
        for before, old, new, after in cases:
            target.write_text(before, encoding="utf-8")
            assert (await _call(fs, session, "fs_read", path="notes.txt")).ok
            res = await _call(
                fs, session, "fs_edit", path="notes.txt", edits=[{"target": old, "replacement": new}]
            )
            assert res.ok is True, (before, old, res.error)
            assert target.read_text(encoding="utf-8") == after
    finally:
        await perms.close()


async def test_fs_edit_refuses_text_it_cannot_save_and_hidden_secrets(tmp_path: Path) -> None:
    fs, perms, _, session = await _make_fs(tmp_path, line_cap=100)
    ws = Path(session.workspace_root)
    try:
        legacy = ws / "legacy.txt"
        legacy.write_bytes(b"caf\xe9\n")
        assert (await _call(fs, session, "fs_read", path="legacy.txt")).ok
        res = await _call(
            fs, session, "fs_edit", path="legacy.txt", edits=[{"target": "caf", "replacement": "→"}]
        )
        assert res.ok is False and "saved as cp1252" in (res.error or "")
        assert legacy.read_bytes() == b"caf\xe9\n"

        # The model saw `[REDACTED]` for this value; writing it back would destroy the real one
        conf = ws / "conf.py"
        original = 'API_KEY = "a8f5f167f44f4964"\nDEBUG = True\n'
        conf.write_text(original, encoding="utf-8")
        assert (await _call(fs, session, "fs_read", path="conf.py")).ok
        res = await _call(
            fs, session, "fs_edit", path="conf.py", content='API_KEY = "[REDACTED]"\nDEBUG = False\n'
        )
        assert res.ok is False and "[REDACTED]" in (res.error or "")
        assert conf.read_text(encoding="utf-8") == original
        res = await _call(
            fs, session, "fs_edit", path="conf.py", edits=[{"target": "True", "replacement": "False"}]
        )
        assert res.ok is True
        assert conf.read_text(encoding="utf-8") == original.replace("True", "False")
    finally:
        await perms.close()


_FAKE_RIPGREP = """#!{python}
import json, re, sys
args = sys.argv[1:]
with open({log!r}, "a") as log:
    log.write(json.dumps(args) + "\\n")
pattern, target = args[args.index("-e") + 1], args[args.index("--") + 1]
if "--fixed-strings" in args:
    pattern = re.escape(pattern)
try:
    found = [f"./a.py:{{n}}:{{line}}" for n, line in enumerate(open("a.py").read().splitlines(), 1) if re.search(pattern, line)]
except re.error as exc:
    sys.stderr.write(f"regex parse error: {{exc}}")
    sys.exit(2)
print("\\n".join(found), end="")
sys.exit(0 if found else 1)
"""


async def test_grep_passes_any_pattern_safely_to_ripgrep(tmp_path: Path, monkeypatch) -> None:
    fs, perms, _, session = await _make_fs(tmp_path)
    ws = Path(session.workspace_root)
    (ws / "a.py").write_text("def foo(x) -> None:\n    pass\n", encoding="utf-8")
    log = tmp_path / "calls.log"
    fake = tmp_path / "bin" / "rg"
    fake.parent.mkdir()
    fake.write_text(_FAKE_RIPGREP.format(python=sys.executable, log=str(log)), encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    try:
        # An invalid regex and a leading dash used to come back as "(no matches)"
        for pattern in ("def foo", "def foo(", "-> None"):
            res = await _call(fs, session, "fs_search", mode="grep", pattern=pattern)
            assert res.ok is True and "a.py:1:def foo" in res.output, pattern
        # An option must stay a pattern: `--pre` would start a program for every file
        res = await _call(fs, session, "fs_search", mode="grep", pattern="--pre=python3")
        assert res.output == "(no matches)"
        for line in log.read_text().splitlines():
            args = json.loads(line)
            assert not any(a.startswith("--pre") for a in args if a != args[args.index("-e") + 1])
    finally:
        await perms.close()


async def test_fs_search_glob_grep_and_archive(tmp_path: Path) -> None:
    fs, perms, _, session = await _make_fs(tmp_path, auto_approve_edits=True)
    ws = Path(session.workspace_root)
    layout = WorkspaceLayout(ws, tmp_path / ".global")
    paths = layout.session_paths(session.id)
    try:
        (ws / "src").mkdir()
        (ws / "src" / "engine.py").write_text("def compute_hash():\n    return 99\n", encoding="utf-8")
        (ws / "node_modules").mkdir()
        (ws / "node_modules" / "ignored.js").write_text("compute_hash\n", encoding="utf-8")
        (paths.archive_dir / "chunk_001.md").write_text(
            "Archived decision: selected Hashline v2 format.\n", encoding="utf-8"
        )

        glob_res = await fs.fs_search(
            session,
            ToolCall(id="s1", name="fs_search", arguments={"mode": "glob", "pattern": "*.py"}),
        )
        assert glob_res.ok is True
        assert "src/engine.py" in glob_res.output

        grep_res = await fs.fs_search(
            session,
            ToolCall(id="s2", name="fs_search", arguments={"mode": "grep", "pattern": "compute_hash"}),
        )
        assert grep_res.ok is True
        assert "engine.py" in grep_res.output
        assert "ignored.js" not in grep_res.output
        assert str(ws) not in grep_res.output

        # fs_read and fs_edit report compact workspace-relative headers too
        rd = await fs.fs_read(session, ToolCall(id="s2b", name="fs_read", arguments={"path": "src/engine.py"}))
        assert rd.ok is True and rd.output.startswith("# src/engine.py ")
        assert str(ws) not in rd.output

        arch_res = await fs.fs_search(
            session,
            ToolCall(
                id="s3",
                name="fs_search",
                arguments={
                    "mode": "grep",
                    "pattern": "Hashline v2",
                    "path": f".harness/sessions/{session.id}/archive",
                },
            ),
        )
        assert arch_res.ok is True
        assert "chunk_001.md:1:" in arch_res.output

        # Sensitive files and internal harness/graph directories must not leak into grep
        (ws / ".env").write_text("SECRET_TOKEN=compute_hash_secret\n", encoding="utf-8")
        (ws / "private.key").write_text("KEY=compute_hash_key\n", encoding="utf-8")
        (ws / "graphify-out").mkdir(exist_ok=True)
        (ws / "graphify-out" / "graph.json").write_text('{"n":"compute_hash"}\n', encoding="utf-8")
        (ws / ".harness" / "WORKLOG.md").write_text("compute_hash internal\n", encoding="utf-8")
        grep_safe = await fs.fs_search(
            session,
            ToolCall(id="s4", name="fs_search", arguments={"mode": "grep", "pattern": "compute_hash"}),
        )
        assert grep_safe.ok is True
        assert "engine.py" in grep_safe.output
        assert ".env" not in grep_safe.output
        assert "private.key" not in grep_safe.output
        assert "graph.json" not in grep_safe.output
        assert "WORKLOG.md" not in grep_safe.output
    finally:
        await perms.close()
