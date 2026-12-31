"""The tools for files: read, edit and search.

Models that still use the earlier names `fs_read`, `fs_edit` and `fs_search` get the earlier
format, where a `line:hash|` anchor stands before every line. It costs about 8 tokens a line.
"""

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
import sys
import tempfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from harnass.config import HarnessConfig
from harnass.engine import code_craft, syntax_check
from harnass.in_place import write_whole
from harnass.letters import whole
from harnass.models import SessionInfo, ToolCall, ToolExecutionResult
from harnass.permissions.broker import PermissionManager
from harnass.permissions.protected import is_sensitive_path, is_within_workspace
from harnass.scrubber import REDACTION_MARKER_RE, SecretScrubber
from harnass.storage.db import SessionStore
from harnass.tools.outline import landmarks, outline
from harnass.tools.snapshots import SnapshotEntry, SnapshotManager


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
# Text copied from a listing with line numbers, such as `42:a3| code` or `42: code`
_NUMBERED_RE = re.compile(r"^\s*\d+(?:(?::[0-9a-f]{2})?\| ?|: )")
# A few very long lines must not fill the whole context
_MAX_READ_CHARS = 14_000
_MAX_KEPT_DIFF_CHARS = 20_000
_MAX_HITS = 60
_MAX_HITS_PER_FILE = 20
# In these, a part that is missing in a new version was hardly forgotten
_PROSE = (".md", ".markdown", ".rst", ".txt", "")
_IMPORT_RE = re.compile(
    r"^[ \t]*(?:from\s+\S+\s+)?import\b(?:[^\n({]*[({][^)}]*[)}]|[^\n]*)", re.MULTILINE
)


def _failure(tc: ToolCall, error: str, *, is_mutating: bool = False) -> ToolExecutionResult:
    return ToolExecutionResult(
        tool_call_id=tc.id, tool_name=tc.name, ok=False, output="", error=error, is_mutating=is_mutating
    )


def _success(tc: ToolCall, output: str) -> ToolExecutionResult:
    return ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=True, output=output)


def _as_text(value: Any) -> str:
    """Return an argument as text. Models sometimes send a JSON file as an object."""
    if isinstance(value, str):
        return value
    return "" if value is None else json.dumps(value, indent=2, ensure_ascii=False)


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


def _find_ignoring_spaces(lines: list[str], wanted: list[str]) -> list[int]:
    """Return where `wanted` starts when spaces at both ends of each line do not matter."""
    have, want = [ln.strip() for ln in lines], [ln.strip() for ln in wanted]
    if not any(want):
        return []
    return [at for at in range(len(have) - len(want) + 1) if have[at : at + len(want)] == want]


def _find_ignoring_empty_lines(lines: list[str], wanted: list[str]) -> list[tuple[int, int]]:
    """Return where `wanted` begins and ends when it also does not matter which empty lines it has."""
    have = [(at, ln.strip()) for at, ln in enumerate(lines) if ln.strip()]
    want = [ln.strip() for ln in wanted if ln.strip()]
    if len(want) < 2:
        return []
    texts, size = [text for _, text in have], len(want)
    return [(have[at][0], have[at + size - 1][0] + 1) for at in range(len(have) - size + 1) if texts[at : at + size] == want]


def _keep_empty_lines(replaced: list[str], new: list[str]) -> list[str]:
    """Put back the empty lines that the model left out, as far as it is clear where they belong."""
    solid = [ln.strip() for ln in replaced if ln.strip()]
    gaps: dict[int, list[str]] = {}  # after how many lines with text
    count = 0
    for line in replaced:
        if line.strip():
            count += 1
        else:
            gaps.setdefault(count, []).append(line)
    line_by_line = len(solid) == sum(bool(ln.strip()) for ln in new)
    between = {(solid[at - 1], solid[at]): gap for at, gap in gaps.items() if 0 < at < len(solid)}
    kept: list[str] = []
    count = 0
    for line, following in zip(new, [*new[1:], ""], strict=False):
        kept.append(line)
        count += bool(line.strip())
        if line.strip() and following.strip():
            gap = gaps.get(count) if line_by_line else between.get((line.strip(), following.strip()))
            kept += gap or []
    return kept


def _indent(lines: list[str]) -> str:
    first = next((ln for ln in lines if ln.strip()), "")
    return first[: len(first) - len(first.lstrip())]


def _with_indent_of(replaced: list[str], old: list[str], new: list[str]) -> list[str]:
    """Move new lines sideways by as much as the model was off when it copied the old ones."""
    wrong, right = _indent(old), _indent(replaced)
    return [right + ln[len(wrong) :] if ln.strip() and ln.startswith(wrong) else ln for ln in new]


def _closest_part(lines: list[str], wanted: list[str]) -> str:
    """Return the lines that look most like the ones a model was looking for."""
    at, key = max(enumerate(wanted), key=lambda item: len(item[1].strip()))
    match = difflib.get_close_matches(key.strip(), [ln.strip() for ln in lines], n=1, cutoff=0.6)
    if not match:
        return ""
    row = next(i for i, ln in enumerate(lines) if ln.strip() == match[0])
    first = max(0, row - at - 1)
    return "\n".join(ln[:300] for ln in lines[first : first + min(len(wanted), 20) + 2])


def _first_difference(near: str, wanted: list[str]) -> str:
    """Name the line that was copied wrongly. A small model does not see it in twenty lines that look alike."""
    have, want = ([ln.strip() for ln in part if ln.strip()] for part in (near.split("\n"), wanted))
    for kind, a, b, c, _ in difflib.SequenceMatcher(None, have, want, autojunk=False).get_opcodes():
        if kind == "replace" and c < len(want):
            sent = want[c]
            close = max(have[a:b], key=lambda ln: difflib.SequenceMatcher(None, ln, sent).ratio())
            if difflib.SequenceMatcher(None, close, sent).ratio() >= 0.6:
                return f" You sent the line `{sent[:200]}`, but the file has `{close[:200]}`."
    return ""


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), text)


