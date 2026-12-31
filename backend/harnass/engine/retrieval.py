"""One search over the code of a project, for the model and for the app's own checks.

Several sources find places in files: the words of the code (BM25), the names of functions and
classes, the file names, the map of the project (Graphify) and, where one is installed, a language
server. The places are put together, a place that two sources find counts once, and only the best
ones that fit a budget come back, as short references such as `cart.py:1-2 total` that the model
can open with `read`. Nothing here asks a model.

The index lives in `.harness/code_index.sqlite`. It keeps what it found per file, with the file's
hash, so after a change only that file is read again.
"""

from __future__ import annotations

import ast
import asyncio
import functools
import hashlib
import importlib
import inspect
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from harnass.config import HarnessConfig
from harnass.engine.prompt import _IGNORED_SCAN_DIRS, _blocked_non_code_roots, estimate_tokens, workspace_has_code
from harnass.engine.recall import _COMMON
from harnass.permissions.protected import is_sensitive_path


INDEX_NAME = "code_index.sqlite"
CODE_HEAD = "[Places in the code that may fit, found by the app. Read the ones you need]"
_INDEX_VERSION = "1"
_MAX_FILE_BYTES = 400_000
_WINDOW_LINES = 60  # code outside of functions and classes, and very long ones, in parts of this size
_MAX_SYMBOL_LINES = 120
_UPDATE_SECONDS = 3.0  # one update reads files this long at most. The rest comes the next time
_FRESH_SECONDS = 2.0  # a search right after another one does not look at the files again
_MAX_QUERY_TERMS = 12
_MIN_SHARE = 0.2  # places with less than this share of the best score are left out
_MOST_HITS = 8
_NOTE_REFS = 4
_NOTE_TOKENS = 1_500  # what the model would read if it opened every place named behind a question
_WEIGHTS = {"bm25": 1.0, "symbol": 0.9, "graph": 0.6, "lsp": 0.6, "file": 0.5, "embedding": 0.5, "changed": 0.3}
_EXTRA_WEIGHT = 0.5
_USES = frozenset({"calls", "indirect_call", "inherits", "imports", "imports_from", "references", "uses"})
_SKIPPED_NAMES = frozenset({"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "composer.lock", "Cargo.lock"})
# Words that every program has, and that say nothing about which place is meant
_CODE_WORDS = frozenset(
    """
    def return self this function const let var import from true false none null code file files defined define
    used call calls called class method methods where which line lines does work works value values
    """.split()
)
_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*|\d{2,}")
_PART_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_PATH_IN_TEXT_RE = re.compile(r"[\w./-]+\.[A-Za-z]{1,6}")
_LINE_RE = re.compile(r"\d+")
_TEST_NAME_RE = re.compile(r"(?:test_.*|.*_test|.*\.(?:test|spec)|.*Test|.*Tests)\.\w+")
# The files that a script or a web page loads from the project itself
_JS_IMPORT_RE = re.compile(r"""(?:\brequire\s*\(\s*|\bimport\s*\(\s*|\bfrom\s+|^\s*import\s+)(['"])([^'"\n]+)\1""", re.MULTILINE)
_JS_TRIES = ("", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", "/index.js", "/index.ts")
# Parts of a tree-sitter tree that hold more definitions inside
_BODY_TYPES = ("class", "impl", "interface", "trait", "struct", "object", "module", "namespace")
_DEF_WORDS = ("function", "class", "method", "interface", "struct", "impl", "enum", "trait", "type_alias", "module")

Source = Callable[[str, int], "list[RetrievalHit] | Awaitable[list[RetrievalHit]]"]
Embedder = Callable[[list[str]], list[list[float]]]


@dataclass
class RetrievalHit:
    """One place in a file that fits a question, and the sources that found it."""

    path: str
    start_line: int
    end_line: int
    symbol: str = ""
    score: float = 0.0
    sources: list[str] = field(default_factory=list)
    tokens: int = 0  # what reading the place costs

    @property
    def ref(self) -> str:
        """The short reference, such as `cart.py:1-2 total`."""
        place = f"{self.path}:{self.start_line}-{self.end_line}"
        return f"{place} {self.symbol}" if self.symbol else place


@dataclass
class IndexUpdate:
    """What one update of the index did."""

    indexed: list[str] = field(default_factory=list)  # new or changed files, read again
    removed: list[str] = field(default_factory=list)
    unchanged: int = 0
    complete: bool = True  # False when the time ran out; the rest comes the next time


@dataclass
class _Candidate:
    path: str
    start: int
    end: int
    symbol: str
    tokens: int
    scores: dict[str, float] = field(default_factory=dict)

    def add(self, source: str, value: float) -> None:
        self.scores[source] = max(self.scores.get(source, 0.0), value)

    def total(self) -> float:
        return sum(_WEIGHTS.get(name, _EXTRA_WEIGHT) * value for name, value in self.scores.items())


# ---------------------------------------------------------------------------------------------- words


def terms(text: str) -> list[str]:
    """The words of code or of a question, as the index keeps them: `computeTotal` gives computetotal, compute, total."""
    out: list[str] = []
    for word in _IDENT_RE.findall(text):
        whole = word.lower().replace("_", "").replace("$", "")
        if len(whole) < 2:
            continue
        out.append(whole)
        parts = [p.lower() for p in _PART_RE.findall(word)]
        if len(parts) > 1:
            out.extend(p for p in parts if len(p) > 1)
    return out


def _query_terms(query: str) -> list[str]:
    seen: list[str] = []
    for term in terms(query):
        if term not in seen and term not in _COMMON and term not in _CODE_WORDS and (len(term) > 2 or term.isdigit()):
            seen.append(term)
    # Names such as `compute_total` are the best signs, then the longer words
    named = {w.lower().replace("_", "") for w in _IDENT_RE.findall(query) if "_" in w or re.search(r"[a-z][A-Z]", w)}
    seen.sort(key=lambda t: (t not in named, -len(t)))
    return seen[:_MAX_QUERY_TERMS]


def _names_in(query: str) -> list[str]:
    """The words of a question that could be the name of a function, a class or a file, without its end."""
    found = []
    for word in _IDENT_RE.findall(query):
        low = word.lower()
        if len(low) > 2 and low not in _COMMON and low not in _CODE_WORDS and low not in found:
            found.append(low)
    return found


# ---------------------------------------------------------------------------------------------- symbols


def _tree_language(suffix: str) -> Any | None:
    from harnass.engine.syntax_check import _TREE

    known = _TREE.get(suffix)
    if known is None:
        return None
    try:
        from tree_sitter import Language

        return Language(getattr(importlib.import_module(f"tree_sitter_{known[1]}"), known[2])())
    except Exception:  # a reader that is not installed: the look of the lines has to do
        return None


def _name_of(node: Any) -> str:
    name = node.child_by_field_name("name")
    if name is None:
        return ""
    return name.text.decode("utf-8", "replace") if name.text else ""


def _tree_parts(node: Any, owner: str, depth: int) -> Iterable[tuple[int, int, str, int]]:
    for child in node.named_children:
        kind = child.type
        if kind in ("export_statement", "decorated_definition", "template_declaration"):
            yield from _tree_parts(child, owner, depth)
            continue
        if kind in ("lexical_declaration", "variable_declaration"):
            for declarator in child.named_children:
                value = declarator.child_by_field_name("value")
                if value is not None and value.type in ("arrow_function", "function_expression", "function", "class"):
                    name = _name_of(declarator)
                    if name:
                        yield child.start_point[0] + 1, child.end_point[0] + 1, f"{owner}{name}", depth
            continue
        name = _name_of(child)
        if name and any(word in kind for word in _DEF_WORDS):
            yield child.start_point[0] + 1, child.end_point[0] + 1, f"{owner}{name}", depth
            body = child.child_by_field_name("body")
            if body is not None and depth == 0 and any(word in kind for word in _BODY_TYPES):
                yield from _tree_parts(body, f"{name}.", depth + 1)


def _symbols(path: PurePosixPath, text: str, lines: list[str]) -> list[tuple[int, int, str, int]]:
    """Return `(start, end, name, depth)` of the functions and classes of a file."""
    suffix = path.suffix.lower()
    if suffix not in (".py", ".pyi"):
        language = _tree_language(suffix)
        if language is not None:
            try:
                from tree_sitter import Parser

                root = Parser(language).parse(text.encode("utf-8", "replace")).root_node
                return list(_tree_parts(root, "", 0))
            except Exception:
                pass
    from harnass.tools.outline import landmarks

    marks = landmarks(Path(path.name), text, lines)
    found = []
    for i, mark in enumerate(marks):
        end = mark.end
        if end is None:  # only the first line was recognised: up to the next part at the same depth
            later = [m.start - 1 for m in marks[i + 1 :] if m.depth <= mark.depth]
            end = later[0] if later else len(lines)
        found.append((mark.start, max(mark.start, end), mark.name, mark.depth))
    return found


def _chunks(path: PurePosixPath, text: str) -> list[tuple[int, int, str]]:
    """Cut a file into places that do not overlap: each function or class, and the code between them."""
    lines = text.splitlines()
    owner: list[str | None] = [None] * (len(lines) + 1)
    for start, end, name, _depth in sorted(_symbols(path, text, lines), key=lambda s: (s[0], -s[1])):
        for number in range(max(1, start), min(end, len(lines)) + 1):
            owner[number] = name  # the inner part comes later and wins
    found: list[tuple[int, int, str]] = []
    number = 1
    while number <= len(lines):
        name = owner[number]
        end = number
        limit = _MAX_SYMBOL_LINES if name else _WINDOW_LINES
        while end + 1 <= len(lines) and owner[end + 1] == name and end + 1 - number < limit:
            end += 1
        if any(line.strip() for line in lines[number - 1 : end]):
            found.append((number, end, name or ""))
        number = end + 1
    return found


def _imports(path: PurePosixPath, text: str) -> list[str]:
    """What a file imports: modules of Python, and the files that a script names."""
    suffix = path.suffix.lower()
    if suffix in (".py", ".pyi"):
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            return []
        found = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found += [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = "." * node.level + (node.module or "")
                found.append(base)
                found += [f"{base}.{alias.name}" if node.module else f"{base}{alias.name}" for alias in node.names]
        return found
    if suffix in (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".mts", ".cts", ".html", ".htm"):
        return [m[2] for m in _JS_IMPORT_RE.finditer(text) if m[2].startswith(".")]
    return []


# ---------------------------------------------------------------------------------------------- files


@functools.cache
def _kinds() -> tuple[frozenset[str], frozenset[str]]:
    """`(skipped folders, code suffixes)`. From the tools, which load this module themselves."""
    from harnass.tools.written_files import CODE_SUFFIXES, SKIPPED_FOLDERS

    return _IGNORED_SCAN_DIRS | SKIPPED_FOLDERS, CODE_SUFFIXES


def _skipped(rel: str) -> bool:
    skipped_dirs, code_suffixes = _kinds()
    parts = rel.split("/")
    if any(p in skipped_dirs or (p.startswith(".") and p not in (".", "..")) for p in parts[:-1]):
        return True
    name = parts[-1]
    return name in _SKIPPED_NAMES or ".min." in name or PurePosixPath(name).suffix.lower() not in code_suffixes


def _git_files(root: Path) -> list[str] | None:
    """The files that git knows or would add, which follows .gitignore. None when that cannot be asked."""
    git = shutil.which("git")
    if git is None or not (root / ".git").exists():
        return None
    try:
        done = subprocess.run(
            [git, "-C", str(root), "ls-files", "-co", "--exclude-standard", "-z"],
            capture_output=True, timeout=10, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return [name for name in done.stdout.decode("utf-8", "replace").split("\0") if name]


def _ignore_patterns(root: Path) -> list[str]:
    try:
        text = (root / ".gitignore").read_text("utf-8", "replace")
    except OSError:
        return []
    return [line.strip().rstrip("/") for line in text.splitlines() if line.strip() and not line.startswith(("#", "!"))]


def _walked_files(root: Path, most_seen: int) -> list[str]:
    """The files of a project without git: generated and downloaded folders and simple .gitignore lines are left out."""
    import fnmatch

    patterns = _ignore_patterns(root)
    skipped_dirs = _kinds()[0]
    found: list[str] = []
    for folder, dirs, files in os.walk(root):
        if len(found) > most_seen:  # a folder that is not one project
            break
        dirs[:] = sorted(d for d in dirs if d not in skipped_dirs and not d.startswith("."))
        base = Path(folder).relative_to(root).as_posix()
        if patterns:
            dirs[:] = [d for d in dirs if not any(fnmatch.fnmatch(d, p.lstrip("/")) for p in patterns)]
        for name in files:
            rel = name if base == "." else f"{base}/{name}"
            if not any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p.lstrip("/")) for p in patterns):
                found.append(rel)
    return found


def list_code_files(root: Path, most: int, most_seen: int = 12_000) -> list[str]:
    """The code files of a project as paths with /, without generated, ignored and secret ones."""
    names = _git_files(root)
    if names is None:
        names = _walked_files(root, most_seen)
    kept = sorted({n for n in names if not _skipped(n) and not is_sensitive_path(root / n)})
    return kept[:most]


def _resolve_import(module: str, source: str, files: set[str]) -> list[str]:
    """The files of the project that an import names, if any."""
    folder = PurePosixPath(source).parent
    if module.startswith("./") or module.startswith("../"):
        base = os.path.normpath((folder / module).as_posix()).replace("\\", "/")
        return [f"{base}{end}" for end in _JS_TRIES if f"{base}{end}" in files][:1]
    level = len(module) - len(module.lstrip("."))
    dotted = module.lstrip(".").replace(".", "/")
    tails = [f"{dotted}.py", f"{dotted}/__init__.py"] if dotted else ["__init__.py"]
    if level:
        here = folder
        for _ in range(level - 1):
            here = here.parent
        prefix = "" if str(here) == "." else f"{here.as_posix()}/"
        return [f"{prefix}{tail}" for tail in tails if f"{prefix}{tail}" in files][:1]
    for tail in tails:
        exact = [f for f in files if f == tail or f.endswith(f"/{tail}")]
        if exact:
            return sorted(exact, key=len)[:1]
    return []


# ---------------------------------------------------------------------------------------------- the index


_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, hash TEXT, mtime_ns INTEGER, size INTEGER, stem TEXT);
CREATE TABLE IF NOT EXISTS chunks(
    id INTEGER PRIMARY KEY, path TEXT, start_line INTEGER, end_line INTEGER, symbol TEXT, name_key TEXT, tokens INTEGER
);
CREATE INDEX IF NOT EXISTS chunks_path ON chunks(path);
CREATE INDEX IF NOT EXISTS chunks_name ON chunks(name_key);
CREATE TABLE IF NOT EXISTS imports(path TEXT, module TEXT);
CREATE INDEX IF NOT EXISTS imports_path ON imports(path);
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(name, body, tokenize='unicode61 remove_diacritics 2');
"""


class CodeIndex:
    """Finds the places in the code of one project that fit a question. See the module text."""

    def __init__(self, workspace_root: Path | str, config: HarnessConfig, *, graph_manager: Any | None = None) -> None:
        self.root = Path(workspace_root).expanduser().resolve()
        self.config = config
        self._graph_manager = graph_manager
        self._sources: dict[str, Source] = {}
        for name, fn in _SHARED_SOURCES.items():
            self._sources[name] = functools.partial(fn, workspace_root=self.root) if name in _ROOTED else fn
        self.embedder: Embedder | None = None  # set only by code that already has a local embedding model
        self._lock = threading.RLock()
        self._last_update = 0.0
        self._depth = 0
        self._target = self._where()
        self._db: sqlite3.Connection | None = None

    # ------------------------------------------------------------------ storage

    def _where(self) -> str:
        place = self.root / ".harness"
        if not self.root.is_dir() or self.root in _blocked_non_code_roots():
            return ":memory:"
        try:
            place.mkdir(exist_ok=True)
            ignore = place / ".gitignore"
            if not ignore.exists():
                ignore.write_text("*\n", encoding="utf-8")
        except OSError:
            return ":memory:"
        return str(place / INDEX_NAME)

    def _connect(self) -> sqlite3.Connection:
        if self._target != ":memory:":
            try:
                return self._prepared(sqlite3.connect(self._target, timeout=5, check_same_thread=False))
            except sqlite3.Error:  # a broken or locked file: from now on without one
                self._target = ":memory:"
        return self._prepared(sqlite3.connect(":memory:", check_same_thread=False))

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        """The index file is open only while it is used, so that the folder of a project can be removed."""
        with self._lock:
            if self._db is None:
                self._db = self._connect()
            self._depth += 1
            try:
                yield self._db
            finally:
                self._depth -= 1
                if self._depth == 0 and self._target != ":memory:":
                    self._db.commit()
                    self._db.close()
                    self._db = None

    @staticmethod
    def _prepared(db: sqlite3.Connection) -> sqlite3.Connection:
        db.executescript(_SCHEMA)
        row = db.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()
        if row is None or row[0] != _INDEX_VERSION:
            db.executescript("DELETE FROM files; DELETE FROM chunks; DELETE FROM imports; DELETE FROM chunk_fts;")
            db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('version', ?)", (_INDEX_VERSION,))
            db.commit()
        return db

    def close(self) -> None:
        """Let go of an index kept in memory. One in a file is closed after each use."""
        with self._lock:
            if self._db is not None and self._depth == 0:
                self._db.close()
                self._db = None

    def register_source(self, name: str, fn: Source) -> None:
        """Add a source of places, such as memory. `fn(query, limit)` returns hits, or an awaitable of them."""
        self._sources[name] = fn

    # ------------------------------------------------------------------ update

    def update(self) -> IndexUpdate:
        """Read again the files that changed since the last time, by their hash, and forget removed ones."""
        with self._session():
            result = IndexUpdate()
            known = {row[0]: (row[1], row[2], row[3]) for row in self._db.execute("SELECT path, hash, mtime_ns, size FROM files")}
            listed = list_code_files(self.root, self.config.graph_max_code_files, self.config.graph_max_total_files) if self.root.is_dir() else []
            gone = set(known) - set(listed)
            for rel in sorted(gone):
                self._forget(rel)
                self._db.execute("DELETE FROM files WHERE path = ?", (rel,))
            result.removed = sorted(gone)
            started = time.monotonic()
            for rel in listed:
                if time.monotonic() - started > _UPDATE_SECONDS:
                    result.complete = False
                    break
                state = self._update_one(rel, known.get(rel))
                if state == "indexed":
                    result.indexed.append(rel)
                elif state == "unchanged":
                    result.unchanged += 1
            self._db.commit()
            self._last_update = time.monotonic()
            return result

    def _update_one(self, rel: str, known: tuple[str, int, int] | None) -> str:
        path = self.root / rel
        try:
            facts = path.stat()
        except OSError:
            return "skipped"
        if known is not None and known[1] == facts.st_mtime_ns and known[2] == facts.st_size:
            return "unchanged"
        if facts.st_size > _MAX_FILE_BYTES:
            if known is not None:
                self._forget(rel)
                self._db.execute("DELETE FROM files WHERE path = ?", (rel,))
            return "skipped"
        try:
            raw = path.read_bytes()
        except OSError:
            return "skipped"
        digest = hashlib.sha256(raw).hexdigest()
        stem = PurePosixPath(rel).stem.lower()
        if known is not None and known[0] == digest:
            self._db.execute("UPDATE files SET mtime_ns = ?, size = ? WHERE path = ?", (facts.st_mtime_ns, facts.st_size, rel))
            return "unchanged"
        if b"\0" in raw[:8000]:
            return "skipped"
        self._forget(rel)
        self._index_text(rel, raw.decode("utf-8", "replace"))
        self._db.execute(
            "INSERT OR REPLACE INTO files(path, hash, mtime_ns, size, stem) VALUES (?, ?, ?, ?, ?)",
            (rel, digest, facts.st_mtime_ns, facts.st_size, stem),
        )
        return "indexed"

    def _forget(self, rel: str) -> None:
        self._db.execute("DELETE FROM chunk_fts WHERE rowid IN (SELECT id FROM chunks WHERE path = ?)", (rel,))
        self._db.execute("DELETE FROM chunks WHERE path = ?", (rel,))
        self._db.execute("DELETE FROM imports WHERE path = ?", (rel,))

    def _index_text(self, rel: str, text: str) -> None:
        pure = PurePosixPath(rel)
        lines = text.splitlines()
        path_terms = " ".join(terms(rel.replace("/", " ")))
        for start, end, symbol in _chunks(pure, text):
            body = "\n".join(lines[start - 1 : end])
            key = symbol.rpartition(".")[2].lower()
            cur = self._db.execute(
                "INSERT INTO chunks(path, start_line, end_line, symbol, name_key, tokens) VALUES (?, ?, ?, ?, ?, ?)",
                (rel, start, end, symbol, key, estimate_tokens(body)),
            )
            self._db.execute(
                "INSERT INTO chunk_fts(rowid, name, body) VALUES (?, ?, ?)",
                (cur.lastrowid, f"{' '.join(terms(symbol))} {path_terms}", " ".join(terms(body))),
            )
        self._db.executemany("INSERT INTO imports(path, module) VALUES (?, ?)", [(rel, m) for m in set(_imports(pure, text))])

    def _refresh(self) -> None:
        if time.monotonic() - self._last_update > _FRESH_SECONDS:
            self.update()

    # ------------------------------------------------------------------ sources

    def _chunk_at(self, path: str, line: int) -> _Candidate | None:
        row = self._db.execute(
            "SELECT path, start_line, end_line, symbol, tokens FROM chunks WHERE path = ? AND start_line <= ? AND end_line >= ? "
            "ORDER BY end_line - start_line LIMIT 1",
            (path, line, line),
        ).fetchone()
        return _Candidate(*row) if row else None

    def _from_words(self, query: str, found: dict[tuple[str, int], _Candidate]) -> None:
        words = _query_terms(query)
        if not words:
            return
        expr = " OR ".join(f'"{w}"' for w in words)
        rows = self._db.execute(
            "SELECT c.path, c.start_line, c.end_line, c.symbol, c.tokens, bm25(chunk_fts, 4.0, 1.0) FROM chunk_fts "
            "JOIN chunks c ON c.id = chunk_fts.rowid WHERE chunk_fts MATCH ? ORDER BY bm25(chunk_fts, 4.0, 1.0) LIMIT 40",
            (expr,),
        ).fetchall()
        best = max((-row[5] for row in rows), default=0.0)
        for *place, rank in rows:
            if best > 0:
                _put(found, _Candidate(*place)).add("bm25", -rank / best)

    def _from_names(self, query: str, found: dict[tuple[str, int], _Candidate]) -> None:
        names = _names_in(query)
        if not names:
            return
        marks = ",".join("?" * len(names))
        rows = self._db.execute(
            f"SELECT path, start_line, end_line, symbol, tokens, name_key FROM chunks WHERE name_key IN ({marks}) LIMIT 30",
            names,
        ).fetchall()
        for *place, _key in rows:
            _put(found, _Candidate(*place)).add("symbol", 1.0)
        for name in names[:6]:
            if len(name) < 4:
                continue
            for *place, _key in self._db.execute(
                "SELECT path, start_line, end_line, symbol, tokens, name_key FROM chunks WHERE name_key LIKE ? LIMIT 10",
                (f"%{name}%",),
            ):
                _put(found, _Candidate(*place)).add("symbol", 0.5)

    def _from_file_names(self, query: str, found: dict[tuple[str, int], _Candidate]) -> None:
        named = {p.strip("./") for p in _PATH_IN_TEXT_RE.findall(query)}
        stems = set(_names_in(query))
        rows = self._db.execute("SELECT path, stem FROM files").fetchall()
        for path, stem in rows:
            if path in named or any(path.endswith(f"/{n}") for n in named):
                value = 1.0
            elif stem in stems:
                value = 0.7
            else:
                continue
            mine = [c for c in found.values() if c.path == path]
            if not mine:
                first = self._db.execute(
                    "SELECT path, start_line, end_line, symbol, tokens FROM chunks WHERE path = ? ORDER BY start_line LIMIT 1",
                    (path,),
                ).fetchone()
                mine = [_put(found, _Candidate(*first))] if first else []
            for cand in mine:
                cand.add("file", value)

    def _graph(self) -> Any | None:
        try:
            if self._graph_manager is None:
                from harnass.tools.graph import GraphManager

                self._graph_manager = GraphManager(self.config)
            return self._graph_manager._load_graph_cached(self.root)
        except Exception:  # no map, or one that cannot be read
            return None

    def _from_graph(self, query: str, found: dict[tuple[str, int], _Candidate]) -> None:
        graph = self._graph()
        if graph is None:
            return
        names = _names_in(query)
        best = sorted(found.values(), key=lambda c: -c.total())[:4]
        names += [c.symbol.rpartition(".")[2].lower() for c in best if c.symbol]
        seen: set[str] = set()
        for name in dict.fromkeys(names):
            for rank, node_id in enumerate(self._graph_manager._resolve_nodes(graph, name, limit=3)):
                if node_id in seen:
                    continue
                seen.add(node_id)
                cand = self._node_chunk(graph, node_id, found)
                if cand is None:
                    continue
                cand.add("graph", 1.0 - rank * 0.2)
                for link in [*graph.outbound.get(node_id, ()), *graph.inbound.get(node_id, ())][:8]:
                    if str(link.get("relation")) not in _USES:
                        continue
                    other = str(link.get("target")) if str(link.get("source")) == node_id else str(link.get("source"))
                    near = self._node_chunk(graph, other, found)
                    if near is not None:
                        near.add("graph", 0.5)

    def _node_chunk(self, graph: Any, node_id: str, found: dict[tuple[str, int], _Candidate]) -> _Candidate | None:
        node = graph.nodes_by_id.get(node_id) or {}
        path = str(node.get("source_file") or "")
        line = _LINE_RE.search(str(node.get("source_location") or ""))
        if not path or line is None or Path(path).name == str(node.get("label") or ""):
            return None
        cand = self._chunk_at(path, int(line[0]))
        return _put(found, cand) if cand else None

    def _from_changes(self, changed: list[str], found: dict[tuple[str, int], _Candidate]) -> None:
        mine = {_rel(self.root, p) for p in changed}
        near = set(self.affected_by(sorted(mine)))
        for cand in found.values():
            if cand.path in mine:
                cand.add("changed", 1.0)
            elif cand.path in near:
                cand.add("changed", 0.5)
        if found:
            return
        for path in [*sorted(mine), *sorted(near)][:_MOST_HITS]:
            first = self._db.execute(
                "SELECT path, start_line, end_line, symbol, tokens FROM chunks WHERE path = ? ORDER BY start_line LIMIT 1", (path,)
            ).fetchone()
            if first:
                _put(found, _Candidate(*first)).add("changed", 1.0 if path in mine else 0.5)

    def _from_embeddings(self, query: str, found: dict[tuple[str, int], _Candidate]) -> None:
        """Compare meanings, only when the user turned it on and a local model was handed over. Nothing is loaded here."""
        if not self.config.retrieval_embeddings or self.embedder is None or not found:
            return
        best = sorted(found.values(), key=lambda c: -c.total())[:30]
        texts = [query, *(self._text_of(c.path, c.start, c.end) for c in best)]
        try:
            vectors = self.embedder(texts)
        except Exception:
            return
        first = vectors[0]
        for cand, vector in zip(best, vectors[1:], strict=False):
            cand.add("embedding", max(0.0, _cosine(first, vector)))

    def _text_of(self, path: str, start: int, end: int) -> str:
        try:
            lines = (self.root / path).read_text("utf-8", "replace").splitlines()
        except OSError:
            return ""
        return "\n".join(lines[start - 1 : end])

    def _candidates(self, query: str, changed: list[str] | None) -> dict[tuple[str, int], _Candidate]:
        with self._session():
            self._refresh()
            found: dict[tuple[str, int], _Candidate] = {}
            self._from_words(query, found)
            self._from_names(query, found)
            self._from_file_names(query, found)
            self._from_graph(query, found)
            if changed:
                self._from_changes(changed, found)
            self._from_embeddings(query, found)
            return found

    # ------------------------------------------------------------------ searching

    def retrieve(self, query: str, *, max_tokens: int, changed: list[str] | None = None) -> list[RetrievalHit]:
        """Return the fewest places that fit the question best and can all be read within `max_tokens`."""
        found = self._candidates(query, changed)
        extra = []
        for name, fn in self._sources.items():
            got = _safe_call(fn, query)
            if inspect.isawaitable(got):
                if inspect.iscoroutine(got):
                    got.close()  # only `aretrieve` can wait for it
                continue
            extra.append((name, got))
        return self._finish(found, extra, max_tokens)

    async def aretrieve(self, query: str, *, max_tokens: int, changed: list[str] | None = None) -> list[RetrievalHit]:
        """The same as `retrieve`, for code that runs in the event loop. It also asks a language server and async sources."""
        found = await asyncio.to_thread(self._candidates, query, changed)
        extra = []
        for name, fn in self._sources.items():
            got = _safe_call(fn, query)
            if inspect.isawaitable(got):
                try:
                    got = await asyncio.wait_for(got, timeout=5.0)
                except Exception:
                    continue
            extra.append((name, got))
        await self._from_lsp(found)
        return self._finish(found, extra, max_tokens)

    async def _from_lsp(self, found: dict[tuple[str, int], _Candidate]) -> None:
        """The places that use the best function or class, as a language server sees them, if one is installed."""
        lsp = await asyncio.to_thread(lsp_for, self.root, self.config)
        best = next((c for c in sorted(found.values(), key=lambda c: -c.total()) if c.symbol), None)
        if lsp is None or best is None:
            return
        name = best.symbol.rpartition(".")[2]
        line_text = self._text_of(best.path, best.start, best.start)
        col = line_text.find(name)
        if col < 0:
            return
        try:
            places = await asyncio.wait_for(lsp.references(self.root / best.path, best.start, col), timeout=5.0)
        except Exception:
            return
        for path, line in lsp_places(places, self.root)[:10]:
            cand = await asyncio.to_thread(self._locked_chunk_at, path, line)
            if cand is not None:
                _put(found, cand).add("lsp", 0.8)

    def _locked_chunk_at(self, path: str, line: int) -> _Candidate | None:
        with self._session():
            return self._chunk_at(path, line)

    def _finish(
        self, found: dict[tuple[str, int], _Candidate], extra: list[tuple[str, Any]], max_tokens: int
    ) -> list[RetrievalHit]:
        hits = [
            RetrievalHit(c.path, c.start, c.end, c.symbol, round(c.total(), 4), sorted(c.scores), c.tokens)
            for c in found.values()
        ]
        for name, got in extra:
            for hit in got if isinstance(got, list) else []:
                if isinstance(hit, RetrievalHit):
                    hits.append(
                        RetrievalHit(hit.path, hit.start_line, hit.end_line, hit.symbol, hit.score * _EXTRA_WEIGHT,
                                     sorted({*hit.sources, name}), hit.tokens)
                    )  # fmt: skip
        return choose(hits, max_tokens)

    # ------------------------------------------------------------------ links

    def affected_by(self, paths: list[str]) -> list[str]:
        """Files and tests that use these files, through the map or their imports, up to two steps away."""
        with self._session():
            self._refresh()
            files = {row[0] for row in self._db.execute("SELECT path FROM files")}
            users: dict[str, set[str]] = {}
            for path, module in self._db.execute("SELECT path, module FROM imports"):
                for target in _resolve_import(module, path, files):
                    if target != path:
                        users.setdefault(target, set()).add(path)
        for user, used in self._graph_links():
            users.setdefault(used, set()).add(user)
        start = {_rel(self.root, p) for p in paths}
        found: set[str] = set()
        todo = set(start)
        for _ in range(2):
            todo = {u for p in todo for u in users.get(p, ())} - found - start
            found |= todo
        stems = {PurePosixPath(p).stem.lower() for p in start}
        for path in files - start:
            name = PurePosixPath(path).name
            if _TEST_NAME_RE.fullmatch(name) and any(s and s in name.lower() for s in stems):
                found.add(path)
        return sorted(found)

    def _graph_links(self) -> Iterable[tuple[str, str]]:
        graph = self._graph()
        if graph is None:
            return []
        file_of = {nid: str(n.get("source_file") or "") for nid, n in graph.nodes_by_id.items()}
        pairs = set()
        for links in graph.outbound.values():
            for link in links:
                if str(link.get("relation")) not in _USES:
                    continue
                user, used = file_of.get(str(link.get("source")), ""), file_of.get(str(link.get("target")), "")
                if user and used and user != used:
                    pairs.add((user, used))
        return pairs


# ---------------------------------------------------------------------------------------------- helpers


def _put(found: dict[tuple[str, int], _Candidate], cand: _Candidate) -> _Candidate:
    return found.setdefault((cand.path, cand.start), cand)


def _rel(root: Path, path: str) -> str:
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(root).as_posix()
        except ValueError:
            return candidate.as_posix()
    return PurePosixPath(path.replace("\\", "/")).as_posix().removeprefix("./")


def _safe_call(fn: Source, query: str) -> Any:
    try:
        return fn(query, _MOST_HITS)
    except Exception:  # a source that breaks must not break the search
        return []


def _cosine(a: list[float], b: list[float]) -> float:
    top = sum(x * y for x, y in zip(a, b, strict=False))
    size = (sum(x * x for x in a) ** 0.5) * (sum(y * y for y in b) ** 0.5)
    return top / size if size else 0.0


def choose(hits: list[RetrievalHit], max_tokens: int, *, most: int = _MOST_HITS) -> list[RetrievalHit]:
    """Merge places that are the same or overlap, then keep the best ones that fit the budget."""
    hits = sorted(hits, key=lambda h: (-h.score, h.path, h.start_line))
    kept: list[RetrievalHit] = []
    for hit in hits:
        same = next(
            (k for k in kept if k.path == hit.path and k.start_line <= hit.end_line and hit.start_line <= k.end_line), None
        )
        if same is not None:
            same.sources = sorted({*same.sources, *hit.sources})
            continue
        kept.append(hit)
    if not kept:
        return []
    floor = kept[0].score * _MIN_SHARE
    chosen: list[RetrievalHit] = []
    room = max_tokens
    for hit in kept:
        if hit.score < floor or len(chosen) >= most:
            break
        cost = hit.tokens or estimate_tokens(hit.ref)
        if cost > room:
            continue
        chosen.append(hit)
        room -= cost
    return chosen


def format_refs(hits: list[RetrievalHit]) -> str:
    """The places as short lines that the model can open with `read`."""
    return "\n".join(f"- {hit.ref}" for hit in hits)


def lsp_places(result: Any, root: Path) -> list[tuple[str, int]]:
    """Places `(path, line)` in an answer of a language server, whatever shape it has. Lines count from 1."""
    found = []
    for item in result if isinstance(result, list) else []:
        get = item.get if isinstance(item, dict) else (lambda key, _item=item: getattr(_item, key, None))
        path = get("path") or get("uri") or ""
        line = get("line")
        if line is None and isinstance(get("range"), dict):
            line = (get("range").get("start") or {}).get("line")
            line = None if line is None else int(line) + 1  # the protocol counts from 0
        path = str(path).removeprefix("file://")
        if not path or line is None:
            continue
        found.append((_rel(root, path), int(line)))
    return found


def lsp_for(root: Path, config: HarnessConfig) -> Any | None:
    """The language servers of a project, when the LSP layer is there and turned on."""
    try:
        from harnass.tools.lsp import get_lsp  # type: ignore[import-not-found]
    except Exception:
        return None
    try:
        return get_lsp(root, config)
    except Exception:
        return None


_INDEXES: dict[Path, CodeIndex] = {}
# Sources that every project's index asks, such as the memories (engine/memory.py). Those in `_ROOTED` also get
# `workspace_root=` the project, so that they answer for it alone
_SHARED_SOURCES: dict[str, Source] = {}
_ROOTED: set[str] = set()


def register_source(name: str, fn: Callable[..., Any], *, rooted: bool = True) -> None:
    """Add a source to every index, now and later. `fn(query, limit, workspace_root=...)` when `rooted`."""
    _SHARED_SOURCES[name] = fn
    (_ROOTED.add if rooted else _ROOTED.discard)(name)
    with _INDEXES_LOCK:
        for index in _INDEXES.values():
            index.register_source(name, functools.partial(fn, workspace_root=index.root) if rooted else fn)
_INDEXES_LOCK = threading.Lock()


def code_index(workspace_root: Path | str, config: HarnessConfig, *, graph_manager: Any | None = None) -> CodeIndex:
    """The index of a project, kept while the app runs. A few projects at a time."""
    root = Path(workspace_root).expanduser().resolve()
    with _INDEXES_LOCK:
        index = _INDEXES.get(root)
        if index is None:
            while len(_INDEXES) >= 4:
                _INDEXES.pop(next(iter(_INDEXES))).close()
            index = _INDEXES[root] = CodeIndex(root, config, graph_manager=graph_manager)
        index.config = config
        if graph_manager is not None:
            index._graph_manager = graph_manager
        return index


async def code_note(workspace_root: Path | str, config: HarnessConfig, question: str) -> str:
    """Name the few places in the code that a question is about, behind it. Nothing when it names none."""
    root = Path(workspace_root)
    if not config.retrieval_context or not _names_in(question):
        return ""
    try:
        if not await asyncio.to_thread(workspace_has_code, root):
            return ""
        hits = await code_index(root, config).aretrieve(question, max_tokens=_NOTE_TOKENS)
    except Exception:  # the question is answered without it
        return ""
    # Only places whose name or file the question names: words alone would bring too much that does not fit
    named = [h for h in hits if {"symbol", "file"} & set(h.sources)][:_NOTE_REFS]
    return f"{CODE_HEAD}\n{format_refs(named)}" if named else ""
