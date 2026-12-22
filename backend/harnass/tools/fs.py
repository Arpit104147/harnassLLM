"""Hashline file tools (fs_read, fs_edit, fs_search) with AST validation & snapshots."""

from __future__ import annotations

import ast
import asyncio
import codecs
import difflib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harnass.config import HarnessConfig
from harnass.models import SessionInfo, ToolCall, ToolExecutionResult
from harnass.permissions.broker import PermissionManager
from harnass.permissions.policy import is_sensitive_path
from harnass.scrubber import REDACTION_MARKER_RE, SecretScrubber
from harnass.storage.db import SessionStore
from harnass.tools.snapshots import SnapshotManager


_MAX_FILE_BYTES = 5 * 1024 * 1024
_IGNORED_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        "graphify-out",
        "target",
        "dist",
    }
)
_ANCHOR_RE = re.compile(r"^\s*(\d+)\s*:\s*([0-9a-fA-F]{2})(?:\|.*)?$")
_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")


def decode_text(raw: bytes) -> tuple[str, str]:
    """Decode file bytes losslessly: `text.encode(encoding)` gives back exactly `raw`."""
    utf8 = "utf-8-sig" if raw.startswith(codecs.BOM_UTF8) else "utf-8"
    for encoding in (utf8, "cp1252"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1"), "latin-1"  # maps every byte, so it cannot fail


def split_lines(text: str, *, keepends: bool = False) -> list[str]:
    """Split on real line endings only.

    `str.splitlines()` also splits on form feeds, U+0085 and U+2028. That shifts line
    numbers away from what editors show and drops those characters when lines are rejoined.
    """
    lines = _LINE_RE.findall(text)
    return lines if keepends else [ln.rstrip("\r\n") for ln in lines]


def _line_ending(raw_line: str) -> str:
    return raw_line[len(raw_line.rstrip("\r\n")) :]


def _dominant_line_ending(text: str) -> str:
    crlf = text.count("\r\n")
    return "\r\n" if crlf and crlf * 2 >= text.count("\n") else "\n"


def _with_line_endings(new_lines: list[str], replaced: list[str], default: str) -> list[str]:
    """Give replacement lines the endings of the raw lines they replace.

    The last one keeps the old last ending, so a file without a final newline stays that way.
    `replaced` is empty only when text is added to an empty file.
    """
    ending = (_line_ending(replaced[0]) if replaced else "") or default
    out = [ln + ending for ln in new_lines]
    if out and replaced:
        out[-1] = new_lines[-1] + _line_ending(replaced[-1])
    return out


def _writes_redaction_marker(old_text: str, new_text: str) -> bool:
    """True when an edit would save the scrubber's marker over a secret it was hiding."""

    def count(text: str) -> int:
        return len(REDACTION_MARKER_RE.findall(text))

    before = count(old_text)
    return count(new_text) > before and count(SecretScrubber.scrub(old_text)) > before


def _unified_diff(old_text: str, new_text: str, name: str, *, is_new: bool) -> list[str]:
    """Diff for the approval prompt, one entry per line."""
    diff = difflib.unified_diff(
        split_lines(old_text, keepends=True),
        split_lines(new_text, keepends=True),
        fromfile="/dev/null" if is_new else f"a/{name}",
        tofile=f"b/{name}",
    )
    # Without this, a last line that has no newline runs into the next diff line
    return [
        ln if ln.endswith(("\n", "\r")) else f"{ln}\n\\ No newline at end of file\n"
        for ln in diff
    ]


def line_hash(line_text: str) -> str:
    """Compute compact 2-char hex content hash for a single line without line ending."""
    cleaned = line_text.rstrip("\r\n")
    return f"{zlib.crc32(cleaned.encode('utf-8')) & 0xFF:02x}"


def format_hashline(line_no: int, line_text: str) -> str:
    """Render one line as `42:a3| code`."""
    cleaned = line_text.rstrip("\r\n")
    return f"{line_no}:{line_hash(cleaned)}| {cleaned}"


def parse_anchor(anchor: str) -> tuple[int, str]:
    """Parse `42:a3` (or `42:a3| ...`) into `(42, 'a3')`."""
    m = _ANCHOR_RE.match(str(anchor))
    if not m:
        raise ValueError(
            f"Invalid Hashline anchor `{anchor}`. Expected `<line>:<2hex>` like `42:a3`."
        )
    return int(m.group(1)), m.group(2).lower()


@dataclass
class ReadRecord:
    """Tracks exact file hash and read lines per session for Read-Before-Edit safety."""

    file_sha256: str
    line_hashes: dict[int, str] = field(default_factory=dict)
    read_lines: set[int] = field(default_factory=set)


def _is_binary_bytes(sample: bytes) -> bool:
    return b"\x00" in sample[:8192]


def _is_archive_path(abs_path: Path) -> bool:
    """Return True if path resides inside `.harness/sessions/<id>/archive`."""
    s = str(abs_path)
    return f"{os.sep}.harness{os.sep}sessions{os.sep}" in s and "archive" in abs_path.parts


def _is_readonly_log_path(abs_path: Path) -> bool:
    """Return True for internal read-only `.harness` archive, scratch, and worklog files."""
    if ".harness" not in abs_path.parts:
        return False
    return (
        _is_archive_path(abs_path)
        or "scratch" in abs_path.parts
        or abs_path.name in ("WORKLOG.md", "HANDOFF.md")
    )


def _display_path(target: Path, ws_root: Path) -> str:
    """Return concise workspace-relative path when inside `ws_root`, else full path."""
    try:
        rel = target.resolve().relative_to(ws_root.resolve())
        return rel.as_posix() or "."
    except ValueError:
        return str(target)


# Usually it takes 50 ms, but the first start of node on a busy computer can take several seconds
_NODE_CHECK_SECONDS = 15


def _validate_syntax(abs_path: Path, new_text: str) -> str | None:
    """Check the syntax of Python, JSON and JavaScript before anything is written to disk."""
    suffix = abs_path.suffix.lower()
    if suffix == ".py":
        try:
            ast.parse(new_text, filename=str(abs_path))
        except SyntaxError as exc:
            return f"Python SyntaxError at line {exc.lineno}: {exc.msg} ({(exc.text or '').strip()})"
        return None

    if suffix == ".json":
        try:
            json.loads(new_text)
        except json.JSONDecodeError as exc:
            return f"JSON syntax error at line {exc.lineno}, col {exc.colno}: {exc.msg}"
        return None

    if suffix in (".js", ".mjs", ".cjs") and shutil.which("node"):
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=suffix, encoding="utf-8", delete=True
        ) as tf:
            tf.write(new_text)
            tf.flush()
            try:
                proc = subprocess.run(
                    ["node", "--check", tf.name],
                    capture_output=True,
                    text=True,
                    timeout=_NODE_CHECK_SECONDS,
                )
            except subprocess.TimeoutExpired:
                return None  # a computer that is too busy to check is no reason to refuse the edit
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout).strip().splitlines()
                return f"JS syntax error: {' '.join(err[:3])}"
    return None