def _is_one_long_line(path: Path, old: str, new: str) -> bool:
    """Return whether several lines would become a single one, in a file where nobody writes a line break as \\n."""
    suffix = path.suffix.lower()
    if old.count("\n") < 2 or new.count("\\n") < 2:
        return False
    if suffix in (".html", ".htm", ".svg", ".xml"):
        return bool(re.search(r"\\n\s*<", new))
    return suffix in (".css", ".scss", ".less", ".md", ".txt")


def _with_real_lines(path: Path, text: str, old: str, new: str) -> tuple[str, str]:
    """Repair an edit whose line breaks arrive as a backslash and an n.

    Some models escape them twice. That is only certain if the edit does not work as it was sent.
    """
    if "\n" in new or "\\n" not in old + new:
        return old, new
    if old and old not in text:
        return (old, new) if "\n" in old else (_unescape(old), _unescape(new))
    as_sent, repaired = ((text.replace(old, part, 1) if old else part) for part in (new, _unescape(new)))
    if check_syntax(path, as_sent) and not check_syntax(path, repaired):
        return old, _unescape(new)
    return old, _unescape(new) if _is_one_long_line(path, old, new) else new


def _large_overwrite_ratio(old_text: str, new_text: str) -> float:
    """Estimate fraction of existing lines replaced or removed in a whole-file rewrite."""
    before, after = split_lines(old_text), split_lines(new_text)
    if not before:
        return 0.0
    if not after:
        return 1.0
    similarity = difflib.SequenceMatcher(None, before, after).ratio()
    return max(0.0, 1.0 - similarity)


def _would_be_lost(path: Path, old_text: str, new_text: str) -> str:
    """Say what a new text for a whole file leaves out, or nothing if it looks complete.

    Small models often send only the part that changes and forget to say what it replaces.
    """
    before, after = split_lines(old_text), split_lines(new_text)
    had, left = (sum(bool(ln.strip()) for ln in lines) for lines in (before, after))
    if had and not left:
        return "everything in it"
    if left * 2 < had and had - left > 2:
        return f"{had - left} of its {had} lines"
    if path.suffix.lower() in _PROSE:
        return ""
    names, new_names = (
        list(dict.fromkeys(p.name for p in landmarks(path, text, lines) if p.depth == 0))
        for text, lines in ((old_text, before), (new_text, after))
    )
    moved = set(re.findall(r"\w+", " ".join(_IMPORT_RE.findall(new_text))))  # to another file
    gone = [n for n in names if n not in new_names and n not in moved]
    if len(gone) <= sum(n not in names for n in new_names):  # they may only have a new name
        return ""
    return ", ".join(f"`{n}`" for n in gone[:4]) + (f" and {len(gone) - 4} more" if len(gone) > 4 else "")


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


def _nothing_changed(tc: ToolCall, text: str) -> str:
    """Say why an edit leaves the file as it is, and how it works. "Edited" would let a model send it for ever."""
    old, new = (str(tc.arguments.get(key) or "") for key in ("old", "new"))
    if not old or old != new:
        return "Nothing changed: the file has exactly this text already."
    said = "Nothing changed, because old and new are the same text."
    at = text.find(old)
    if at >= 0 and text[at + len(old) :].startswith('"'):
        # Small models forget to escape a quote, and then their text ends there
        said += " Both end before the first \". Inside of old and new, write each \" as \\\", or use ' in your new lines."
        lines = text[:at].split("\n")[:-1]
        if line := next((ln for ln in reversed(lines) if ln.strip() and '"' not in ln and text.count(ln) == 1), ""):
            said += f" To add something, take a line without quotes as old, such as `{line.strip()}`."
    return said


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


def _windows_path(text: str) -> str:
    """Models write /c/Users/me/app.py on Windows too, because Git Bash shows paths like that."""
    return re.sub(r"^/(?:mnt/)?([A-Za-z])(?=/|$)", lambda m: f"{m[1].upper()}:", text) if text.startswith("/") else text


def _meant_in_project(path: Path, root: Path) -> Path | None:
    """Find what a made-up path means, such as `/workspace/src/app.py` for `src/app.py`."""
    parts = path.parts[1:]
    for skipped in range(1, len(parts)):
        if (found := root.joinpath(*parts[skipped:])).exists():
            return found
    if Path(path.anchor, parts[0]).exists():
        return None
    if parts[0] in (root.name, "workspace", "app", "project", "repo"):
        return root.joinpath(*parts[1:])
    if root.name in parts[:-1]:  # a slip in the long way to the project, such as /home.me/work/project/app.py
        return root.joinpath(*parts[parts.index(root.name) + 1 :])
    return None


def _list_folder(folder: Path, shown_as: str) -> str:
    """List what is in a folder, folders first."""
    entries = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    rows = [f"{p.name}/" if p.is_dir() else p.name for p in entries]
    more = [f"[and {len(rows) - _MAX_HITS} more]"] if len(rows) > _MAX_HITS else []
    return "\n".join([f"[{shown_as} is a folder with {len(rows)} entries]", *rows[:_MAX_HITS], *more])


# Usually it takes 50 ms, but the first start of node on a busy computer can take several seconds
_NODE_CHECK_SECONDS = 15
_MODULE_RE = re.compile(r"^\s*(?:import\b\s*[\w{*\"']|export\b\s*[\w{*])", re.MULTILINE)


def check_syntax(abs_path: Path, new_text: str) -> str | None:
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
        # An older Node takes `import` in a .js file outside of its project for a mistake
        kind = ".mjs" if suffix == ".js" and _MODULE_RE.search(new_text) else suffix
        with tempfile.NamedTemporaryFile(mode="w", suffix=kind, encoding="utf-8", delete_on_close=False) as tf:
            tf.write(new_text)
            tf.close()  # on Windows no other program can read a file that is still open here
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
                return _js_mistake((proc.stderr or proc.stdout).strip().splitlines())
    return None


