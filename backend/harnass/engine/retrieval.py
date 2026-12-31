"""One search over the code of a project, for the model and for the app's own checks.

Several sources find places in files: the words of the code (BM25), the names of functions and
classes, the file names, the map of the project (Graphify) and, where one is installed, a language
server. The places are put together, a place that two sources find counts once, and only the best
ones that fit a budget come back, as short references such as `cart.py:1-2 total` that the model
can open with `read`. Nothing here asks a model.

The index lives in `.harness/code_index.sqlite`. It keeps what it found per file, with the file's
hash, so after a change only that file is read again. The files are read beside the answer
(engine/index_build.py): a question waits for that only a moment, and takes what is known by then.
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
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from harnass.config import HarnessConfig
from harnass.engine.code_words import FILLING, is_about_tests, other_words, told_and_code
from harnass.engine.index_build import IndexBuild, IndexUpdate
from harnass.engine.prompt import _IGNORED_SCAN_DIRS, _blocked_non_code_roots, estimate_tokens, workspace_has_code
from harnass.engine.recall import _COMMON


INDEX_NAME = "code_index.sqlite"
CODE_HEAD = "[Places in the code that may fit, found by the app. Read the ones you need]"
_INDEX_VERSION = "3"  # another number: what older versions kept is read again
_MAX_FILE_BYTES = 400_000
_WINDOW_LINES = 60  # code outside of functions and classes, and very long ones, in parts of this size
_MAX_SYMBOL_LINES = 120
_UPDATE_SECONDS = 3.0  # a tool of the model waits this long at most until the changed files are read
_NOTE_WAIT_S = 0.2  # and a message before it goes to the model. The rest is read beside the answer
_NOTE_SECONDS = 0.3  # with the search itself. A disk that takes longer gives no places
_KEEP_AFTER_S = 0.1  # what was read comes into the index in portions, so that nobody waits long for it
_GREP_SECONDS = 1.0  # git looks for a name in the files that the index does not know yet
_MOST_NAMED = 20  # files for the names in one question
_MOST_KEPT = 100  # and of such files in an index that has room for no others
_LOOK_AGAIN_AT = 6  # of the best files, when the look at all files is not done yet,
_LOOK_AGAIN_S = 0.05  # as far as it gets in this time
_FRESH_SECONDS = 2.0  # a search right after another one does not look at the files again
_MAX_QUERY_TERMS = 12
_MIN_SHARE = 0.2  # places with less than this share of the best score are left out
_FULL_SCORE = 2.0  # a better one says that the name is exact, not that the other places fit less
_MOST_HITS = 8
_OF_ONE_FILE = 1  # a question that names nothing is better served with places in several files
_NOTE_REFS = 4
_NOTE_TOKENS = 1_500  # what the model would read if it opened every place named behind a question
_SERVER_SECONDS = 5.0  # a language server that needs longer is left out
_USES_NAMED = 12
_FEW_WORDS = 5  # a question as short as "where is total defined" is about names
_LONG_WORD = 7  # letters of an ordinary word that may be the name of a function too, if only one has it
_TOP_LINES = 40  # of a file, where a text says what it is for
_MOST_COMMENT_LINES = 10  # above a function, that count as a part of it
# What a word counts in the name and path, in the comments, and in the code or, of a file, in the names in it
_IN_PLACE = "3.0, 2.0, 1.0"
_IN_FILE = "3.0, 2.0, 1.0"
_OTHER_WORDS = 0.3  # what a word counts that only means the same as one of the question
_MEANT_NAME = 1.7  # what the name of a function or a class counts that the question means
_EVERYDAY_NAME = 0.1  # and the name of a function that is an ordinary word of the question
_TEST_SHARE = 0.5  # and a test, unless the question is about tests
_WEIGHTS = {"bm25": 1.0, "about": 0.7, "symbol": 0.9, "graph": 0.6, "lsp": 0.6, "file": 0.5, "changed": 0.3}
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
_NAME_RE = re.compile(r"(?<![\w$./-])[A-Za-z_$][\w$]*(?:[./][A-Za-z_$][\w$]*)*")  # also Cart.total and app/cart.py
_QUOTED_RE = re.compile(r"`([A-Za-z_$][\w$./-]*(?:\(\))?)`")
_KIND_RE = re.compile(
    r"\b(?:function|method|class|component|hook|struct|interface)\s+([A-Za-z_$][\w$]*)"
    r"|\b([A-Za-z_$][\w$]*)\s+(?:function|method|class|component|hook|struct|interface)\b"
)
# An ordinary word that is used like a name, without "the" or "a": "what does total do", "make checkout quicker"
_BARE_RE = re.compile(
    r"\bdoes\s+(\w+)\s+(?:do|return|work|take|need|mean|expect|raise|throw|call|use)\b"
    r"|\b(?:make|fix|change|rename|refactor|rewrite|simplify|extend|explain|optimi[sz]e|speed up|document|test|call|calls"
    r"|calling|who uses)\s+(\w+)",
    re.IGNORECASE,
)
_LINE_RE = re.compile(r"\d+")
_TEST_NAME_RE = re.compile(r"(?:test_.*|.*_test|.*\.(?:test|spec)|.*Test|.*Tests)\.\w+")
_HASH_COMMENTS = frozenset({".py", ".pyi", ".rb", ".sh", ".bash", ".jl", ".ex", ".exs", ".ps1", ".toml", ".yaml", ".yml"})
# The files that a script or a web page loads from the project itself
_JS_IMPORT_RE = re.compile(r"""(?:\brequire\s*\(\s*|\bimport\s*\(\s*|\bfrom\s+|^\s*import\s+)(['"])([^'"\n]+)\1""", re.MULTILINE)
_JS_TRIES = ("", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", "/index.js", "/index.ts")
# What stands before the name of a function or a class where it is defined
_DEFINING = ("def", "class", "function", "const", "let", "var", "interface", "struct", "type", "enum", "fn", "func", "trait")
# Parts of a tree-sitter tree that hold more definitions inside
_BODY_TYPES = ("class", "impl", "interface", "trait", "struct", "object", "module", "namespace")
_DEF_WORDS = ("function", "class", "method", "interface", "struct", "impl", "enum", "trait", "type_alias", "module")

Source = Callable[[str, int], "list[RetrievalHit] | Awaitable[list[RetrievalHit]]"]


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
class _Read:
    """What one file gives to the index, worked out without holding it."""

    path: str
    digest: str
    facts: tuple[int, int]  # time and size
    places: list[tuple[int, int, str, str, int, str, str, str]] | None = None  # None: the text is the same as before
    words: tuple[str, str, str] = ("", "", "")  # of the file: its path, the text at its top, and the names in it
    imports: set[str] = field(default_factory=set)


@dataclass
class _Candidate:
    path: str
    start: int
    end: int
    symbol: str
    tokens: int
    scores: dict[str, float] = field(default_factory=dict)
    share: float = 1.0  # what is left of the score

    def add(self, source: str, value: float) -> None:
        self.scores[source] = max(self.scores.get(source, 0.0), value)

    def total(self) -> float:
        return self.share * sum(_WEIGHTS.get(name, _EXTRA_WEIGHT) * value for name, value in self.scores.items())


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
        if term not in seen and term not in _COMMON | FILLING | _CODE_WORDS and (len(term) > 2 or term.isdigit()):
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
    return _with_their_comments(found, lines, path.suffix.lower())


def _comment_marks(suffix: str) -> tuple[str, ...]:
    return ("#",) if suffix in _HASH_COMMENTS else ("//", "/*", "*", "<!--")


def _with_their_comments(places: list[tuple[int, int, str]], lines: list[str], suffix: str) -> list[tuple[int, int, str]]:
    """Give the comments between two functions to the one that follows, so that they are no places of their own."""
    marks = _comment_marks(suffix)
    kept: list[tuple[int, int, str]] = []
    above: tuple[int, int] | None = None  # comments that wait for what they are about
    for start, end, name in places:
        if above is not None:
            first, last = above
            begin = max(first, start - _MOST_COMMENT_LINES) if name and last + 1 == start else start
            while not lines[begin - 1].strip():
                begin += 1
            if first < begin and any(line.strip() for line in lines[first - 1 : min(last, begin - 1)]):
                kept.append((first, min(last, begin - 1), ""))
            start, above = begin, None
        if all(not line.strip() or line.lstrip().startswith(marks) for line in lines[start - 1 : end]):
            above = (start, end)
        else:
            kept.append((start, end, name))
    return [*kept, (*above, "")] if above is not None else kept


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


def _files_with(root: Path, names: set[str]) -> list[str]:
    """The files of a project with git that hold one of these names, first those that define it. Quicker than the index."""
    git, names = shutil.which("git"), {name for name in names if re.fullmatch(r"\w+", name)}
    if git is None or not names or not (root / ".git").exists():
        return []
    asked = [word for name in sorted(names) for word in ("-e", name)]
    try:
        done = subprocess.run(
            [git, "-C", str(root), "-c", "core.fsmonitor=false", "grep", "-zwFI", "--untracked", *asked],
            capture_output=True, timeout=_GREP_SECONDS, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):  # such as a slow disk
        return []
    defines = re.compile(rf"\b(?:{'|'.join(_DEFINING)})\s+(?:{'|'.join(names)})\b")
    first: dict[str, bool] = {}
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        rel, _, text = line.partition("\0")
        first[rel] = first.get(rel, False) or defines.search(text) is not None
    usable = [rel for rel in first if _belongs(root, rel)]
    return sorted(usable, key=lambda rel: not first[rel])[:_MOST_NAMED]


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


def _belongs(root: Path, name: str) -> bool:
    """Whether a file is code of the project, and no generated or secret one and no link that leads out of it."""
    from harnass.tools.fs import _may_search  # here, because the tools load this module themselves

    return not _skipped(name) and _is_text(name) and _may_search(root / name, root)


def _all_code_files(root: Path, most_seen: int, give_way: Callable[[], None] = lambda: None) -> tuple[list[str], bool]:
    """The code files of a project as paths with /, and whether that is all of them."""
    if not root.is_dir():
        return [], True
    names = _git_files(root)
    every = names is not None or len(names := _walked_files(root, most_seen)) <= most_seen
    kept = set()
    for name in names or ():
        if _belongs(root, name):
            kept.add(name)
        give_way()
    return sorted(kept), every


def _is_text(name: str) -> bool:
    """A name with bytes that are no UTF-8, which Linux allows, fits into no index and no message."""
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _fair_share(root: Path, names: list[str], most: int, give_way: Callable[[], None] = lambda: None) -> list[str]:
    """The files to read where there are too many: some of every folder, in each the ones that changed last.

    By their names alone, a folder full of generated pages would push out the code behind it in the alphabet."""
    if len(names) <= most:
        return names
    when: dict[str, int] = {}
    for name in names:
        try:
            when[name] = (root / name).stat().st_mtime_ns
        except OSError:
            when[name] = 0
        give_way()
    place: dict[str, int] = {}
    seen: dict[str, int] = {}
    for name in sorted(names, key=lambda n: (-when[n], n)):
        folder = name.rpartition("/")[0]
        place[name] = seen[folder] = seen.get(folder, 0) + 1
    return sorted(sorted(names, key=lambda n: (place[n], -when[n], n))[:most])


def list_code_files(root: Path, most: int, most_seen: int = 12_000) -> list[str]:
    """The code files of a project that the search reads, at most `most`."""
    return _fair_share(root, _all_code_files(root, most_seen)[0], most)


def _by_tail(files: Iterable[str]) -> dict[str, list[str]]:
    """The Python files by every end of their path, such as `app/cart.py` and `cart.py`."""
    found: dict[str, list[str]] = {}
    for name in files:
        if name.endswith(".py"):
            parts = name.split("/")
            for i in range(len(parts)):
                found.setdefault("/".join(parts[i:]), []).append(name)
    return found


def _resolve_import(module: str, source: str, files: set[str], by_tail: dict[str, list[str]]) -> list[str]:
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
    if dotted in sys.stdlib_module_names:  # `import json` means Python's own, not some json.py of the project
        return []
    for tail in tails:
        # What is in front of it has to be a folder that Python starts from, and no package itself
        exact = [f for f in by_tail.get(tail, ()) if f == tail or f"{f.removesuffix(tail)}__init__.py" not in files]
        if exact:
            near = source.split("/")
            return sorted(exact, key=lambda f: (-len(os.path.commonprefix([f.split("/"), near])), len(f), f))[:1]
    return []


def _words_of_name(name: str) -> list[str]:
    return [part.lower() for part in _PART_RE.findall(name)]


def _is_test_of(test: str, stems: list[list[str]]) -> bool:
    """Whether the name of a test holds the name of a file as whole words: test_cart.py that of cart.py, not of car.py."""
    words = _words_of_name(test)
    return any(stem and any(words[i : i + len(stem)] == stem for i in range(len(words))) for stem in stems)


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
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(name, told, body, tokenize='porter unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE IF NOT EXISTS file_fts USING fts5(name, told, parts, tokenize='porter unicode61 remove_diacritics 2');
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
        self._lock = threading.RLock()
        self._last_update = 0.0
        self._build: IndexBuild | None = None
        self._starting = threading.Lock()
        self.partial = ""  # says so when the search does not know all code files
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
        db.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
        row = db.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()
        if row is not None and row[0] == _INDEX_VERSION:
            db.executescript(_SCHEMA)
        else:
            db.executescript("DROP TABLE IF EXISTS chunk_fts; DROP TABLE IF EXISTS file_fts;")
            db.executescript(_SCHEMA + "DELETE FROM meta; DELETE FROM files; DELETE FROM chunks; DELETE FROM imports;")
            db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('version', ?)", (_INDEX_VERSION,))
            db.commit()
        return db

    def close(self, *, wait: bool = True) -> None:
        """Stop reading files, and let go of an index kept in memory. One in a file is closed after each use."""
        if self._build is not None:
            self._build.end(wait=wait)
        with self._lock:
            if self._db is not None and self._depth == 0:
                self._db.close()
                self._db = None

    def register_source(self, name: str, fn: Source) -> None:
        """Add a source of places, such as memory. `fn(query, limit)` returns hits, or an awaitable of them."""
        self._sources[name] = fn

    # ------------------------------------------------------------------ update

    def update(self) -> IndexUpdate:
        """Read again the files that changed until now, by their hash, and forget removed ones. Waits for that at
        most `_UPDATE_SECONDS`; the rest is read beside."""
        self._last_update = 0.0
        self._refresh()
        return self._build.result

    def _begin(self, question: str) -> tuple[bool, IndexBuild]:
        """Start to look through the files, unless that is under way. What the question is about comes first."""
        with self._starting:
            if began := self._build is None or self._build.ended:
                self._build = IndexBuild(self._read_files)
            if question:
                self._build.questions.append(question)
            if began:
                self._build.start()
            return began, self._build

    def _refresh(self, wait_s: float | None = None, question: str = "") -> bool:
        """Look at the files again, and wait for it at most so long. Returns whether the index knows them as they are."""
        until = time.monotonic() + (_UPDATE_SECONDS if wait_s is None else wait_s)
        while time.monotonic() - self._last_update > _FRESH_SECONDS or self._build is None:
            began, build = self._begin(question)
            if not build.wait(until - time.monotonic()):
                return False
            if began:
                return build.result.complete
            self._last_update = 0.0  # it may have passed a file before that changed, so once more
        return True

    def _read_files(self, build: IndexBuild) -> None:
        """One look through all files, in the thread of `build`. The index is held only while something comes into it."""
        with self._session() as db:
            known = {row[0]: (row[1], row[2], row[3]) for row in db.execute("SELECT path, hash, mtime_ns, size FROM files")}
            whole = db.execute("SELECT 1 FROM meta WHERE key = 'whole'").fetchone() is not None
        result, asked = build.result, 0
        if not whole:
            self.partial = _STILL_READING
        if not whole or len(known) >= self.config.graph_max_code_files:
            asked = len(build.questions)
            self._read_named(build, known)
        files, every = _all_code_files(self.root, self.config.graph_max_total_files, build.give_way)
        listed = _fair_share(self.root, files, self.config.graph_max_code_files, build.give_way)
        others = set(files).difference(listed)  # over the limit, but a question named them
        listed += [rel for rel in reversed(known) if rel in others][:_MOST_KEPT]
        result.total, too_many = len(files), len(files) - len(listed)
        new = [rel for rel in listed if rel not in known]
        result.left_out = too_many + len(new)
        self.partial = _left_out(result, every)
        if gone := sorted(set(known) - set(listed)):
            with self._session():
                for rel in gone:
                    self._forget(rel)
        result.removed = gone
        found: list[_Read] = []
        todo, kept_at = [*(rel for rel in listed if rel in known), *reversed(new)], time.monotonic()
        while todo and not build.stopped:
            if (new or too_many) and len(build.questions) > asked:
                asked = len(build.questions)
                words = set(_query_terms(" ".join(build.questions)))
                self._read_named(build, known)
                todo = sorted(todo, key=lambda rel: rel not in known and not words.isdisjoint(terms(rel)))
            began, rel = time.monotonic(), todo.pop()
            try:
                state = self._look_at(rel, known.get(rel))
            except Exception:  # one odd file must not take the search away from the whole project
                state = "skipped"
            result.left_out -= rel not in known
            if isinstance(state, _Read):
                found.append(state)
                result.indexed += [rel] if state.places is not None else []
            result.unchanged += state == "unchanged" or isinstance(state, _Read) and state.places is None
            if found and (not todo or began - kept_at > _KEEP_AFTER_S):
                self._keep(found)
                found, kept_at = [], time.monotonic()
                self.partial = _left_out(result, every)
            build.give_way()
        if build.stopped:
            return
        self._keep(found)
        with self._session() as db:
            db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('whole', '1')")
        result.complete = True
        self._last_update = time.monotonic()

    def _read_named(self, build: IndexBuild, known: dict[str, tuple[str, int, int]]) -> None:
        """Read the files that have a name from a question at once, before the others are even listed."""
        names = {re.split(r"[./]", name)[-1] for question in build.questions for name in _named_in(question)[0]}
        with self._session() as db:
            marks = ",".join("?" * len(names))
            rows = db.execute(f"SELECT name_key FROM chunks WHERE name_key IN ({marks})", [name.lower() for name in names])
            there = {row[0] for row in rows}
        found = []
        for rel in _files_with(self.root, {name for name in names if len(name) > 2 and name.lower() not in there}):
            with suppress(Exception):
                if rel not in known and isinstance(read := self._look_at(rel, None), _Read):
                    found.append(read)
        self._keep(found)
        known |= {read.path: (read.digest, *read.facts) for read in found}
        build.result.indexed += [read.path for read in found]

    def _look_at(self, rel: str, known: tuple[str, int, int] | None) -> _Read | str:
        """Read a file that is new or changed. "unchanged" or "skipped" when there is nothing to keep."""
        path = self.root / rel
        try:
            facts = path.stat()
        except OSError:
            return "skipped"
        if not stat.S_ISREG(facts.st_mode):  # reading a pipe would never end
            return "skipped"
        if known is not None and known[1] == facts.st_mtime_ns and known[2] == facts.st_size:
            return "unchanged"
        if facts.st_size > _MAX_FILE_BYTES:
            if known is not None:
                with self._session():
                    self._forget(rel)
            return "skipped"
        try:
            raw = path.read_bytes()
        except OSError:
            return "skipped"
        read = _Read(rel, hashlib.sha256(raw).hexdigest(), (facts.st_mtime_ns, facts.st_size))
        if known is not None and known[0] == read.digest:
            return read
        if b"\0" in raw[:8000]:
            return "skipped"
        self._cut(read, raw.decode("utf-8", "replace"))
        return read

    def _keep(self, found: list[_Read]) -> None:
        """Put what was read into the index."""
        if not found:
            return
        with self._session() as db:
            for read in found:
                if read.places is None:
                    db.execute("UPDATE files SET mtime_ns = ?, size = ? WHERE path = ?", (*read.facts, read.path))
                    continue
                self._forget(read.path)
                first = 0
                for start, end, symbol, key, tokens, *words in read.places:
                    cur = db.execute(
                        "INSERT INTO chunks(path, start_line, end_line, symbol, name_key, tokens) VALUES (?, ?, ?, ?, ?, ?)",
                        (read.path, start, end, symbol, key, tokens),
                    )
                    db.execute("INSERT INTO chunk_fts(rowid, name, told, body) VALUES (?, ?, ?, ?)", (cur.lastrowid, *words))
                    first = first or cur.lastrowid
                if first:  # the words of the file go under the number of its first place
                    db.execute("INSERT INTO file_fts(rowid, name, told, parts) VALUES (?, ?, ?, ?)", (first, *read.words))
                db.executemany("INSERT INTO imports(path, module) VALUES (?, ?)", [(read.path, m) for m in read.imports])
                db.execute(
                    "INSERT OR REPLACE INTO files(path, hash, mtime_ns, size, stem) VALUES (?, ?, ?, ?, ?)",
                    (read.path, read.digest, *read.facts, PurePosixPath(read.path).stem.lower()),
                )

    def _forget(self, rel: str) -> None:
        for table in ("chunk_fts", "file_fts"):
            self._db.execute(f"DELETE FROM {table} WHERE rowid IN (SELECT id FROM chunks WHERE path = ?)", (rel,))
        self._db.execute("DELETE FROM chunks WHERE path = ?", (rel,))
        self._db.execute("DELETE FROM imports WHERE path = ?", (rel,))
        self._db.execute("DELETE FROM files WHERE path = ?", (rel,))

    @staticmethod
    def _cut(read: _Read, text: str) -> None:
        """Work out the places of a file, with the words that they are found by."""
        pure = PurePosixPath(read.path)
        lines = text.splitlines()
        path_terms = " ".join(terms(read.path.replace("/", " ")))
        named: dict[str, None] = {}
        marks = _comment_marks(pure.suffix.lower())
        read.places = []
        for start, end, symbol in _chunks(pure, text):
            body = "\n".join(lines[start - 1 : end])
            # A long function or a class with methods is several places. Asked for by its name, the first one is meant
            key = "" if symbol in named else symbol.rpartition(".")[2].lower()
            named[symbol] = None
            told, code = told_and_code(lines[start - 1 : end], marks)
            words = (f"{' '.join(terms(symbol))} {path_terms}", " ".join(terms(told)), " ".join(terms(code)))
            read.places.append((start, end, symbol, key, estimate_tokens(body), *words))
        top = told_and_code(lines[:_TOP_LINES], marks)[0]
        read.words = (path_terms, " ".join(terms(top)), " ".join(terms(" ".join(named))))
        read.imports = set(_imports(pure, text))

    def _look_again(self, found: dict[tuple[str, int], _Candidate]) -> bool:
        """Whether one of the best files is not as the index knows it. It is read again now.

        For a search that did not wait until all files were looked at: what it names has to be right."""
        best = sorted(found.values(), key=lambda c: -c.total())
        news, until = False, time.monotonic() + _LOOK_AGAIN_S
        for path in list(dict.fromkeys(c.path for c in best))[:_LOOK_AGAIN_AT]:
            if time.monotonic() > until:
                break
            known = self._db.execute("SELECT hash, mtime_ns, size FROM files WHERE path = ?", (path,)).fetchone()
            if not (self.root / path).is_file():
                self._forget(path)
                news = True
                continue
            try:
                state = self._look_at(path, known)
            except Exception:
                continue
            if isinstance(state, _Read):
                self._keep([state])
                news = True
        return news

    # ------------------------------------------------------------------ sources

    def _chunk_at(self, path: str, line: int) -> _Candidate | None:
        row = self._db.execute(
            "SELECT path, start_line, end_line, symbol, tokens FROM chunks WHERE path = ? AND start_line <= ? AND end_line >= ? "
            "ORDER BY end_line - start_line LIMIT 1",
            (path, line, line),
        ).fetchone()
        return _Candidate(*row) if row else None

    def _from_words(self, query: str, found: dict[tuple[str, int], _Candidate]) -> None:
        """The places whose words fit: those of the place itself, and those of its file."""
        words = _query_terms(query)
        if not words:
            return
        others = other_words(words)
        places = self._ranked("chunk_fts", _IN_PLACE, words, others)
        files = self._ranked("file_fts", _IN_FILE, words, others)
        of_file: dict[str, float] = {}
        for number, share in files.items():
            row = self._db.execute("SELECT path FROM chunks WHERE id = ?", (number,)).fetchone()
            of_file[row[0]] = share
        for number, share in places.items():
            cand = _put(found, self._chunk(number))
            cand.add("bm25", share)
            cand.add("about", of_file.get(cand.path, 0.0))
        seen = {c.path for c in found.values()}
        for number, share in sorted(files.items(), key=lambda item: -item[1])[:_MOST_HITS]:
            if (cand := self._chunk(number)).path not in seen:
                cand = _put(found, self._best_in_file(cand.path, [*words, *others]) or cand)
                cand.add("about", share)

    def _chunk(self, number: int) -> _Candidate:
        return _Candidate(*self._db.execute("SELECT path, start_line, end_line, symbol, tokens FROM chunks WHERE id = ?", (number,)).fetchone())

    def _best_in_file(self, path: str, words: list[str]) -> _Candidate | None:
        first, last = self._db.execute("SELECT MIN(id), MAX(id) FROM chunks WHERE path = ?", (path,)).fetchone()
        row = self._db.execute(
            f"SELECT rowid FROM chunk_fts WHERE chunk_fts MATCH ? AND rowid BETWEEN ? AND ? ORDER BY bm25(chunk_fts, {_IN_PLACE}) LIMIT 1",
            (" OR ".join(f'"{w}"' for w in words), first, last),
        ).fetchone()
        return self._chunk(row[0]) if row else None

    def _ranked(self, table: str, weights: str, words: list[str], others: list[str]) -> dict[int, float]:
        """The rows that fit best, each with its share of the best score."""
        score: dict[int, float] = {}
        for some, weight in ((words, 1.0), (others, _OTHER_WORDS)):
            if some and weight:
                rows = self._db.execute(
                    f"SELECT rowid, bm25({table}, {weights}) FROM {table} WHERE {table} MATCH ? ORDER BY 2 LIMIT 80",
                    (" OR ".join(f'"{w}"' for w in some),),
                ).fetchall()
                for number, rank in rows:
                    score[number] = score.get(number, 0.0) - weight * rank
        best = max(score.values(), default=0.0)
        return {number: value / best for number, value in score.items()} if best > 0 else {}

    def _from_names(self, query: str, found: dict[tuple[str, int], _Candidate]) -> None:
        names = _names_in(query)
        if not names:
            return
        sure = _meant_as_names(query)
        for some, value in ([n for n in names if n in sure], _MEANT_NAME), ([n for n in names if n not in sure], _EVERYDAY_NAME):
            marks = ",".join("?" * len(some))
            for place in self._db.execute(
                f"SELECT path, start_line, end_line, symbol, tokens FROM chunks WHERE name_key IN ({marks}) LIMIT 30", some
            ):
                _put(found, _Candidate(*place)).add("symbol", value)
        for name in [name for name in names if name in sure and len(name) > 3][:6]:
            for place in self._db.execute(
                "SELECT path, start_line, end_line, symbol, tokens FROM chunks WHERE name_key LIKE ? LIMIT 10", (f"%{name}%",)
            ):
                _put(found, _Candidate(*place)).add("symbol", 0.5)

    def _from_file_names(self, query: str, found: dict[tuple[str, int], _Candidate]) -> None:
        named = {p.strip("./") for p in _PATH_IN_TEXT_RE.findall(query)}
        stems = set(_names_in(query))
        sure = _meant_as_names(query)
        rows = self._db.execute("SELECT path, stem FROM files").fetchall()
        for path, stem in rows:
            if path in named or any(path.endswith(f"/{n}") for n in named):
                value = 1.0
            elif stem in stems:
                value = 0.7 if stem in sure else _EVERYDAY_NAME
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
        # Everyday words of a question would lead to whatever happens to have that name
        names = sorted(_meant_as_names(query))[:6]
        best = sorted(found.values(), key=lambda c: -c.total())[:4]
        names += [f"{c.path}:{c.symbol.rpartition('.')[2]}" for c in best if c.symbol]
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

    def _candidates(
        self, query: str, changed: list[str] | None, wait_s: float | None = None, links: bool = True
    ) -> dict[tuple[str, int], _Candidate]:
        current = self._refresh(wait_s, query)
        with self._session():
            found = self._look_up(query, links)
            if not current and self._look_again(found):
                found = self._look_up(query, links)
            if changed:
                self._from_changes(changed, found)
            return found

    def _look_up(self, query: str, links: bool) -> dict[tuple[str, int], _Candidate]:
        found: dict[tuple[str, int], _Candidate] = {}
        self._from_words(query, found)
        self._from_names(query, found)
        self._from_file_names(query, found)
        if links:
            self._from_graph(query, found)
        if not is_about_tests(query):
            from harnass.engine.verification import is_test_file

            sure = _meant_as_names(query)
            for cand in found.values():
                if is_test_file(cand.path) and cand.symbol.rpartition(".")[2].lower() not in sure:
                    cand.share = _TEST_SHARE
        return found

    # ------------------------------------------------------------------ searching

    def retrieve(
        self, query: str, *, max_tokens: int, changed: list[str] | None = None, shown_lines: int = 0
    ) -> list[RetrievalHit]:
        """Return the fewest places that fit the question best and can all be read within `max_tokens`.

        With `shown_lines` only that many lines of a place count, and the best one is never left out."""
        found = self._candidates(query, changed)
        extra = []
        for name, fn in self._sources.items():
            got = _safe_call(fn, query)
            if inspect.isawaitable(got):
                if inspect.iscoroutine(got):
                    got.close()  # only `aretrieve` can wait for it
                continue
            extra.append((name, got))
        return self._finish(query, found, extra, max_tokens, shown_lines)

    async def aretrieve(
        self, query: str, *, max_tokens: int, changed: list[str] | None = None, shown_lines: int = 0, quick: bool = False,
        keep: Callable[[list[RetrievalHit]], list[RetrievalHit]] | None = None,
    ) -> list[RetrievalHit]:  # fmt: skip
        """The same as `retrieve`, for code that runs in the event loop. It also asks async sources and a language
        server. `quick` leaves that one and the map out, and waits only a moment for files that are still to be read.
        `keep` leaves places out before the best ones are chosen."""
        wait_s = _NOTE_WAIT_S if quick else None
        found = await asyncio.to_thread(self._candidates, query, changed, wait_s, not quick)
        extra = []
        for name, fn in self._sources.items():
            got = _safe_call(fn, query)
            if inspect.isawaitable(got):
                try:
                    got = await asyncio.wait_for(got, timeout=5.0)
                except Exception:
                    continue
            extra.append((name, got))
        if not quick:
            await self._from_lsp(found)
        return await asyncio.to_thread(self._finish, query, found, extra, max_tokens, shown_lines, keep)

    async def _from_lsp(self, found: dict[tuple[str, int], _Candidate]) -> None:
        """The places that use the best function or class, as a language server sees them, if one is installed."""
        best = next((c for c in sorted(found.values(), key=lambda c: -c.total()) if c.symbol), None)
        lsp = lsp_for(self.root, self.config)  # not in a thread: the servers belong to the event loop
        if lsp is None or best is None:
            return
        try:
            async with asyncio.timeout(_SERVER_SECONDS):
                at = await self._name_at(lsp, best)
                places = await lsp.references(self.root / best.path, *at) if at else []
        except Exception:
            return
        for cand in await asyncio.to_thread(self._chunks_at, lsp_places(places, self.root)[:10]):
            if cand is not None:
                _put(found, cand).add("lsp", 0.8)

    async def _name_at(self, lsp: Any, place: _Candidate) -> tuple[int, int] | None:
        """Line and column, both from 1, where a function or class has its name. A decorator or comment can come first."""
        name = place.symbol.rpartition(".")[2]
        for symbol in await lsp.symbols(self.root / place.path):
            if symbol.name == name and place.start <= symbol.name_line <= place.end:
                return symbol.name_line, symbol.name_col
        text = await asyncio.to_thread(self._lines, place.path)
        marks = ("@", "#", "//", "/*", "*")
        return next(
            (
                (number, found.start() + 1)
                for number, line in enumerate(text[place.start - 1 : place.end], start=place.start)
                if not line.lstrip().startswith(marks) and (found := _word(name).search(line))
            ),
            None,
        )

    async def about_name(self, asked: str) -> str:
        """What a language server knows about one name: where it is defined, what it is, and who uses it.

        Nothing without a server, for a question of several words, or when it takes too long."""
        whole = asked.strip().removesuffix("()").rpartition(":")[2]  # also cart.py:Cart.total()
        name = whole.rpartition(".")[2]
        lsp = lsp_for(self.root, self.config) if _IDENT_RE.fullmatch(name) else None
        if lsp is None:
            return ""
        try:
            async with asyncio.timeout(_SERVER_SECONDS):
                return await self._about(lsp, name, whole)
        except Exception:  # the map answers alone
            return ""

    async def _about(self, lsp: Any, name: str, whole: str) -> str:
        place, use = await asyncio.to_thread(self._places_of, name, whole)
        if place is not None and (at := await self._name_at(lsp, place)):
            path, defined = place.path, [(place.path, at[0])]
        elif use is not None:  # nothing here has this name: a use of it leads to the place, often in a library
            path, at = use[0], use[1:]
            defined = lsp_places(await lsp.definition(self.root / path, *at), self.root)[:1]
        else:
            return ""
        what = await lsp.hover(self.root / path, *at)
        found = lsp_places(await lsp.references(self.root / path, *at), self.root)
        uses = [use for use in dict.fromkeys(found) if use not in defined and not Path(use[0]).is_absolute()]
        if not what and uses:  # some only explain a call
            lines = await asyncio.to_thread(self._lines, uses[0][0])
            call = re.search(rf"{_word(name).pattern}\s*\(", lines[uses[0][1] - 1]) if uses[0][1] <= len(lines) else None
            what = await lsp.signature(self.root / uses[0][0], uses[0][1], call.end() + 1) if call else ""
        if not what and not uses:
            return ""
        said = [f"Language server: `{name}`"]
        if defined:
            file, line = defined[0]
            outside = f"{'/'.join(PurePosixPath(file).parts[-2:])}, outside the project" if Path(file).is_absolute() else ""
            said[0] += f" is defined in {outside or f'{file}:{line}'}"
        if what:  # the type, which can go over several lines, up to the documentation
            first = re.sub(r"```\w*", "", what).strip().split("\n\n")[0]
            said.append(" ".join(first.split()).replace("( ", "(")[:300])
        if uses:
            inside = await asyncio.to_thread(self._chunks_at, uses[:_USES_NAMED])
            shown = [f"{p}:{n}" + (f" ({c.symbol})" if c and c.symbol else "") for (p, n), c in zip(uses, inside, strict=False)]
            more = f" and {len(uses) - len(shown)} more" if len(uses) > len(shown) else ""
            said.append(f"Used at {', '.join(shown)}{more}")
        return "\n".join(said)

    def _places_of(self, name: str, whole: str) -> tuple[_Candidate | None, tuple[str, int, int] | None]:
        """Where the code defines a name, and if it does not, one place that uses it: path, line and column."""
        self._refresh()
        with self._session():
            rows = self._db.execute(
                "SELECT path, start_line, end_line, symbol, tokens FROM chunks WHERE name_key = ? LIMIT 30", (name.lower(),)
            ).fetchall()
            exact = [row for row in rows if row[3].rpartition(".")[2] == name] or rows
            if exact:
                return _Candidate(*min(exact, key=lambda row: row[3] != whole)), None
            found: dict[tuple[str, int], _Candidate] = {}
            self._from_words(name, found)
        for cand in sorted(found.values(), key=lambda c: -c.total())[:5]:
            for number, line in enumerate(self._lines(cand.path)[cand.start - 1 : cand.end], start=cand.start):
                if match := _word(name).search(line):
                    return None, (cand.path, number, match.start() + 1)
        return None, None

    def rare_names(self, words: set[str]) -> list[RetrievalHit]:
        """The places of those words that are exactly the name of one function or class. `publish` in five places means none."""
        found = []
        with self._session():
            for word in sorted(words):
                rows = self._db.execute(
                    "SELECT path, start_line, end_line, symbol FROM chunks WHERE name_key = ? LIMIT 2", (word.lower(),)
                ).fetchall()
                if len(rows) == 1 and rows[0][3].rpartition(".")[2] == word:
                    found.append(RetrievalHit(*rows[0]))
        return found

    def _lines(self, path: str) -> list[str]:
        try:
            return (self.root / path).read_text("utf-8", "replace").splitlines()
        except OSError:
            return []

    def _chunks_at(self, places: list[tuple[str, int]]) -> list[_Candidate | None]:
        with self._session():
            return [self._chunk_at(path, line) for path, line in places]

    def _finish(
        self, query: str, found: dict[tuple[str, int], _Candidate], extra: list[tuple[str, Any]], max_tokens: int,
        shown_lines: int = 0, keep: Callable[[list[RetrievalHit]], list[RetrievalHit]] | None = None,
    ) -> list[RetrievalHit]:  # fmt: skip
        hits = [
            RetrievalHit(c.path, c.start, c.end, c.symbol, round(c.total(), 4), sorted(c.scores), c.tokens)
            for c in found.values()
        ]
        others = [(name, hit) for name, got in extra if isinstance(got, list) for hit in got if isinstance(hit, RetrievalHit)]
        if others:
            with self._session():
                hits += [self._located(name, hit) for name, hit in others]
        of_one_file = 0 if _meant_as_names(query) else _OF_ONE_FILE
        return choose(keep(hits) if keep else hits, max_tokens, shown_lines=shown_lines, of_one_file=of_one_file)

    def _located(self, source: str, hit: RetrievalHit) -> RetrievalHit:
        """A hit of another source. One that knows only the file, or a name in it, gets the lines from the index."""
        place = None
        if hit.symbol:
            row = self._db.execute(
                "SELECT path, start_line, end_line, symbol, tokens FROM chunks WHERE path = ? AND name_key = ? LIMIT 1",
                (hit.path, hit.symbol.rpartition(".")[2].lower()),
            ).fetchone()
            place = _Candidate(*row) if row else None
        if place is None and hit.start_line == hit.end_line:
            place = self._chunk_at(hit.path, hit.start_line)
        where = (place.start, place.end, place.symbol) if place else (hit.start_line, hit.end_line, hit.symbol)
        return RetrievalHit(
            hit.path, *where, hit.score * _EXTRA_WEIGHT, sorted({*hit.sources, source}), place.tokens if place else hit.tokens
        )

    # ------------------------------------------------------------------ links

    def affected_by(self, paths: list[str], *, seconds: float = 0.0) -> list[str]:
        """Files and tests that use these files, through the map or their imports, up to two steps away.

        With `seconds`, only what was found by then, in the files as the last search knew them. Other chats can use
        the index meanwhile."""
        until = time.monotonic() + seconds if seconds else float("inf")
        self._refresh(0.0 if seconds else None)
        with self._session():
            files = {row[0] for row in self._db.execute("SELECT path FROM files")}
            imports = self._db.execute("SELECT path, module FROM imports").fetchall()
        users: dict[str, set[str]] = {}
        by_tail = _by_tail(files)
        for number, (path, module) in enumerate(imports):
            if number % 500 == 0 and time.monotonic() > until:
                break
            for target in _resolve_import(module, path, files, by_tail):
                if target != path:
                    users.setdefault(target, set()).add(path)
        for user, used in self._graph_links() if time.monotonic() < until else ():
            users.setdefault(used, set()).add(user)
        start = {_rel(self.root, p) for p in paths}
        found: set[str] = set()
        todo = set(start)
        for _ in range(2):
            todo = {u for p in todo for u in users.get(p, ())} - found - start
            found |= todo
        stems = [_words_of_name(stem) for p in start if (stem := PurePosixPath(p).stem) != "__init__"]
        for path in files - start:
            name = PurePosixPath(path).name
            if _TEST_NAME_RE.fullmatch(name) and _is_test_of(PurePosixPath(path).stem, stems):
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


_STILL_READING = (
    "The files of the project are still being read for the first time, so something can be missing here. `search` looks at all"
)


def _left_out(result: IndexUpdate, every: bool) -> str:
    """Says so when the search does not know all code files."""
    if not result.left_out and every:
        return ""
    some, whole = f"{result.total - result.left_out:,}", f"{result.total:,}" if every else f"more than {result.total:,}"
    return f"Only {some} of {whole} code files were looked at, so something can be missing here. `search` looks at all"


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


def _word(name: str) -> re.Pattern[str]:
    """Finds a name that stands alone, and not as a part of a longer one."""
    return re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])")


def _safe_call(fn: Source, query: str) -> Any:
    try:
        return fn(query, _MOST_HITS)
    except Exception:  # a source that breaks must not break the search
        return []


def choose(
    hits: list[RetrievalHit], max_tokens: int, *, most: int = _MOST_HITS, shown_lines: int = 0, of_one_file: int = 0
) -> list[RetrievalHit]:
    """Merge places that are the same or overlap, then keep the best ones that fit the budget.

    With `shown_lines`, only that many lines of a place are shown and count, and the best place always stays.
    After `of_one_file` places of a file, the best ones of the other files come first."""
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
    floor = min(kept[0].score, _FULL_SCORE) * _MIN_SHARE
    seen: dict[str, int] = {}
    place: dict[int, int] = {}
    for hit in kept:
        seen[hit.path] = seen.get(hit.path, 0) + 1
        place[id(hit)] = seen[hit.path]
    chosen: list[RetrievalHit] = []
    room = max_tokens
    for hit in sorted(kept, key=lambda h: 0 < of_one_file < place[id(h)]):
        if hit.score < floor:
            continue
        if len(chosen) >= most:
            break
        cost = hit.tokens or estimate_tokens(hit.ref)
        if 0 < shown_lines < (lines := hit.end_line - hit.start_line + 1):
            cost = cost * shown_lines // lines
        if cost > room and (chosen or not shown_lines):
            continue
        chosen.append(hit)
        room = max(0, room - cost)
    return chosen


def format_refs(hits: list[RetrievalHit]) -> str:
    """The places as short lines that the model can open with `read`."""
    return "\n".join(f"- {hit.ref}" for hit in hits)


def lsp_places(result: Any, root: Path) -> list[tuple[str, int]]:
    """Places `(path, line)` in an answer of a language server, whatever shape it has. Lines count from 1."""
    found = []
    for item in result if isinstance(result, list) else []:
        get = item.get if isinstance(item, dict) else (lambda key, _item=item: getattr(_item, key, None))
        path = str(get("path") or "")
        if not path and get("uri"):
            from harnass.tools.lsp import uri_to_path

            try:
                path = uri_to_path(str(get("uri")))
            except ValueError:  # not a file, such as a text inside a library
                continue
        line = get("line")
        if line is None and isinstance(get("range"), dict):
            line = (get("range").get("start") or {}).get("line")
            line = None if line is None else int(line) + 1  # the protocol counts from 0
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
                _INDEXES.pop(next(iter(_INDEXES))).close(wait=False)
            index = _INDEXES[root] = CodeIndex(root, config, graph_manager=graph_manager)
        index.config = config
        if graph_manager is not None:
            index._graph_manager = graph_manager
        return index


def close_indexes(folder: Path | None = None) -> None:
    """Stop reading files for the projects in a folder that goes away, or for all when the app ends."""
    with _INDEXES_LOCK:
        roots = [root for root in _INDEXES if folder is None or root.is_relative_to(folder.resolve())]
        closed = [_INDEXES.pop(root) for root in roots]
    for index in closed:
        index.close()


def _named_in(question: str) -> tuple[set[str], set[str]]:
    """The words of a question that can only be names in code, and the long ordinary words that may be one too."""
    sure: set[str] = {part.removesuffix("()") for part in _QUOTED_RE.findall(question)}
    sure |= {word for pair in _KIND_RE.findall(question) for word in pair if word}
    sure |= {path.strip("./") for path in _PATH_IN_TEXT_RE.findall(question)}  # also my-file.ts
    maybe: set[str] = set()
    for match in _NAME_RE.finditer(question):
        word = match[0]
        starts_a_sentence = not re.search(r"[\w,;:)'\"-]\s+$", question[: match.start()])
        looks_like_code = "_" in word.strip("_") or "." in word or re.search(r"[a-z0-9][A-Z]", word)
        if looks_like_code or question[match.end() :].startswith("()") or (word[0].isupper() and not starts_a_sentence):
            sure.add(word)
        elif len(word) >= _LONG_WORD and word.lower() not in _COMMON | _CODE_WORDS:
            maybe.add(word)
    return sure, maybe


def _meant_as_names(question: str) -> set[str]:
    """The words of a question, in small letters, that are the name of something in the code and not everyday words."""
    sure = {name.lower() for named in _named_in(question)[0] for name in re.split(r"[./]", named)}
    sure |= {word.lower() for pair in _BARE_RE.findall(question) for word in pair if word}
    return sure | set(_names_in(question) if len(question.split()) <= _FEW_WORDS else ())


def _is_named(hit: RetrievalHit, names: set[str]) -> bool:
    """Whether one of the names is that of the place: `total`, `Cart.total`, or `cart.total` for total in cart.py."""
    owner, _, last = hit.symbol.rpartition(".")
    owners = {owner.rpartition(".")[2], PurePosixPath(hit.path).stem} if last else set()
    for name in names:
        front, _, end = name.rpartition(".")
        if end and end == last and (not front or front.rpartition(".")[2] in owners):
            return True
        if name == hit.path or hit.path.endswith(f"/{name.removeprefix('./')}"):
            return True
    return False


async def code_note(workspace_root: Path | str, config: HarnessConfig, question: str) -> str:
    """Name the few places in the code that a question is about, behind it. Nothing when it names none."""
    root = Path(workspace_root)
    sure, maybe = _named_in(question) if config.retrieval_context else (set(), set())
    if not sure and not maybe:
        return ""
    try:
        if not await asyncio.to_thread(workspace_has_code, root):
            return ""
        # Without the language server and the map: they would only add places that are not named, and time before
        # every answer
        async with asyncio.timeout(_NOTE_SECONDS):
            index = code_index(root, config)
            hits = await index.aretrieve(question, max_tokens=_NOTE_TOKENS, shown_lines=_MAX_SYMBOL_LINES, quick=True)
            rare = await asyncio.to_thread(index.rare_names, maybe) if maybe and len(question.split()) > 3 else []
    except Exception:  # the question is answered without it
        return ""
    # Only places whose name or file the question names: words alone would bring too much that does not fit
    named = [h for h in hits if _is_named(h, sure)]
    named += [h for h in rare if h.ref not in {other.ref for other in named}]
    return f"{CODE_HEAD}\n{format_refs(named[:_NOTE_REFS])}" if named else ""