_SYMBOL_DEF_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?"
    r"(?:def|class|function|interface|type|enum|fn|func|struct|impl)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
_MD_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")


def _remainder_symbol_outline(
    abs_path: Path,
    text: str,
    lines: list[str],
    *,
    after_line: int,
    limit: int = 15,
) -> str:
    """Extract compact symbol/heading landmarks after `after_line` to save pagination."""
    suffix = abs_path.suffix.lower()
    entries: list[str] = []

    if suffix == ".py":
        try:
            tree = ast.parse(text)
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if node.lineno > after_line:
                        kind = "class " if isinstance(node, ast.ClassDef) else "def "
                        entries.append(f"{kind}{node.name}:L{node.lineno}")
                    if isinstance(node, ast.ClassDef):
                        for child in node.body:
                            if (
                                isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                                and child.lineno > after_line
                            ):
                                entries.append(f"{node.name}.{child.name}:L{child.lineno}")
                                if len(entries) >= limit:
                                    break
                if len(entries) >= limit:
                    break
            if entries:
                return ", ".join(entries[:limit])
        except SyntaxError:
            pass

    for ln_no, raw_ln in enumerate(lines[after_line:], start=after_line + 1):
        if suffix in (".md", ".markdown"):
            hm = _MD_HEADING_RE.match(raw_ln)
            if hm:
                entries.append(f"{hm.group(2)[:36]}:L{ln_no}")
        else:
            sm = _SYMBOL_DEF_RE.match(raw_ln)
            if sm:
                entries.append(f"{sm.group(1)}:L{ln_no}")
        if len(entries) >= limit:
            break
    return ", ".join(entries)