def _js_mistake(said: list[str]) -> str:
    """Say in one line what Node found: which line, what is wrong, and the line itself."""
    reason = next((line.split(": ", 1)[1] for line in said if re.match(r"\w*Error: ", line)), "")
    at = re.search(r":(\d+)$", said[0]) if said else None
    if not reason or not at:
        return f"JS syntax error: {' '.join(said[:3])}"
    return f"JS syntax error at line {at[1]}: {reason} ({said[1].strip()[:160]})"


def _remaining_symbols(abs_path: Path, text: str, lines: list[str], *, after_line: int) -> str:
    """Name what comes after `after_line`, for the earlier format of `fs_read`."""
    code = abs_path.suffix.lower() in (".py", ".pyi")
    rest = [p for p in landmarks(abs_path, text, lines) if p.start > after_line][:15]
    return ", ".join(
        f"{p.label if code and p.depth == 0 else p.name}:L{p.start}" for p in rest
    )


_MOST_FILES_LOOKED_AT = 3000


def _similar_paths(ws_root: Path, raw_path: str, limit: int = 3) -> tuple[list[str], str | None]:
    """Return the closest paths for a file that does not exist, and the only one with this name if there is just one.

    Files that may hold secrets are not among them.
    """
    if not ws_root.exists() or not ws_root.is_dir():
        return [], None
    q_clean = raw_path.strip().strip("./").lower()
    q_name = Path(raw_path).name.lower()
    if not q_name:
        return [], None

    scored: list[tuple[float, str]] = []
    same_name: list[str] = []
    scanned = 0
    for root, dirs, files in os.walk(ws_root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in _IGNORED_DIRS and d != ".harness")
        for fname in sorted(files):
            fpath = Path(root) / fname
            if is_sensitive_path(fpath):
                continue
            scanned += 1
            if scanned > _MOST_FILES_LOOKED_AT:
                break
            rel = fpath.relative_to(ws_root).as_posix()
            f_low = whole(fname).lower()
            r_low = whole(rel).lower()
            if f_low == q_name:
                score = 2.0
                same_name.append(rel)
            else:
                name_ratio = difflib.SequenceMatcher(None, q_name, f_low).ratio()
                rel_ratio = difflib.SequenceMatcher(None, q_clean, r_low).ratio()
                bonus = 0.25 if (q_name in f_low or q_clean in r_low) else 0.0
                score = max(name_ratio, rel_ratio) + bonus
            if score >= 0.48:
                scored.append((score, rel))
        if scanned > _MOST_FILES_LOOKED_AT:
            break

    scored.sort(key=lambda item: (-item[0], item[1]))
    the_only_one = same_name[0] if len(same_name) == 1 and scanned <= _MOST_FILES_LOOKED_AT else None
    return [rel for _, rel in scored[:limit]], the_only_one