def _suggest_similar_paths(ws_root: Path, raw_path: str, limit: int = 3) -> list[str]:
    """Return top closest non-sensitive workspace file paths for typos/missing paths."""
    if not ws_root.exists() or not ws_root.is_dir():
        return []
    q_clean = raw_path.strip().strip("./").lower()
    q_name = Path(raw_path).name.lower()
    if not q_name:
        return []

    scored: list[tuple[float, str]] = []
    scanned = 0
    for root, dirs, files in os.walk(ws_root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in _IGNORED_DIRS and d != ".harness")
        for fname in sorted(files):
            fpath = Path(root) / fname
            if is_sensitive_path(fpath):
                continue
            scanned += 1
            if scanned > 3000:
                break
            rel = fpath.relative_to(ws_root).as_posix()
            f_low = fname.lower()
            r_low = rel.lower()
            if f_low == q_name:
                score = 2.0
            else:
                name_ratio = difflib.SequenceMatcher(None, q_name, f_low).ratio()
                rel_ratio = difflib.SequenceMatcher(None, q_clean, r_low).ratio()
                bonus = 0.25 if (q_name in f_low or q_clean in r_low) else 0.0
                score = max(name_ratio, rel_ratio) + bonus
            if score >= 0.48:
                scored.append((score, rel))
        if scanned > 3000:
            break

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [rel for _, rel in scored[:limit]]