def _nothing_to_change(ws_root: Path, raw_path: str, shown_path: str) -> str:
    """What a model is told that wants to change a part of a file which does not exist."""
    meant = _similar_paths(ws_root, raw_path)[1]
    return f"File `{shown_path}` does not exist.{f' Do you mean `{meant}`?' if meant else ''} To create it, leave old empty."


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
        # session_id -> files warned once about a large overwrite in benchmark mode
        self._confirmed_overwrites: dict[str, set[Path]] = {}

    @staticmethod
    def _resolve_path(raw_path: str, workspace_root: Path) -> Path:
        path = Path(_windows_path(raw_path) if sys.platform == "win32" else raw_path).expanduser()
        rooted = path.is_absolute() or raw_path.startswith("/")  # on Windows, only a drive makes a path absolute
        if rooted and not path.exists() and not is_within_workspace(path, workspace_root):
            path = _meant_in_project(path, workspace_root) or path
        return (workspace_root / path).resolve()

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
        self, session: SessionInfo, tc: ToolCall, *, record_state: bool = True
    ) -> ToolExecutionResult:
        """Read a file or a part of it. A long file comes as an outline first."""
        ws_root = Path(session.workspace_root).resolve()
        raw_path = str(tc.argument("path", "file_path") or "").strip()
        if not raw_path:
            return _failure(tc, "Missing required `path` argument.")

        abs_path = self._resolve_path(raw_path, ws_root)
        perm = await self.permissions.authorize_read(session.id, ws_root, abs_path)
        if not perm.allowed:
            return _failure(tc, perm.reason)

        rel_display = _display_path(abs_path, ws_root)
        if not abs_path.exists():
            suggestions, meant = _similar_paths(ws_root, raw_path)
            if meant and is_within_workspace(abs_path, ws_root):
                # A model asked three times for `report.py` instead of `shop/report.py`, and that was the end of its work
                there = tc.model_copy(update={"arguments": {**tc.arguments, "path": meant}})
                found = await self.fs_read(session, there, record_state=record_state)
                if found.ok:
                    return found.model_copy(update={"output": f"[There is no `{rel_display}`. This is `{meant}`.]\n{found.output}"})
            hint = f" Closest matches: {', '.join(suggestions)}" if suggestions else ""
            return _failure(tc, f"File not found: `{rel_display}`.{hint}")
        if abs_path.is_dir():
            return _success(tc, _list_folder(abs_path, rel_display))
        if not abs_path.is_file():  # reading a pipe waits until somebody writes into it
            return _failure(tc, f"`{rel_display}` is no ordinary file, so it cannot be read.")
        size = abs_path.stat().st_size
        if size > _MAX_FILE_BYTES:
            return _failure(tc, f"File `{rel_display}` is {size:,} bytes (>5 MB cap).")
        raw_bytes = abs_path.read_bytes()
        if _is_binary_bytes(raw_bytes):
            return _failure(tc, f"`{rel_display}` appears to be a binary file.")

        first, last = tc.argument("start", "start_line", "offset"), tc.argument("end", "end_line")
        count = tc.argument("limit", "line_count")
        try:
            first = None if first is None else int(first)
            last = None if last is None else int(last)
            if last is None and count is not None and int(count) > 0:
                last = max(first or 1, 1) + int(count) - 1
        except (TypeError, ValueError):
            return _failure(tc, "start and end must be line numbers.")

        text, _ = decode_text(raw_bytes)
        lines = split_lines(text)
        total = len(lines)
        if total == 0:
            if record_state:
                self._record_file_state(session.id, abs_path, text, set())
            return _success(tc, f"[File `{rel_display}` is empty (0 lines)]")

        is_archive = _is_archive_path(abs_path)
        cap = self.config.recall_line_cap if is_archive else self.config.fs_read_line_cap
        start = max(1, min(first or 1, total))
        end = total if last is None else max(start, min(last, total))
        if tc.name == "fs_read":
            end = min(end, start + cap - 1)
            if record_state:
                self._record_file_state(session.id, abs_path, text, set(range(start, end + 1)))
            return _success(tc, self._anchored_part(abs_path, rel_display, text, lines, start, end, cap))

        asked = end
        # A little more than the limit is shown at once, because asking again takes longer
        fits = end - start + 1 <= cap * 3 // 2
        if not fits and first is None and last is None and not is_archive:
            parts = landmarks(abs_path, text, lines)
            if len(parts) >= 3:
                head = f"[{rel_display} has {total} lines. Read the part you need with start and end:]"
                return _success(tc, f"{head}\n{outline(parts)}")
        if not fits:
            end = start + cap - 1
        body: list[str] = []
        room = _MAX_READ_CHARS
        for line in lines[start - 1 : end]:
            if body and len(line) > room:
                break
            body.append(line if len(line) <= room else f"{line[:room]} [line cut, it has {len(line):,} characters]")
            room -= len(line) + 1
        end = start + len(body) - 1
        seen = {n for n in range(start, end + 1) if len(lines[n - 1]) <= _MAX_READ_CHARS}
        if record_state:
            self._record_file_state(session.id, abs_path, text, seen)
        everything = f"{total} line{'s' if total > 1 else ''}"
        part = everything if end - start + 1 == total else f"lines {start}-{end} of {total}"
        footer = f"\n[More: start={end + 1}]" if end < asked else ""
        return _success(tc, "\n".join([f"[{rel_display}, {part}]", *body]) + footer)

    @staticmethod
    def _anchored_part(
        abs_path: Path, rel_display: str, text: str, lines: list[str], start: int, end: int, cap: int
    ) -> str:
        """Show lines in the earlier format, with an anchor before each one."""
        is_archive = _is_archive_path(abs_path)
        plain = is_archive or _is_readonly_log_path(abs_path)
        rows = [f"{i}| {lines[i - 1]}" if plain else format_hashline(i, lines[i - 1]) for i in range(start, end + 1)]
        tag = f" [archive recall cap={cap}L]" if is_archive else ""
        footer = ""
        if end < len(lines):
            footer = f"\n[Next: start_line={end + 1}]"
            if not is_archive and (rest := _remaining_symbols(abs_path, text, lines, after_line=end)):
                footer += f"\n[Remainder symbols: {rest}]"
        header = f"# {rel_display} (lines {start}-{end} of {len(lines)}){tag}"
        return header + "\n" + "\n".join(rows) + footer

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

        # 2. Replace one text with another
        found = edit_spec.get("target", edit_spec.get("old"))
        if found is None:
            return raw_lines, "Give old and new: the exact text to replace, and the text to put there."
        old = _as_text(found).replace("\r\n", "\n")
        new = _as_text(edit_spec.get("replacement", edit_spec.get("new"))).replace("\r\n", "\n")
        if not old and lines:
            return raw_lines, "old is empty. Give the exact text to replace."
        joined = "\n".join(lines)
        if old not in joined and all(_NUMBERED_RE.match(ln) for ln in old.splitlines()):
            old, new = (
                "\n".join(_NUMBERED_RE.sub("", ln) for ln in part.split("\n")) for part in (old, new)
            )
        places = [m.start() for m in re.finditer(re.escape(old), joined)]
        if len(places) > 1 and not edit_spec.get("all"):
            numbers = ", ".join(str(joined.count("\n", 0, at) + 1) for at in places[:8])
            return raw_lines, (
                f"old is in the file {len(places)} times (lines {numbers}). Add the line before or after it, "
                "or set all to true to change every one."
            )
        for at in reversed(places):
            first = joined.count("\n", 0, at)
            last = first + old.count("\n")
            column = at - (joined.rfind("\n", 0, at) + 1)
            block = "\n".join(lines[first : last + 1])
            new_lines = (block[:column] + new + block[column + len(old) :]).split("\n")
            if last == len(lines) - 1 and new_lines[-1] == "":
                new_lines.pop()  # the text removed was the end of the file
            raw_lines = [
                *raw_lines[:first],
                *_with_line_endings(new_lines, raw_lines[first : last + 1], default_eol),
                *raw_lines[last + 1 :],
            ]
            lines = [ln.rstrip("\r\n") for ln in raw_lines]
        if places:
            return raw_lines, None
        if len(new.strip()) > 11 and (done := joined.find(new.strip("\n"))) >= 0:
            # A small model forgets what it has done, and sends the same change again and again
            line = joined.count("\n", 0, done) + 1
            return raw_lines, f"This is done already: the file has the new text in line {line}. Do not send it again. Go on with what is still missing."

        old_lines = old.strip("\n").split("\n")
        rows = _find_ignoring_spaces(lines, old_lines)
        if len(rows) == 1:
            at, size = rows[0], len(old_lines)
            new_lines = _with_indent_of(lines[at : at + size], old_lines, new.strip("\n").split("\n") if new else [])
            return [
                *raw_lines[:at],
                *_with_line_endings(new_lines, raw_lines[at : at + size], default_eol),
                *raw_lines[at + size :],
            ], None
        if len(parts := _find_ignoring_empty_lines(lines, old_lines)) == 1:
            at, end = parts[0]
            new_lines = _with_indent_of(lines[at:end], old_lines, new.strip("\n").split("\n") if new else [])
            new_lines = _keep_empty_lines(lines[at:end], new_lines)
            return [
                *raw_lines[:at],
                *_with_line_endings(new_lines, raw_lines[at:end], default_eol),
                *raw_lines[end:],
            ], None
        advice = "Read the file again and copy the text exactly."
        if may_quote and (near := _closest_part(lines, old_lines)):
            advice = f"{_first_difference(near, old_lines)} The closest part is this. Copy from it exactly:\n{near}".strip()
        return raw_lines, f"old is not in the file. {advice}"

    def _save(self, session_id: str, step_id: int | None, path: Path, data: bytes) -> SnapshotEntry:
        """Write a changed file, with a copy for Undo before it. Raises OSError, and then the file is as it was."""
        if step_id is None:
            step_id = self._local_edit_seq[session_id] = self._local_edit_seq.get(session_id, 0) + 1
        snap = self.snapshots.save_before_write(session_id, step_id, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_whole(path, data)
        self.snapshots.note_after(snap, data)
        return snap

    async def fs_edit(
        self, session: SessionInfo, tc: ToolCall, step_id: int | None = None
    ) -> ToolExecutionResult:
        """Change a file, check that it still can be read as code, ask the user and save a copy."""
        ws_root = Path(session.workspace_root).resolve()
        raw_path = str(tc.argument("path", "file_path") or "").strip()
        if not raw_path:
            return _failure(tc, "Missing required `path` argument.", is_mutating=True)

        abs_path = self._resolve_path(raw_path, ws_root)
        shown_path = _display_path(abs_path, ws_root)
        edits = tc.argument("edits")
        if isinstance(edits, str):
            try:
                parsed_edits = json.loads(edits)
            except ValueError:
                return _failure(
                    tc,
                    "Invalid `edits` argument: expected an array of `{old, new}` objects.",
                    is_mutating=True,
                )
            if not isinstance(parsed_edits, list):
                return _failure(
                    tc,
                    "Invalid `edits` argument: expected an array of `{old, new}` objects.",
                    is_mutating=True,
                )
            edits = parsed_edits
        elif edits is not None and not isinstance(edits, list):
            return _failure(
                tc,
                "Invalid `edits` argument: expected an array of `{old, new}` objects.",
                is_mutating=True,
            )
        content = tc.argument("new", "content", "new_string", "new_str")
        old = tc.argument("old", "old_string", "old_str")
        exists = abs_path.exists()
        raw_bytes = b""
        old_text = ""
        encoding = "utf-8"
        edit_count = 0
        if edits and not old and content:
            return _failure(
                tc,
                "old is empty, so new would replace the whole file. Put the text to replace into old, "
                "or leave edits out.",
                is_mutating=True,
            )
        if old and content is None:
            return _failure(tc, "Give new, the text to put there. It may be empty.", is_mutating=True)
        if not edits and isinstance(content, str) and "\\n" in content and isinstance(old or "", str):
            now = decode_text(abs_path.read_bytes())[0] if abs_path.is_file() else ""
            old, content = await asyncio.to_thread(_with_real_lines, abs_path, now, old or "", content)
        if old:  # the first change, and `edits` holds the further ones
            edits = [{"old": old, "new": content, "all": tc.argument("all", "replace_all")}, *(edits or [])]

        if not exists:
            if content is None or old:
                return _failure(tc, _nothing_to_change(ws_root, raw_path, shown_path), is_mutating=True)
            new_text = _as_text(content)
        elif abs_path.is_dir():
            return _failure(tc, f"`{shown_path}` is a folder.", is_mutating=True)
        elif not abs_path.is_file():
            return _failure(tc, f"`{shown_path}` is no ordinary file, so it cannot be changed.", is_mutating=True)
        else:
            raw_bytes = abs_path.read_bytes()
            if _is_binary_bytes(raw_bytes):
                return _failure(tc, f"Refusing to edit binary file `{shown_path}`.", is_mutating=True)
            old_text, encoding = decode_text(raw_bytes)
            default_eol = _dominant_line_ending(old_text)
            read_rec = self._read_state.get(session.id, {}).get(abs_path)
            if read_rec is not None and read_rec.file_sha256 != hashlib.sha256(old_text.encode("utf-8")).hexdigest():
                read_rec = ReadRecord(file_sha256="")  # what the model saw is no longer there
            # Errors quote the file, which must not get around the question before reading it
            may_quote = await self.permissions.can_read_without_prompt(session.id, ws_root, abs_path)
            if isinstance(edits, list) and edits:
                for idx, entry in enumerate(edits, start=1):
                    if not isinstance(entry, dict):
                        return _failure(
                            tc,
                            f"Edit {idx}/{len(edits)} must be an object with `old` and `new`.",
                            is_mutating=True,
                        )
            specs = [e for e in edits if isinstance(e, dict)] if isinstance(edits, list) else []
            has_anchors = any(e.get("start_anchor") or e.get("anchor") for e in specs)
            by_text = bool(specs) and not has_anchors
            if problem := self._unread(tc, read_rec, old_text, shown_path, by_text=by_text, may_quote=may_quote):
                return _failure(tc, problem, is_mutating=True)

            if specs:
                raw_lines = split_lines(old_text, keepends=True)

                def _from_the_end(item: dict[str, Any]) -> int:  # so that line numbers stay right
                    try:
                        return -parse_anchor(str(item.get("start_anchor") or item.get("anchor")))[0]
                    except ValueError:
                        return 0

                ordered = sorted(specs, key=_from_the_end) if has_anchors else specs
                edit_count = len(ordered)
                for idx, spec in enumerate(ordered, start=1):
                    hunk = spec
                    if not has_anchors:
                        hunk_old = spec.get("target", spec.get("old"))
                        hunk_new = spec.get("replacement", spec.get("new"))
                        if isinstance(hunk_new, str) and "\\n" in hunk_new and isinstance(hunk_old, str):
                            cur_text = "".join(raw_lines)
                            fixed_old, fixed_new = await asyncio.to_thread(
                                _with_real_lines, abs_path, cur_text, hunk_old, hunk_new
                            )
                            if fixed_old != hunk_old or fixed_new != hunk_new:
                                hunk = {**spec, "old": fixed_old, "new": fixed_new}
                                hunk.pop("target", None)
                                hunk.pop("replacement", None)
                    raw_lines, err = self._apply_single_edit(
                        raw_lines,
                        hunk,
                        read_rec or ReadRecord(file_sha256=""),
                        default_eol=default_eol,
                        may_quote=may_quote,
                    )
                    if err is not None:
                        msg = f"Edit {idx}/{edit_count} failed: {err}" if edit_count > 1 else err
                        return _failure(tc, msg, is_mutating=True)
                new_text = "".join(raw_lines)
            elif content is not None and not edits:
                new_text = _as_text(content)
                lost = _would_be_lost(abs_path, old_text, new_text)
                if self.config.benchmark_mode:
                    old_lines = split_lines(old_text)
                    ratio = _large_overwrite_ratio(old_text, new_text) if len(old_lines) >= 5 else 0.0
                    is_large = bool(lost) or ratio > 0.70
                    confirmed = self._confirmed_overwrites.get(session.id, set())
                    if is_large and abs_path not in confirmed:
                        self._confirmed_overwrites.setdefault(session.id, set()).add(abs_path)
                        if ratio > 0.70:
                            detail = f"{round(ratio * 100)}% of lines changed"
                            warn = (
                                f"Warning: This edit replaces >70% of `{shown_path}` ({detail}). "
                                "Ensure this full replacement is intentional; retry the edit if confirmed."
                            )
                        else:
                            warn = (
                                f"Warning: This edit replaces or removes most of `{shown_path}` ({lost}). "
                                "Ensure this full replacement is intentional; retry the edit if confirmed."
                            )
                        return _failure(tc, warn, is_mutating=True)
                elif lost:
                    problem = (
                        f"If old is empty, new becomes the whole file, and {lost} would be gone. "
                        "To change or delete only a part, give that part as old, copied exactly as it is now."
                    )
                    near = may_quote and new_text.strip() and _closest_part(split_lines(old_text), split_lines(new_text))
                    if near:
                        problem += f" The closest part is this:\n{near}"
                    return _failure(tc, problem, is_mutating=True)
                if default_eol == "\r\n" and "\r" not in new_text:
                    new_text = new_text.replace("\n", "\r\n")
            else:
                return _failure(tc, "Give old and new. If old is empty, new becomes the whole file.", is_mutating=True)

        if exists and _writes_redaction_marker(old_text, new_text):
            return _failure(
                tc,
                "`[REDACTED]` hides a real value in this file, and this edit would replace "
                "that value with the marker. Leave those lines out of the edit.",
                is_mutating=True,
            )
        if exists and new_text == old_text:
            return _failure(tc, _nothing_changed(tc, old_text), is_mutating=True)
        try:
            new_bytes = new_text.encode(encoding)
        except UnicodeEncodeError as exc:
            return _failure(
                tc,
                f"`{shown_path}` is saved as {encoding}, which cannot store "
                f"{exc.object[exc.start]!r}. Use plain characters, or ask the user to "
                "convert the file to UTF-8 first.",
                is_mutating=True,
            )

        # Before asking the user or writing anything. In a thread, so that a slow check does not stop the whole app
        syntax_err = await asyncio.to_thread(check_syntax, abs_path, new_text)
        still_broken = (
            syntax_err is not None
            and exists
            and await asyncio.to_thread(check_syntax, abs_path, old_text) is not None
        )
        if syntax_err is not None and not still_broken:
            return _failure(tc, f"Pre-commit syntax check rejected edit: {syntax_err}", is_mutating=True)

        diff_lines = _unified_diff(old_text, new_text, abs_path.name, is_new=not exists)
        diff_preview = "".join(diff_lines) or "(no content change)"
        perm = await self.permissions.authorize_edit(
            session.id, ws_root, abs_path, diff_preview, session.terminal_mode
        )
        if not perm.allowed:
            note = f" (User note: {perm.user_note})" if perm.user_note else ""
            return _failure(tc, f"{perm.reason}{note}", is_mutating=True)
        # The user may have typed in this file while the question was open
        if abs_path.exists() != exists or (exists and abs_path.read_bytes() != raw_bytes):
            error = f"`{shown_path}` was changed by somebody else in the meantime. Read it again, then edit."
            return _failure(tc, error, is_mutating=True)

        try:
            snap = self._save(session.id, step_id, abs_path, new_bytes)
        except OSError as exc:
            state = "The file is as it was before." if exists else "Nothing was written."
            return _failure(tc, f"`{shown_path}` could not be written: {exc.strerror or exc}. {state}", is_mutating=True)
        if session.id in self._confirmed_overwrites:
            self._confirmed_overwrites[session.id].discard(abs_path)

        new_lines = split_lines(new_text)
        self._record_file_state(session.id, abs_path, new_text, set(range(1, len(new_lines) + 1)))

        added = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
        removed = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
        action_word = "Created" if snap.created_new else "Edited"
        count_note = f"{edit_count} edits, " if edit_count > 1 else ""
        out_parts = [f"{action_word} `{shown_path}` ({count_note}+{added} -{removed}, snapshot=step_{snap.step_id})."]
        if still_broken:
            out_parts.append(f"The file still has an error: {syntax_err}")
        if tc.name == "fs_edit":  # the earlier format repeats the change and gives new anchors
            compact_diff = diff_preview[:280]
            if len(diff_preview) > 280:
                compact_diff = compact_diff.rsplit("\n", 1)[0] + "\n... (diff clipped)"
            out_parts.append(compact_diff)
            if fresh_anchors := self._post_edit_anchors(split_lines(old_text), new_lines):
                out_parts.append(f"Fresh anchors:\n{fresh_anchors}")
        before = old_text if exists else None
        found = await asyncio.to_thread(syntax_check.note_for, abs_path, ws_root, before, new_text, session.id)
        if not found:  # an installed language server may see more, like a call with too few arguments
            found = await syntax_check.lsp_note(abs_path, ws_root, self.config, before, new_text)
        if found:
            out_parts.append(found)
        craft = await asyncio.to_thread(code_craft.note_for, abs_path, before, new_text)
        if craft:
            out_parts.append(craft)
        kept_diff = diff_preview[:_MAX_KEPT_DIFF_CHARS]
        if len(kept_diff) < len(diff_preview):
            kept_diff = kept_diff.rsplit("\n", 1)[0] + "\n"
        return ToolExecutionResult(
            tool_call_id=tc.id,
            tool_name=tc.name,
            ok=True,
            output="\n".join(out_parts),
            is_mutating=True,
            diff=SecretScrubber.scrub(kept_diff),
            wrote=hashlib.sha256(new_bytes).hexdigest(),
        )

    def _unread(
        self,
        tc: ToolCall,
        seen: ReadRecord | None,
        text: str,
        shown_path: str,
        *,
        by_text: bool,
        may_quote: bool,
    ) -> str:
        """Say why the model has to read a file before this edit, or return nothing if it may go on.

        A text that is in the file exactly once shows that the model knows the place. Replacing
        the whole file needs more: all of it must have been read as it is now.
        """
        fresh = seen is not None and bool(seen.file_sha256)
        if tc.name == "fs_edit":
            if fresh:
                return ""
            why = "File has not been read yet" if seen is None else "File changed on disk since last read"
            if may_quote:
                advice = f"Fresh Hashlines:\n{self._hashline_window(split_lines(text), 1, radius=15)}"
            else:
                advice = "It is protected: call `fs_read` first so the user can approve it."
            return f"{why} (`{shown_path}`). {advice}"
        if not may_quote and not fresh:
            return f"`{shown_path}` is protected. Read it first, so the user can approve it."
        if by_text:
            return ""
        total = len(split_lines(text))
        if total == 0 or (fresh and seen is not None and len(seen.read_lines) >= total):
            return ""
        return (
            f"`{shown_path}` already has {total} lines, and you have not read all of them as they are now. "
            "Give old to change only a part, or read the whole file first."
        )

    async def fs_search(self, session: SessionInfo, tc: ToolCall) -> ToolExecutionResult:
        """Find text in files, or files by their name."""
        ws_root = Path(session.workspace_root).resolve()
        pattern = str(tc.argument("pattern", "query") or "").strip()
        raw_path = str(tc.argument("path") or ws_root).strip()
        if not pattern:
            return _failure(tc, "Missing required `pattern` argument.")

        search_root = self._resolve_path(raw_path, ws_root)
        perm = await self.permissions.authorize_read(session.id, ws_root, search_root)
        if not perm.allowed:
            return _failure(tc, perm.reason)
        if not search_root.exists():
            return _failure(tc, f"Search path not found: `{_display_path(search_root, ws_root)}`.")

        mode = str(tc.argument("mode") or "").strip().lower()
        if mode == "glob" or (not mode and _is_name_pattern(pattern)):
            names = _find_names(search_root, pattern.removeprefix(f"{search_root}/"))
            if names or mode or ".*" not in pattern:  # `log.*` may also mean a text
                return _success(tc, "\n".join(names) or "(no matching files)")

        # Archived messages are indexed, which also finds words that stand apart
        is_archive_search = _is_archive_path(search_root)
        closest: list[str] = []
        if is_archive_search and self.store is not None:
            rows, closest = await self._search_archive(self.store, search_root, pattern)
            if rows:
                return _success(tc, "\n".join([*rows, _ARCHIVE_ADVICE]))

        in_harness_dir = ".harness" in search_root.parts
        if not is_archive_search and shutil.which("rg"):
            hits, problem = await _search_with_rg(search_root, pattern, in_harness_dir=in_harness_dir)
            if problem:
                return _failure(tc, f"Search failed: {problem}")
        else:
            hits = await asyncio.to_thread(
                _search_in_python, search_root, pattern,
                in_harness_dir=in_harness_dir, everything=is_archive_search,
            )  # fmt: skip
        if not hits and closest:
            return _success(tc, "\n".join(["(No line has all of this. The closest ones:)", *closest, _ARCHIVE_ADVICE]))
        if not hits:
            alike = [] if tc.name == "fs_search" else _find_names(search_root, f"*{pattern}*")[:10]
            also = f"\nFiles with such a name:\n{'\n'.join(alike)}" if alike else ""
            return _success(tc, f"(no matches){also}")
        shown = hits[:_MAX_HITS]
        if tc.name == "fs_search":  # the earlier format names the file on every line
            rows = [f"{h.file}:{h.line}:{h.text}" for h in shown]
        else:
            rows = []
            for index, hit in enumerate(shown):
                if index == 0 or shown[index - 1].file != hit.file:
                    rows.append(hit.file)
                rows.append(f"{hit.line}: {hit.text.strip()}")
        if len(hits) > len(shown):
            rows.append(f"[Only the first {_MAX_HITS} matches. Narrow the pattern or the path.]")
        return _success(tc, "\n".join(rows))

    @staticmethod
    async def _search_archive(
        store: SessionStore, search_root: Path, pattern: str
    ) -> tuple[list[str], list[str]]:
        """Look a pattern up in the archived messages. Returns the lines that match, and similar ones."""
        try:
            regex = re.compile(pattern)
        except re.error:
            regex = re.compile(re.escape(pattern))
        is_regex = bool(re.search(r"[\\^$.*+?()[\]{}|]", pattern))
        terms = [] if is_regex else [t.lower() for t in re.findall(r"[A-Za-z0-9_]+", pattern)]
        found = await store.search_archive_fts(None, pattern, limit=50, path_prefix=str(search_root))
        rows: list[str] = []
        similar: list[str] = []
        for hit in found:
            file = Path(hit.file_path)
            in_folder = search_root.is_dir() and file.is_relative_to(search_root)
            name = str(file.relative_to(search_root)) if in_folder else file.name
            low = hit.snippet.lower()
            fits = regex.search(hit.snippet) or (terms and all(t in low for t in terms))
            (rows if fits else similar).append(f"{name}:{hit.line_no}: {hit.snippet}")
        return rows[:30], similar[:6]


_ARCHIVE_ADVICE = "[FTS5 archive hits. Read the lines around one with read, start and end.]"


class _Hit(NamedTuple):
    """One line that matches a search."""

    file: str
    line: int
    text: str


_RG_ROW_RE = re.compile(r"(.+?):(\d+):(.*)")
_NAME_PATTERN_RE = re.compile(r"[\w@+./*?{},!-]+")


def _is_name_pattern(pattern: str) -> bool:
    """Tell file names such as `*.py` or `src/**/test_*` from a regex such as `def .*login`."""
    return "*" in pattern and ".*" not in pattern[:-2] and bool(_NAME_PATTERN_RE.fullmatch(pattern))


def _walk_files(root: Path, *, skip_harness: bool = False, everything: bool = False) -> Iterator[Path]:
    """List files in order, without folders that only hold generated or downloaded files."""
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        if not everything:
            dirs[:] = [d for d in dirs if d not in _IGNORED_DIRS and not (skip_harness and d == ".harness")]
        for name in sorted(files):
            yield Path(folder) / name


def _find_names(root: Path, pattern: str) -> list[str]:
    """Return files whose name or path matches a pattern such as `*.{ts,tsx}` or `src/**/*.py`."""
    if choice := re.search(r"\{([^{}]*)\}", pattern):
        patterns = [pattern[: choice.start()] + c + pattern[choice.end() :] for c in choice[1].split(",")]
    else:
        patterns = [pattern]
    patterns += [p.replace("**/", "") for p in patterns if "**/" in p]
    found = []
    for path in _walk_files(root) if root.is_dir() else [root]:
        shown = path.relative_to(root).as_posix() if root.is_dir() else path.name
        if any(fnmatch.fnmatch(path.name, p) or fnmatch.fnmatch(shown, p) for p in patterns):
            found.append(shown)
            if len(found) >= _MAX_HITS:
                break
    return found


def _may_search(path: Path, root: Path) -> bool:
    """Leave out protected files, also behind a link that leads somewhere else."""
    if is_sensitive_path(path):
        return False
    if not path.is_symlink():
        return True
    target = path.resolve()
    return target.is_relative_to(root.resolve()) and not is_sensitive_path(target)


def _search_in_python(root: Path, pattern: str, *, in_harness_dir: bool, everything: bool) -> list[_Hit]:
    """Search without ripgrep. Returns one more hit than is shown if there are more."""
    try:
        regex = re.compile(pattern)
    except re.error:
        regex = re.compile(re.escape(pattern))
    hits: list[_Hit] = []
    is_dir = root.is_dir()
    for path in _walk_files(root, skip_harness=not in_harness_dir, everything=everything) if is_dir else [root]:
        if is_dir and not everything and not _may_search(path, root):
            continue
        try:
            if not path.is_file() or path.stat().st_size > 1_000_000 or _is_binary_bytes(raw := path.read_bytes()):
                continue
        except OSError:
            continue
        shown = path.relative_to(root).as_posix() if is_dir else path.name
        in_file = 0
        for number, line in enumerate(split_lines(decode_text(raw)[0]), start=1):
            if not regex.search(line):
                continue
            hits.append(_Hit(shown, number, f" {line.strip()[:160]}"))
            in_file += 1
            if len(hits) > _MAX_HITS:
                return hits
            if is_dir and in_file >= _MAX_HITS_PER_FILE:
                break
    return hits


async def _search_with_rg(root: Path, pattern: str, *, in_harness_dir: bool) -> tuple[list[_Hit], str]:
    """Search with ripgrep, which also follows .gitignore. Returns the hits, or what went wrong."""
    skipped = [
        ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx",
        "**/.ssh/**", "**/.gnupg/**", "**/.aws/**", "**/.kube/**", "**/graphify-out/**",
        *([] if in_harness_dir else ["**/.harness/**"]),
        # ripgrep leaves these out only when a .gitignore says so, the search without it always does
        *(f"**/{name}/**" for name in sorted(_IGNORED_DIRS) if name != ".git"),
    ]  # fmt: skip
    arguments = ["--line-number", "--no-heading", "--with-filename", "--color", "never", "--sort", "path"]
    arguments += ["--max-count", str(_MAX_HITS_PER_FILE)] if root.is_dir() else []
    for name in skipped:
        arguments += ["--glob", f"!{name}"]

    async def _run(*extra: str) -> tuple[int, str, str]:
        # `-e` and `--` keep a pattern such as "-> None" or "--pre=x" from being an option
        process = await asyncio.create_subprocess_exec(
            "rg", *arguments, *extra, "-e", pattern, "--", "." if root.is_dir() else root.name,
            cwd=str(root if root.is_dir() else root.parent),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )  # fmt: skip
        out, err = await process.communicate()
        return process.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace").strip()

    code, stdout, stderr = await _run()
    if code == 2 and not stdout:
        # Not a valid pattern, such as "def foo(": look for that exact text instead
        code, stdout, stderr = await _run("--fixed-strings")
    if code == 2 and not stdout:
        return [], stderr[:200] or "ripgrep reported an error"
    hits: list[_Hit] = []
    for row in stdout.splitlines():
        if (match := _RG_ROW_RE.fullmatch(row)) is None:
            continue
        file = match[1].removeprefix("./")
        path = root / file if root.is_dir() else root
        if root.is_dir() and (is_sensitive_path(path) or (not in_harness_dir and ".harness" in path.parts)):
            continue
        hits.append(_Hit(file, int(match[2]), match[3][:220]))
    return hits, ""