class FileSystemTools:
    """Implements bounded `fs_read`, Hashline+AST `fs_edit`, and `fs_search`."""

    def __init__(
        self,
        *,
        config: HarnessConfig,
        permissions: PermissionManager,
        snapshots: SnapshotManager,
        store: SessionStore | None = None,
    ) -> None:
        self.config = config
        self.permissions = permissions
        self.snapshots = snapshots
        self.store = store
        # session_id -> {resolved_path: ReadRecord}
        self._read_state: dict[str, dict[Path, ReadRecord]] = {}
        # session_id -> next step counter for local edit snapshots when called standalone
        self._local_edit_seq: dict[str, int] = {}

    def _resolve_path(self, raw_path: str, workspace_root: Path) -> Path:
        p = Path(raw_path).expanduser()
        if not p.is_absolute():
            p = workspace_root / p
        return p.resolve()

    def _record_file_state(
        self, session_id: str, abs_path: Path, raw_text: str, lines_seen: set[int]
    ) -> None:
        sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
        lines = split_lines(raw_text)
        hashes = {i + 1: line_hash(ln) for i, ln in enumerate(lines)}
        sess_map = self._read_state.setdefault(session_id, {})
        prev = sess_map.get(abs_path)
        combined_seen = (
            (prev.read_lines | lines_seen) if prev and prev.file_sha256 == sha else lines_seen
        )
        sess_map[abs_path] = ReadRecord(
            file_sha256=sha,
            line_hashes=hashes,
            read_lines=combined_seen,
        )

    def _hashline_window(self, lines: list[str], center: int, radius: int = 12) -> str:
        lo = max(1, center - radius)
        hi = min(len(lines), center + radius)
        return "\n".join(format_hashline(i, lines[i - 1]) for i in range(lo, hi + 1))

    @staticmethod
    def _post_edit_anchors(
        old_lines: list[str],
        new_lines: list[str],
        *,
        max_anchor_lines: int = 10,
    ) -> str:
        """Return compact fresh `line:hash|` anchors around edited spans for chained edits."""
        if not new_lines:
            return ""
        if not old_lines:
            hi = min(len(new_lines), max_anchor_lines)
            return "\n".join(format_hashline(i, new_lines[i - 1]) for i in range(1, hi + 1))

        spans: list[tuple[int, int]] = []
        matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
        for tag, _i1, _i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            lo = max(1, j1)
            hi = min(len(new_lines), max(j1 + 1, j2) + 1)
            if spans and lo <= spans[-1][1] + 1:
                spans[-1] = (spans[-1][0], max(spans[-1][1], hi))
            else:
                spans.append((lo, hi))

        chosen: list[int] = []
        for lo, hi in spans:
            for ln in range(lo, hi + 1):
                if ln not in chosen:
                    chosen.append(ln)
                if len(chosen) >= max_anchor_lines:
                    break
            if len(chosen) >= max_anchor_lines:
                break
        if not chosen:
            chosen = list(range(1, min(len(new_lines), 5) + 1))
        return "\n".join(format_hashline(ln, new_lines[ln - 1]) for ln in chosen)

    async def fs_read(
        self, session: SessionInfo, tc: ToolCall
    ) -> ToolExecutionResult:
        """Read bounded line window with Hashline (`line:hash|`) anchors."""
        ws_root = Path(session.workspace_root).resolve()
        raw_path = str(tc.arguments.get("path", "")).strip()
        if not raw_path:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error="Missing required `path` argument.",
            )

        abs_path = self._resolve_path(raw_path, ws_root)
        perm = await self.permissions.authorize_read(session.id, ws_root, abs_path)
        if not perm.allowed:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=perm.reason,
            )

        rel_display = _display_path(abs_path, ws_root)
        if not abs_path.exists():
            suggestions = _suggest_similar_paths(ws_root, raw_path)
            hint = f" Closest matches: {', '.join(suggestions)}" if suggestions else ""
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"File not found: `{rel_display}`.{hint}",
            )
        if abs_path.is_dir():
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"`{abs_path}` is a directory; use `fs_search(mode='glob', path=...)`.",
            )
        size = abs_path.stat().st_size
        if size > _MAX_FILE_BYTES:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"File `{abs_path}` is {size:,} bytes (>5 MB cap).",
            )

        raw_bytes = abs_path.read_bytes()
        if _is_binary_bytes(raw_bytes):
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"`{abs_path}` appears to be a binary file.",
            )

        text, _ = decode_text(raw_bytes)
        lines = split_lines(text)
        total = len(lines)
        if total == 0:
            self._record_file_state(session.id, abs_path, text, set())
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=True,
                output=f"[File `{rel_display}` is empty (0 lines)]",
            )

        start = int(tc.arguments.get("start_line") or 1)
        start = max(1, min(start, total))
        req_end = tc.arguments.get("end_line")
        is_archive = _is_archive_path(abs_path)
        cap = (
            self.config.recall_line_cap
            if is_archive
            else self.config.fs_read_line_cap
        )
        if req_end is None:
            end = min(total, start + cap - 1)
        else:
            end = min(total, int(req_end), start + cap - 1)
        end = max(start, end)

        seen = set(range(start, end + 1))
        self._record_file_state(session.id, abs_path, text, seen)

        is_readonly_log = is_archive or _is_readonly_log_path(abs_path)
        formatted = [
            (
                f"{i}| {lines[i - 1].rstrip(chr(13) + chr(10))}"
                if is_readonly_log
                else format_hashline(i, lines[i - 1])
            )
            for i in range(start, end + 1)
        ]
        tag = f" [archive recall cap={cap}L]" if is_archive else ""
        header = f"# {rel_display} (lines {start}-{end} of {total}){tag}"
        footer = ""
        if end < total:
            footer = f"\n[Next: start_line={end + 1}]"
            if not is_archive:
                outline = _remainder_symbol_outline(abs_path, text, lines, after_line=end)
                if outline:
                    footer += f"\n[Remainder symbols: {outline}]"
        return ToolExecutionResult(
            tool_call_id=tc.id,
            tool_name=tc.name,
            ok=True,
            output=header + "\n" + "\n".join(formatted) + footer,
        )

    def _apply_single_edit(
        self,
        raw_lines: list[str],
        edit_spec: dict[str, Any],
        read_rec: ReadRecord,
        *,
        default_eol: str,
        may_quote: bool,
    ) -> tuple[list[str], str | None]:
        """Apply one Hashline or exact-match edit and return `(new_raw_lines, error)`.

        `raw_lines` keep their line endings, so lines the edit does not touch are written
        back byte for byte. `may_quote` is False when the user has not approved reading
        this file; errors then leave its content out.
        """
        lines = [ln.rstrip("\r\n") for ln in raw_lines]

        # 1. Hashline anchor edit (`start_anchor`/`end_anchor` or `anchor`)
        start_anc = edit_spec.get("start_anchor") or edit_spec.get("anchor")
        if start_anc is not None:
            end_anc = edit_spec.get("end_anchor") or start_anc
            try:
                s_ln, s_hash = parse_anchor(str(start_anc))
                e_ln, e_hash = parse_anchor(str(end_anc))
            except ValueError as exc:
                return raw_lines, str(exc)

            if s_ln < 1 or e_ln > len(lines) or s_ln > e_ln:
                return raw_lines, (
                    f"Anchor range {s_ln}..{e_ln} out of bounds (file has {len(lines)} lines)."
                )
            if s_ln not in read_rec.read_lines or e_ln not in read_rec.read_lines:
                advice = (
                    f"Fresh lines:\n{self._hashline_window(lines, s_ln)}"
                    if may_quote
                    else "Read them with `fs_read` first."
                )
                return raw_lines, f"Lines {s_ln}..{e_ln} were not read yet. {advice}"

            actual_s = line_hash(lines[s_ln - 1])
            actual_e = line_hash(lines[e_ln - 1])
            if actual_s != s_hash or actual_e != e_hash:
                advice = (
                    f"Re-read anchors:\n{self._hashline_window(lines, s_ln)}"
                    if may_quote
                    else "Call `fs_read` again for fresh anchors."
                )
                return raw_lines, (
                    f"Stale Hashline anchor mismatch (expected {s_ln}:{s_hash}..{e_ln}:{e_hash}, "
                    f"got {s_ln}:{actual_s}..{e_ln}:{actual_e}). {advice}"
                )

            replaced = raw_lines[s_ln - 1 : e_ln]
            new_lines = split_lines(str(edit_spec.get("new", "")))
            return [
                *raw_lines[: s_ln - 1],
                *_with_line_endings(new_lines, replaced, default_eol),
                *raw_lines[e_ln:],
            ], None

        # 2. Exact `target` -> `replacement` fallback
        target = edit_spec.get("target")
        if target is not None:
            replacement = str(edit_spec.get("replacement", "")).replace("\r\n", "\n")
            joined = "\n".join(lines)
            t_str = str(target).replace("\r\n", "\n")
            count = joined.count(t_str)
            if count > 1:
                return raw_lines, (
                    f"Ambiguous `target` matched {count} times; include more context or use Hashline anchors."
                )
            if count == 1:
                pos = joined.index(t_str)
                first = joined.count("\n", 0, pos)
                last = first + t_str.count("\n")
                before = "\n".join(lines[:first] + [""])
                old_block = "\n".join(lines[first : last + 1])
                at = pos - len(before)
                new_block = old_block[:at] + replacement + old_block[at + len(t_str) :]
                new_lines = new_block.split("\n")
                if last == len(lines) - 1 and new_lines[-1] == "":
                    new_lines.pop()  # the text removed was the end of the file
                return [
                    *raw_lines[:first],
                    *_with_line_endings(new_lines, raw_lines[first : last + 1], default_eol),
                    *raw_lines[last + 1 :],
                ], None
            # Whitespace-trimmed line fallback
            t_lines = [ln.rstrip() for ln in t_str.splitlines()]
            if t_lines:
                size = len(t_lines)
                matches = [
                    idx
                    for idx in range(0, len(lines) - size + 1)
                    if [ln.rstrip() for ln in lines[idx : idx + size]] == t_lines
                ]
                if len(matches) == 1:
                    pos = matches[0]
                    return [
                        *raw_lines[:pos],
                        *_with_line_endings(
                            split_lines(replacement), raw_lines[pos : pos + size], default_eol
                        ),
                        *raw_lines[pos + size :],
                    ], None
            return raw_lines, "Target block not found in file; re-read target lines via `fs_read`."

        return raw_lines, "Each edit item requires `start_anchor` (Hashline) or `target`/`replacement`."

    async def fs_edit(
        self, session: SessionInfo, tc: ToolCall, step_id: int | None = None
    ) -> ToolExecutionResult:
        """Apply Hashline or exact-match edits, run AST pre-check, approve diff, and snapshot."""
        ws_root = Path(session.workspace_root).resolve()
        raw_path = str(tc.arguments.get("path", "")).strip()
        if not raw_path:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error="Missing required `path` argument.",
                is_mutating=True,
            )

        abs_path = self._resolve_path(raw_path, ws_root)
        edits = tc.arguments.get("edits")
        full_content = tc.arguments.get("content")
        exists = abs_path.exists()
        encoding = "utf-8"

        # Case A: Brand-new file creation via `content` (no prior fs_read needed)
        if not exists:
            if full_content is None:
                return ToolExecutionResult(
                    tool_call_id=tc.id,
                    tool_name=tc.name,
                    ok=False,
                    output="",
                    error=f"File `{abs_path}` does not exist; pass `content` to create it.",
                    is_mutating=True,
                )
            old_text = ""
            new_text = str(full_content)
        else:
            # Case B: Modifying existing file requires fresh Read-Before-Edit state
            raw_bytes = abs_path.read_bytes()
            if _is_binary_bytes(raw_bytes):
                return ToolExecutionResult(
                    tool_call_id=tc.id,
                    tool_name=tc.name,
                    ok=False,
                    output="",
                    error=f"Refusing to edit binary file `{abs_path}`.",
                    is_mutating=True,
                )
            old_text, encoding = decode_text(raw_bytes)
            default_eol = _dominant_line_ending(old_text)
            disk_sha = hashlib.sha256(old_text.encode("utf-8")).hexdigest()
            read_rec = self._read_state.get(session.id, {}).get(abs_path)
            # The errors below quote the file, which must not get around fs_read's approval
            may_quote = await self.permissions.can_read_without_prompt(
                session.id, ws_root, abs_path
            )

            if read_rec is None or read_rec.file_sha256 != disk_sha:
                if may_quote:
                    preview = self._hashline_window(split_lines(old_text), 1, radius=15)
                    advice = f"Fresh Hashlines:\n{preview}"
                else:
                    advice = "It is protected: call `fs_read` first so the user can approve it."
                why = (
                    "File changed on disk since last read"
                    if read_rec is not None
                    else "File has not been read yet"
                )
                return ToolExecutionResult(
                    tool_call_id=tc.id,
                    tool_name=tc.name,
                    ok=False,
                    output="",
                    error=f"{why} (`{abs_path}`). {advice}",
                    is_mutating=True,
                )

            if full_content is not None and not edits:
                new_text = str(full_content)
                if default_eol == "\r\n" and "\r" not in new_text:
                    new_text = new_text.replace("\n", "\r\n")
            elif isinstance(edits, list) and edits:
                raw_lines = split_lines(old_text, keepends=True)
                # Sort Hashline edits descending by start line so earlier line edits don't shift later ones
                def _sort_key(item: dict[str, Any]) -> int:
                    anc = item.get("start_anchor") or item.get("anchor")
                    if anc is None:
                        return 0
                    try:
                        return parse_anchor(str(anc))[0]
                    except ValueError:
                        return 0

                ordered_edits = sorted(
                    [e for e in edits if isinstance(e, dict)],
                    key=_sort_key,
                    reverse=True,
                )
                if not ordered_edits:
                    return ToolExecutionResult(
                        tool_call_id=tc.id,
                        tool_name=tc.name,
                        ok=False,
                        output="",
                        error="`edits` must be a non-empty list of edit objects.",
                        is_mutating=True,
                    )
                for ed in ordered_edits:
                    raw_lines, err = self._apply_single_edit(
                        raw_lines, ed, read_rec, default_eol=default_eol, may_quote=may_quote
                    )
                    if err is not None:
                        return ToolExecutionResult(
                            tool_call_id=tc.id,
                            tool_name=tc.name,
                            ok=False,
                            output="",
                            error=err,
                            is_mutating=True,
                        )
                new_text = "".join(raw_lines)
            else:
                return ToolExecutionResult(
                    tool_call_id=tc.id,
                    tool_name=tc.name,
                    ok=False,
                    output="",
                    error="Provide `edits` list or `content` string.",
                    is_mutating=True,
                )

        if exists and _writes_redaction_marker(old_text, new_text):
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=(
                    "`[REDACTED]` hides a real value in this file, and this edit would replace "
                    "that value with the marker. Leave those lines out of the edit."
                ),
                is_mutating=True,
            )

        try:
            new_bytes = new_text.encode(encoding)
        except UnicodeEncodeError as exc:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=(
                    f"`{abs_path}` is saved as {encoding}, which cannot store "
                    f"{exc.object[exc.start]!r}. Use plain characters, or ask the user to "
                    "convert the file to UTF-8 first."
                ),
                is_mutating=True,
            )

        # Before asking for approval. In a thread, so that a slow check does not stop the whole app
        syntax_err = await asyncio.to_thread(_validate_syntax, abs_path, new_text)
        if syntax_err is not None:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"Pre-commit syntax check rejected edit: {syntax_err}",
                is_mutating=True,
            )

        diff_lines = _unified_diff(old_text, new_text, abs_path.name, is_new=not exists)
        diff_preview = "".join(diff_lines) or "(no content change)"

        perm = await self.permissions.authorize_edit(
            session.id, ws_root, abs_path, diff_preview
        )
        if not perm.allowed:
            note = f" (User note: {perm.user_note})" if perm.user_note else ""
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"{perm.reason}{note}",
                is_mutating=True,
            )

        snap_step = step_id
        if snap_step is None:
            snap_step = self._local_edit_seq.get(session.id, 0) + 1
            self._local_edit_seq[session.id] = snap_step

        snap = self.snapshots.save_before_write(session.id, snap_step, abs_path)
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_bytes(new_bytes)

        new_lines = split_lines(new_text)
        new_line_count = len(new_lines)
        self._record_file_state(
            session.id,
            abs_path,
            new_text,
            set(range(1, new_line_count + 1)),
        )

        added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
        removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
        action_word = "Created" if snap.created_new else "Edited"
        compact_diff = diff_preview[:280]
        if len(diff_preview) > 280:
            compact_diff = compact_diff.rsplit("\n", 1)[0] + "\n... (diff clipped)"
        fresh_anchors = self._post_edit_anchors(split_lines(old_text), new_lines)
        out_parts = [
            f"{action_word} `{_display_path(abs_path, ws_root)}` (+{added} -{removed}, snapshot=step_{snap.step_id}).",
            compact_diff,
        ]
        if fresh_anchors:
            out_parts.append(f"Fresh anchors:\n{fresh_anchors}")
        return ToolExecutionResult(
            tool_call_id=tc.id,
            tool_name=tc.name,
            ok=True,
            output="\n".join(out_parts),
            is_mutating=True,
        )

    async def fs_search(
        self, session: SessionInfo, tc: ToolCall
    ) -> ToolExecutionResult:
        """Glob filename search, workspace grep, or archive search."""
        ws_root = Path(session.workspace_root).resolve()
        mode = str(tc.arguments.get("mode", "grep")).strip().lower()
        pattern = str(tc.arguments.get("pattern", "")).strip()
        raw_path = str(tc.arguments.get("path") or ws_root).strip()
        if not pattern:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error="Missing required `pattern` argument.",
            )

        search_root = self._resolve_path(raw_path, ws_root)
        perm = await self.permissions.authorize_read(session.id, ws_root, search_root)
        if not perm.allowed:
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=perm.reason,
            )

        if not search_root.exists():
            return ToolExecutionResult(
                tool_call_id=tc.id,
                tool_name=tc.name,
                ok=False,
                output="",
                error=f"Search path not found: `{search_root}`.",
            )

        # Archive path detection (routes grep queries cleanly to SQLite FTS5)
        is_archive_search = _is_archive_path(search_root)

        if is_archive_search and mode == "grep" and self.store is not None:
            try:
                arch_regex = re.compile(pattern)
            except re.error:
                arch_regex = re.compile(re.escape(pattern))
            is_regex_syntax = bool(re.search(r"[\\^$.*+?()[\]{}|]", pattern))
            plain_terms = [t.lower() for t in re.findall(r"[A-Za-z0-9_]+", pattern)]

            fts_hits = await self.store.search_archive_fts(
                None,
                pattern,
                limit=50,
                path_prefix=str(search_root),
            )
            verified_hits = []
            for hit in fts_hits:
                haystack = hit.snippet
                if is_regex_syntax:
                    matched = bool(arch_regex.search(haystack))
                else:
                    matched = bool(arch_regex.search(haystack)) or (
                        bool(plain_terms)
                        and all(term in haystack.lower() for term in plain_terms)
                    )
                if matched:
                    verified_hits.append(hit)

            if verified_hits:
                lines_out: list[str] = []
                for hit in verified_hits[:30]:
                    hp = Path(hit.file_path)
                    try:
                        rel_hit = (
                            str(hp.relative_to(search_root))
                            if search_root.is_dir()
                            else hp.name
                        )
                    except ValueError:
                        rel_hit = hit.chunk_name
                    lines_out.append(f"{rel_hit}:{hit.line_no}: {hit.snippet}")
                lines_out.append(
                    "[FTS5 archive hits — call fs_read on 40-80 line slices via start_line/end_line]"
                )
                return ToolExecutionResult(
                    tool_call_id=tc.id,
                    tool_name=tc.name,
                    ok=True,
                    output="\n".join(lines_out),
                )

        max_hits = 60
        hits: list[str] = []

        if mode == "glob":
            for root, dirs, files in os.walk(search_root):
                dirs[:] = sorted(d for d in dirs if d not in _IGNORED_DIRS)
                for fname in sorted(files):
                    fpath = Path(root) / fname
                    rel = str(fpath.relative_to(search_root)) if search_root.is_dir() else fname
                    if fnmatch.fnmatch(fname, pattern) or fnmatch.fnmatch(rel, pattern):
                        hits.append(rel)
                        if len(hits) >= max_hits:
                            break
                if len(hits) >= max_hits:
                    break
            body = "\n".join(hits) if hits else "(no matching files)"
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name=tc.name, ok=True, output=body
            )

        # Grep mode: use rg if available outside archive, else fast Python scanner
        in_harness_dir = ".harness" in search_root.parts
        if not is_archive_search and shutil.which("rg"):
            rg_args = [
                "rg",
                "--line-number",
                "--no-heading",
                "--color",
                "never",
                "--max-count",
                "20",
                "--glob",
                "!.env",
                "--glob",
                "!.env.*",
                "--glob",
                "!*.pem",
                "--glob",
                "!*.key",
                "--glob",
                "!*.p12",
                "--glob",
                "!*.pfx",
                "--glob",
                "!**/.ssh/**",
                "--glob",
                "!**/.gnupg/**",
                "--glob",
                "!**/.aws/**",
                "--glob",
                "!**/.kube/**",
                "--glob",
                "!**/graphify-out/**",
            ]
            if not in_harness_dir:
                rg_args.extend(["--glob", "!**/.harness/**"])
            rg_target = "." if search_root.is_dir() else search_root.name
            rg_cwd = str(search_root if search_root.is_dir() else search_root.parent)

            async def _ripgrep(*extra: str) -> tuple[int, str, str]:
                # `-e` and `--` keep a pattern such as "-> None" or "--pre=x" from being an option
                proc = await asyncio.create_subprocess_exec(
                    *rg_args,
                    *extra,
                    "-e",
                    pattern,
                    "--",
                    rg_target,
                    cwd=rg_cwd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                out, err = await proc.communicate()
                return (
                    proc.returncode or 0,
                    out.decode("utf-8", errors="replace"),
                    err.decode("utf-8", errors="replace").strip(),
                )

            code, stdout, stderr = await _ripgrep()
            if code == 2 and not stdout:
                # Not a valid pattern, such as "def foo(": look for that exact text instead
                code, stdout, stderr = await _ripgrep("--fixed-strings")
            if code == 2 and not stdout:
                return ToolExecutionResult(
                    tool_call_id=tc.id,
                    tool_name=tc.name,
                    ok=False,
                    output="",
                    error=f"Search failed: {stderr[:200] or 'ripgrep reported an error'}",
                )
            raw_lines = stdout.splitlines()
            out_lines: list[str] = []
            for ln in raw_lines:
                clean_ln = ln[2:] if ln.startswith("./") else ln
                if search_root.is_dir():
                    fpath_str = clean_ln.split(":", 1)[0]
                    candidate = search_root / fpath_str
                    if is_sensitive_path(candidate) or (
                        not in_harness_dir and ".harness" in candidate.parts
                    ):
                        continue
                # Bound single minified/long lines just like the Python fallback
                out_lines.append(clean_ln[:220])
            truncated = len(out_lines) > max_hits
            body = "\n".join(out_lines[:max_hits]) if out_lines else "(no matches)"
            if truncated:
                body += f"\n[Showing first {max_hits} of {len(out_lines)} matches]"
            return ToolExecutionResult(
                tool_call_id=tc.id, tool_name=tc.name, ok=True, output=body
            )

        try:
            regex = re.compile(pattern)
        except re.error:
            regex = re.compile(re.escape(pattern))

        targets: list[Path] = []
        if search_root.is_file():
            targets = [search_root]
        else:
            for root, dirs, files in os.walk(search_root):
                if not is_archive_search:
                    dirs[:] = sorted(
                        d
                        for d in dirs
                        if d not in _IGNORED_DIRS and (in_harness_dir or d != ".harness")
                    )
                else:
                    dirs.sort()
                for fname in sorted(files):
                    fpath = Path(root) / fname
                    if not is_archive_search and is_sensitive_path(fpath):
                        continue
                    targets.append(fpath)

        for fpath in targets:
            try:
                if fpath.stat().st_size > 1_000_000:
                    continue
                raw = fpath.read_bytes()
                if _is_binary_bytes(raw):
                    continue
                for idx, line in enumerate(split_lines(decode_text(raw)[0]), start=1):
                    if regex.search(line):
                        rel = (
                            str(fpath.relative_to(search_root))
                            if search_root.is_dir()
                            else fpath.name
                        )
                        hits.append(f"{rel}:{idx}: {line.strip()[:160]}")
                        if len(hits) >= max_hits:
                            break
            except OSError:
                continue
            if len(hits) >= max_hits:
                break

        body = "\n".join(hits) if hits else "(no matches)"
        if len(hits) >= max_hits:
            body += f"\n[Truncated at {max_hits} matches; narrow pattern or path]"
        return ToolExecutionResult(
            tool_call_id=tc.id, tool_name=tc.name, ok=True, output=body
        )
