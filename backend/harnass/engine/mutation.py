"""Mutation testing: small, deliberate mistakes in the changed code, to see whether the tests notice them.

A mistake that no test notices ("a mutant that survives") shows a place that the tests do not really check.
Everything runs in a copy of the project in a temporary folder, so the user's files are only ever read, also
when the run is stopped or fails. The code with a mistake in it really runs, so three things keep it harmless: no
mistake goes into code that works with files, programs, databases or the network (`mutation_safety`), the tests get
folders of their own and no keys (`mutation_runner`), and nothing runs where the project names its real folder.
One test process at a time, with limits on the number of mutants, on time and on memory. No model is asked anything.
"""

from __future__ import annotations

import ast
import asyncio
import difflib
import mmap
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterable, Iterator
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple
from urllib.parse import quote

from harnass.engine.mutation_safety import CodeMap, Places, TooMuchCode, read_code, script_places, units_of
from harnass.permissions.protected import is_sensitive_path

if TYPE_CHECKING:
    from harnass.engine.checks import CheckResult
    from harnass.models import SessionInfo
    from harnass.tools.pty_runner import PtyTerminalRunner

PYTHON = frozenset({".py"})
SCRIPT = frozenset({".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx"})
_MAX_FILE_CHARS = 300_000
_MAX_FILES = 12  # files to make mutants in
_NEAR = 3  # lines around a changed line of a script that count as changed
# Folders that are not copied: other programs make them again
_NEVER_COPIED = frozenset({".git", ".hg", ".svn", ".harness", "__pycache__", ".idea", ".vscode"})
_LEFT_OUT = frozenset(
    {".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", "graphify-out", "coverage", ".next", ".turbo",
     ".parcel-cache", ".cache", "target"}
)  # fmt: skip
_MARK = b"\xef\xbb\xbf"
_PACKAGES = frozenset({"node_modules", "bower_components"})
_TEMPORARY = "harnass-mutation-"
_OLD_SECONDS = 24 * 3600
_MAX_COPY_FILES = 20_000
_MAX_COPY_BYTES = 300 * 1024 * 1024
_MIN_RUN_SECONDS = 10
_SLOWER = 3  # a mutant may take this many times as long as the tests without one
_MOST_EVIDENCE = 8


class Mutant(NamedTuple):
    """One small mistake: in a file, the text from `start` to `end` becomes `new`."""

    file: str
    line: int
    kind: str  # condition, comparison, boundary, return, call, arithmetic
    start: int
    end: int
    old: str
    new: str
    rank: int = 0  # 0 in changed code, 1 elsewhere in a changed file, 2 in another file

    def applied(self, text: str) -> str:
        return text[: self.start] + self.new + text[self.end :]

    def __str__(self) -> str:
        return f"{self.file} line {self.line}: {_short(self.old)} became {_short(self.new)} ({self.kind})"


def _short(text: str, most: int = 40) -> str:
    text = " ".join(text.split())
    return text if len(text) <= most else text[: most - 1] + "…"


# ------------------------------------------------------------------ which lines changed


def changed_lines(before: bytes | str | None, after: bytes | str | None) -> set[int] | None:
    """The numbers of the lines that are new or changed, counted from 1. None means all: a new file."""
    if before is None or after is None:
        return None
    old = before.decode("utf-8", "replace") if isinstance(before, bytes) else before
    new = after.decode("utf-8", "replace") if isinstance(after, bytes) else after
    lines: set[int] = set()
    matcher = difflib.SequenceMatcher(None, old.splitlines(), new.splitlines(), autojunk=False)
    for tag, _, _, j1, j2 in matcher.get_opcodes():
        if tag in ("replace", "insert"):
            lines.update(range(j1 + 1, j2 + 1))
        elif tag == "delete":
            lines.add(j1 + 1)  # the line after what was taken out
    return lines


def can_mutate(name: str) -> bool:
    return Path(name).suffix.lower() in PYTHON | SCRIPT


# ------------------------------------------------------------------ Python, with its own syntax tree

_COMPARE = {
    ast.Eq: (r"==", "!="), ast.NotEq: (r"!=", "=="), ast.Lt: (r"<(?!=)", ">="), ast.LtE: (r"<=", ">"),
    ast.Gt: (r">(?!=)", "<="), ast.GtE: (r">=", "<"), ast.Is: (r"\bis\b(?!\s+not\b)", "is not"),
    ast.IsNot: (r"\bis\s+not\b", "is"), ast.In: (r"(?<!not )\bin\b", "not in"), ast.NotIn: (r"\bnot\s+in\b", "in"),
}  # fmt: skip
_BOUNDARY = {ast.Lt: "<=", ast.LtE: "<", ast.Gt: ">=", ast.GtE: ">"}
_ARITHMETIC = {
    ast.Add: (r"\+", "-"), ast.Sub: (r"-", "+"), ast.Mult: (r"(?<!\*)\*(?!\*)", "/"), ast.Div: (r"(?<!/)/(?!/)", "*"),
    ast.FloorDiv: (r"//", "/"), ast.Mod: (r"%", "*"), ast.Pow: (r"\*\*", "*"),
}  # fmt: skip


def python_mutants(name: str, text: str, lines: set[int] | None = None) -> list[Mutant]:
    """Every mutant of the functions of a Python file. In functions that touch `lines` they rank first."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    places = Places(text)
    found: dict[tuple[int, int, str], Mutant] = {}
    functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)]
    for function in functions:
        last = function.end_lineno or function.lineno
        rank = 0 if lines is None or any(function.lineno <= n <= last for n in lines) else 1
        for statement in function.body:
            for node in ast.walk(statement):
                for mutant in _python_node(name, text, places, node, rank):
                    key = (mutant.start, mutant.end, mutant.new)
                    if key not in found or found[key].rank > rank:
                        found[key] = mutant
    return sorted(found.values(), key=lambda m: (m.rank, m.start))


def _python_node(name: str, text: str, places: Places, node: ast.AST, rank: int) -> Iterable[Mutant]:
    def make(kind: str, start: int, end: int, new: str) -> Mutant:
        line = text.count("\n", 0, start) + 1
        return Mutant(name, line, kind, start, end, text[start:end], new, rank)

    if isinstance(node, ast.If | ast.While | ast.IfExp | ast.Assert):
        start, end = places.of(node.test)
        yield make("condition", start, end, f"not ({text[start:end]})")
    elif isinstance(node, ast.Compare) and len(node.ops) == 1:
        op = type(node.ops[0])
        if op in _COMPARE:
            pattern, swapped = _COMPARE[op]
            if place := _operator(text, places, node.left, node.comparators[0], pattern):
                yield make("comparison", *place, swapped)
                if op in _BOUNDARY:
                    yield make("boundary", *place, _BOUNDARY[op])
        for side in (node.left, node.comparators[0]):
            if isinstance(side, ast.Constant) and type(side.value) is int:
                yield make("boundary", *places.of(side), str(side.value + 1))
    elif isinstance(node, ast.Return) and node.value is not None:
        value = node.value
        if isinstance(value, ast.Constant) and value.value is None:
            return
        new = str(not value.value) if isinstance(value, ast.Constant) and isinstance(value.value, bool) else "None"
        yield make("return", *places.of(value), new)
    elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call | ast.Await):
        call = node.value.value if isinstance(node.value, ast.Await) else node.value
        if isinstance(call, ast.Call):
            yield make("call", *places.of(node), "pass")
    elif isinstance(node, ast.BinOp) and type(node.op) in _ARITHMETIC:
        pattern, new = _ARITHMETIC[type(node.op)]
        if place := _operator(text, places, node.left, node.right, pattern):
            yield make("arithmetic", *place, new)
    elif isinstance(node, ast.AugAssign) and type(node.op) in (ast.Add, ast.Sub):
        pattern = r"\+=" if isinstance(node.op, ast.Add) else r"-="
        if place := _operator(text, places, node.target, node.value, pattern):
            yield make("arithmetic", *place, "-=" if isinstance(node.op, ast.Add) else "+=")


def _operator(text: str, places: Places, left: ast.AST, right: ast.AST, pattern: str) -> tuple[int, int] | None:
    """Where the one operator between two parts is. Nothing when a comment or anything unclear is between them."""
    begin, finish = places.of(left)[1], places.of(right)[0]
    gap = text[begin:finish]
    if "#" in gap or "\\" in gap:
        return None
    found = list(re.finditer(pattern, gap))
    if len(found) != 1:
        return None
    return begin + found[0].start(), begin + found[0].end()


# ------------------------------------------------------------------ JavaScript and TypeScript, by their words

_REGEX_BEFORE = set("(,=:[!&|?{};+-*%<>~^")
_REGEX_WORDS = frozenset({"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw", "yield", "await"})


def code_only(text: str) -> str:
    """The text with strings, template strings and regular expressions as `_`, and comments as spaces.

    Lines stay where they are, so that a place in it is the same place in the text.
    """
    out = list(text)
    i, n = 0, len(text)
    last = ""  # the last character of code that is not a space

    def blank(start: int, end: int, fill: str) -> None:
        for k in range(start, min(end, n)):
            if out[k] not in "\r\n":
                out[k] = fill

    while i < n:
        c = text[i]
        if c == "/" and text.startswith("//", i):
            end = _line_end(text, i)
            blank(i, end, " ")
            i = end
        elif c == "/" and text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            blank(i, end, " ")
            i = end
        elif c in "'\"`":
            end = _string_end(text, i)
            blank(i, end, "_")
            i, last = end, "_"
        elif c == "/" and (not last or last in _REGEX_BEFORE or _word_before(text, i) in _REGEX_WORDS):
            end = _regex_end(text, i)
            if end:
                blank(i, end, "_")
                i, last = end, "_"
            else:
                i, last = i + 1, c
        else:
            if not c.isspace():
                last = c
            i += 1
    return "".join(out)


def _line_end(text: str, i: int) -> int:
    ends = [k for k in (text.find("\n", i), text.find("\r", i)) if k >= 0]
    return min(ends) if ends else len(text)


def _string_end(text: str, i: int) -> int:
    quote, k, n = text[i], i + 1, len(text)
    while k < n:
        c = text[k]
        if c == "\\":
            k += 2
            continue
        if c == quote:
            return k + 1
        if c in "\r\n" and quote != "`":
            return k  # a string without its end: stop at the line
        k += 1
    return n


def _regex_end(text: str, i: int) -> int:
    """The end of a regular expression that begins at `i`, with its flags, or 0 if it is none."""
    k, n, in_class = i + 1, len(text), False
    while k < n:
        c = text[k]
        if c in "\r\n":
            return 0
        if c == "\\":
            k += 2
            continue
        if c == "[":
            in_class = True
        elif c == "]":
            in_class = False
        elif c == "/" and not in_class:
            k += 1
            while k < n and (text[k].isalnum() or text[k] in "_$"):
                k += 1
            return k
        k += 1
    return 0


def _word_before(text: str, i: int) -> str:
    found = re.search(r"([A-Za-z_$][\w$]*)\s*$", text[max(0, i - 40) : i])
    return found[1] if found else ""


_JS_COMPARE = {"===": "!==", "!==": "===", "==": "!=", "!=": "==", "<": ">=", "<=": ">", ">": "<=", ">=": "<"}
_JS_BOUNDARY = {"<": "<=", "<=": "<", ">": ">=", ">=": ">"}
_JS_ARITHMETIC = {"+": "-", "-": "+", "*": "/", "/": "*", "%": "*"}
# These find what could be one of the places, and `script_places` says whether it is
_JS_OP_RE = re.compile(r"(?<=\s)(===|!==|==|!=|<=|>=|<|>)(?=\s)")
_JS_NUMBER_RE = re.compile(r"(?<=[^=>][<>]\s)(\d+)(?![\w.])|(?<=[<>]=\s)(\d+)(?![\w.])")
_JS_MATH_RE = re.compile(r"(?<=\s)([+\-*/%])(?=\s)")
_JS_CONDITION_RE = re.compile(r"(?<![\w$.])(if|while)\s*\(")
_JS_RETURN_RE = re.compile(r"(?<![\w$.])return[ \t]+(?=\S)")
_JS_CALL_RE = re.compile(
    r"^[ \t]*(?:await[ \t]+)?(?!(?:if|for|while|switch|catch|function|return|typeof|new|super|import|export)\b)"
    r"[A-Za-z_$][\w$]*(?:\??\.[A-Za-z_$][\w$]*)*[ \t]*\(",
    re.MULTILINE,
)
_OPEN, _CLOSE = "([{", ")]}"


def script_mutants(name: str, text: str, lines: set[int] | None = None) -> list[Mutant]:
    """Every mutant of a JavaScript or TypeScript file, found in its code only, never in strings or comments."""
    code = code_only(text)
    starts = [0, *(m.end() for m in re.finditer(r"\r\n|\r|\n", text))]

    def line_of(place: int) -> int:
        low, high = 0, len(starts) - 1
        while low < high:
            middle = (low + high + 1) // 2
            if starts[middle] <= place:
                low = middle
            else:
                high = middle - 1
        return low + 1

    real = script_places(text, Path(name).suffix.lower())

    def make(kind: str, start: int, end: int, new: str) -> Mutant:
        line = line_of(start)
        near = lines is None or any(abs(line - n) <= _NEAR for n in lines)
        return Mutant(name, line, kind, start, end, text[start:end], new, 0 if near else 1)

    found: list[Mutant] = []
    for match in _JS_OP_RE.finditer(code):
        op = match[1]
        if match.start(1) not in real["operator"]:  # such as the `>` that closes a tag
            continue
        found.append(make("comparison", match.start(1), match.end(1), _JS_COMPARE[op]))
        if op in _JS_BOUNDARY:
            found.append(make("boundary", match.start(1), match.end(1), _JS_BOUNDARY[op]))
    for match in _JS_NUMBER_RE.finditer(code):
        group = 1 if match[1] else 2
        if match.start(group) in real["number"]:
            found.append(make("boundary", match.start(group), match.end(group), str(int(match[group]) + 1)))
    for match in _JS_MATH_RE.finditer(code):
        if match.start(1) in real["operator"]:
            found.append(make("arithmetic", match.start(1), match.end(1), _JS_ARITHMETIC[match[1]]))
    for match in _JS_CONDITION_RE.finditer(code):
        close = _closing(code, match.end() - 1)
        if close and code[match.end() : close].strip() and match.end() in real["condition"]:
            found.append(make("condition", match.end(), close, f"!({text[match.end() : close]})"))
    for match in _JS_RETURN_RE.finditer(code):
        if match.start() in real["return"] and (mutant := _js_return(text, code, match.end(), make)):
            found.append(mutant)
    for match in _JS_CALL_RE.finditer(code):
        if (mutant := _js_call(text, code, match, make)) and mutant.start in real["call"]:
            found.append(mutant)
    unique = {(m.start, m.end, m.new): m for m in found}
    return sorted(unique.values(), key=lambda m: (m.rank, m.start))


def _closing(code: str, opening: int) -> int:
    """The place of the bracket that closes the one at `opening`, or 0."""
    depth = 0
    for k in range(opening, len(code)):
        c = code[k]
        if c in _OPEN:
            depth += 1
        elif c in _CLOSE:
            depth -= 1
            if depth == 0:
                return k
    return 0


def _js_return(text: str, code: str, start: int, make: Callable[[str, int, int, str], Mutant]) -> Mutant | None:
    depth, k = 0, start
    while k < len(code):
        c = code[k]
        if c in _OPEN:
            depth += 1
        elif c in _CLOSE:
            if depth == 0:
                break
            depth -= 1
        elif c in "\r\n":
            if depth:
                return None  # over several lines: not clear enough
            break
        elif c == ";" and depth == 0:
            break
        k += 1
    value = text[start:k].rstrip()
    if not value or value in ("null", "undefined") or depth:
        return None
    new = {"true": "false", "false": "true"}.get(value, "null")
    return make("return", start, start + len(value), new)


def _js_call(text: str, code: str, match: re.Match[str], make: Callable[[str, int, int, str], Mutant]) -> Mutant | None:
    close = _closing(code, match.end() - 1)
    if not close:
        return None
    rest_end = _line_end(code, close)
    rest = code[close + 1 : rest_end].strip()
    if rest not in ("", ";"):
        return None
    begin = match.start() + len(match[0]) - len(match[0].lstrip())
    end = close + 1 + (code[close + 1 : rest_end].find(";") + 1 if rest == ";" else 0)
    return make("call", begin, end, ";")


def mutants_of(name: str, text: str, lines: set[int] | None = None) -> list[Mutant]:
    suffix = Path(name).suffix.lower()
    if len(text) > _MAX_FILE_CHARS:
        return []
    if suffix in PYTHON:
        return python_mutants(name, text, lines)
    if suffix in SCRIPT:
        return script_mutants(name, text, lines)
    return []


def _still_valid(mutant: Mutant, text: str) -> bool:
    """Whether the changed file can still be read. A mistake in the syntax would only test the parser."""
    changed = mutant.applied(text)
    if changed == text:
        return False
    if Path(mutant.file).suffix.lower() in PYTHON:
        try:
            ast.parse(changed)
        except (SyntaxError, ValueError):
            return False
        return True
    from harnass.engine.syntax_check import first_mistake

    path = Path(mutant.file)
    try:
        return bool(first_mistake(path, text)) or not first_mistake(path, changed)
    except Exception:  # without a reader for the language, the tests decide
        return True


class Choice(NamedTuple):
    """The mutants to try, and how many changed functions are left as they are because a mistake there could do harm."""

    mutants: list[Mutant]
    left_out: int


def choose(
    texts: dict[str, str], lines: dict[str, set[int] | None], most: int, *, code: CodeMap | None = None
) -> Choice:
    """At most `most` mutants of what was changed, each kind of mistake in turn.

    `lines` names the changed files and their changed lines. Only where nothing changed can get a mutant, functions
    that use what was changed get some, also those in the other files of `texts`.
    """
    code = code or CodeMap(unit for name, text in texts.items() for unit in units_of(name, text))
    changed = code.changed(lines)
    ours = {id(unit) for unit in changed}
    names = {name for unit in changed for name in (unit.name, *unit.makes) if name}
    every: list[Mutant] = []
    left_out: set[int] = set()
    for name, text in texts.items():
        for mutant in mutants_of(name, text, lines.get(name)):
            unit = code.at(name, mutant.start)
            if unit is None:
                continue
            if not code.may_change(unit):
                left_out |= {id(unit)} & ours
            elif id(unit) in ours:
                every.append(mutant._replace(rank=0))
            elif unit.uses & names:
                every.append(mutant._replace(rank=1 if name in lines else 2))
    chosen = _in_turn([m for m in every if m.rank == 0], texts, most) or _in_turn(every, texts, most)
    return Choice(chosen, len(left_out))


def _in_turn(every: list[Mutant], texts: dict[str, str], most: int) -> list[Mutant]:
    seen: dict[tuple[int, str], int] = {}
    order: list[tuple[tuple[int, int, str, int], Mutant]] = []
    for mutant in sorted(every, key=lambda m: (m.rank, m.file, m.start)):
        count = seen[(mutant.rank, mutant.kind)] = seen.get((mutant.rank, mutant.kind), -1) + 1
        order.append(((mutant.rank, count, mutant.file, mutant.start), mutant))
    chosen: list[Mutant] = []
    for _, mutant in sorted(order, key=lambda pair: pair[0]):
        if len(chosen) >= most:
            break
        if _still_valid(mutant, texts[mutant.file]):
            chosen.append(mutant)
    return chosen


# ------------------------------------------------------------------ which files and tests


def is_test(name: str) -> bool:
    from harnass.engine.verification import is_test_file

    return is_test_file(name)


def linked_files(root: Path, config: object, changed: list[str]) -> list[str]:
    """Files linked to the changed ones by imports, where the code index of the app knows them."""
    try:
        from harnass.engine.retrieval import code_index  # type: ignore[import-not-found]
    except ImportError:
        return []
    try:
        index = code_index(root, config)  # the one that the search uses, so that the files are read once
        index.update()
        return [str(name).replace("\\", "/") for name in index.affected_by(changed)]
    except Exception:  # the index only helps; without it, the changed files are enough
        return []


def related_tests(root: Path, files: Iterable[str], tests: Iterable[str]) -> list[str]:
    """The test files that import one of `files`, by the name of its module."""
    stems = {Path(name).stem for name in files} - {"index", "__init__", "main"}
    if not stems:
        return []
    word = re.compile(
        r"^\s*(?:from\s+[\w.]*\b(?:%s)\b|import\s+[\w.]*\b(?:%s)\b|.*\b(?:require|from)\s*\(?\s*['\"][^'\"]*\b(?:%s)(?:\.\w+)?['\"])"
        % (("|".join(map(re.escape, stems)),) * 3),
        re.MULTILINE,
    )
    found = []
    for name in tests:
        try:
            text = (root / name).read_text("utf-8", "replace")
        except OSError:
            continue
        if word.search(text):
            found.append(name)
    return found


_PYTEST_RE = re.compile(r"(?:cd (?P<folder>[\w./-]+) && )?(?P<run>[^&|;<>]+ -m pytest(?: -q)?)")


def narrowed(command: str, tests: list[str]) -> str:
    """The test command for only these tests, where it is plain pytest. Otherwise the command as it is."""
    found = _PYTEST_RE.fullmatch(command.strip())
    if not found or not tests:
        return command
    folder = (found["folder"] or "").strip("/")
    inside = []
    for name in tests:
        if folder and not name.startswith(folder + "/"):
            return command
        name = name[len(folder) + 1 :] if folder else name
        if not re.fullmatch(r"[\w./-]+", name):
            return command
        inside.append(name)
    return f"{command.strip()} {' '.join(inside)}"


# ------------------------------------------------------------------ the copy


class CannotRun(Exception):
    """Why no mutant can be tried, as the end of "Mutation testing did not run: "."""


class Stopped(Exception):
    pass


def _is_installed(folder: Path) -> bool:
    """Whether a tool filled this folder with packages, which nobody changes and which is often large."""
    return folder.name in _PACKAGES or (folder / "pyvenv.cfg").is_file() or (folder / "conda-meta").is_dir()


def _folders_of(names: Iterable[str]) -> set[str]:
    return {parent.as_posix() for name in names for parent in PurePosixPath(name).parents}


def _walk(root: Path, needed: Collection[str]) -> Iterator[tuple[Path, list[str], list[str], list[str]]]:
    """Each folder of the project that is copied: its place, the folders and files in it, and what is only linked.

    `needed` are the folders with changed files, which count whatever their name is.
    """
    for folder, folders, files in os.walk(root, followlinks=False):
        here = Path(folder)
        go, installed = [], []
        for name in sorted(folders):
            place = here / name
            if _is_installed(place):
                installed.append(name)
            elif name in _NEVER_COPIED or place.is_symlink() or place.is_junction():
                continue
            elif name not in _LEFT_OUT or place.relative_to(root).as_posix() in needed:
                go.append(name)
        folders[:] = go
        # In a worktree `.git` is a file that leads to the real repository
        yield here, go, [name for name in files if name != ".git" and not is_sensitive_path(Path(name))], installed


def _full_names(*folders: Path) -> re.Pattern[bytes]:
    """Finds a folder by its full path, in all the ways that code writes one."""
    places = {place for folder in folders for place in (folder, folder.resolve())}
    names = {str(place) for place in places if len(place.parts) > 1}
    names |= {form for name in list(names) for form in (name.replace("\\", "/"), name.replace("\\", "\\\\"), quote(name))}
    flags = re.IGNORECASE if sys.platform in ("win32", "darwin") else 0
    return re.compile(b"(?:%s)(?![\\w-])" % b"|".join(re.escape(name.encode()) for name in sorted(names)), flags)


def _names_it(path: Path, full: re.Pattern[bytes]) -> bool:
    """Whether a text file names the real folder. What is no text cannot lead there."""
    with open(path, "rb") as file:
        start = file.read(8_192)
        if not start or b"\0" in start:
            return False
        with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as text:
            return full.search(text) is not None


def _refuse_full_names(root: Path, command: str) -> None:
    """The command and the search path of the project's programs must not lead to the real folder."""
    full = _full_names(root)
    if full.search(command.encode()):
        raise CannotRun("the test command names the project's folder by its full path.")
    for name in ("PYTHONPATH", "NODE_PATH"):
        if full.search(os.environ.get(name, "").encode()):
            raise CannotRun(f"{name} leads to the project's own folder.")


def copy_project(root: Path, copy: Path, needed: Collection[str] = (), stopped: Callable[[], bool] = lambda: False) -> None:
    """Copy the project into `copy`. What is installed is only linked to, and nothing is written in `root`."""
    from harnass.tools import walls  # the tools need this module

    # Without walls, only the names keep the tests away from the user's other files
    full, installed = _full_names(root) if walls.available() else _full_names(root, Path.home()), []
    files = size = 0
    copy.mkdir(parents=True, exist_ok=True)
    for here, folders, names, packages in _walk(root, needed):
        inside = copy / here.relative_to(root)
        installed += [(here / name, inside / name) for name in packages]
        for name in folders:
            (inside / name).mkdir()
        for name in names:
            if stopped():
                raise Stopped
            source, target = here / name, inside / name
            try:
                facts = source.stat()
            except OSError:
                continue
            files, size = files + 1, size + facts.st_size
            if files > _MAX_COPY_FILES or size > _MAX_COPY_BYTES:
                raise CannotRun("the project is too large to copy.")
            try:
                shutil.copyfile(source, target)
                os.chmod(target, stat.S_IMODE(facts.st_mode) | stat.S_IRUSR | stat.S_IWUSR)
                leads_back = _names_it(target, full)
            except OSError:
                continue
            if leads_back:
                raise CannotRun(f"{target.relative_to(copy).as_posix()} names a real folder of yours by its full path.")
    for source, target in installed:  # last, because a link to a package of the project leads into the copy
        if stopped():
            raise Stopped
        if source.name in _PACKAGES:
            _link_packages(source, target, root, copy)
        else:
            _refuse_editable(source, root)
            _link(source, target)


def _refuse_editable(environment: Path, root: Path) -> None:
    """A package that is installed "editable" is a line with the full path of its code."""
    full = _full_names(root)
    for site in (*environment.glob("lib/python*/site-packages"), environment / "Lib" / "site-packages"):
        for pattern in ("*.pth", "*.egg-link", "__editable__*.py"):
            for found in site.glob(pattern):
                with suppress(OSError):
                    if _names_it(found, full):
                        name = environment.relative_to(root).as_posix()
                        raise CannotRun(f"the project is installed in {name} by its full path, so the tests would load the original.")


def _link_packages(source: Path, target: Path, root: Path, copy: Path) -> None:
    """A folder of its own with a link to each package, so that tools can keep their notes in it.

    A package that is itself a part of the project, as in a workspace, comes from the copy.
    """
    target.mkdir()
    root = root.resolve()
    for entry in sorted(source.iterdir()):
        if entry.name in (".cache", ".vite", ".vite-temp", ".vitest"):
            continue
        place = entry.resolve()
        if entry.name.startswith("@") and not entry.is_symlink() and entry.is_dir():
            _link_packages(entry, target / entry.name, root, copy)
        elif place.is_dir():
            own = place.is_relative_to(root) and not _PACKAGES & set(place.relative_to(root).parts)
            _link(copy / place.relative_to(root) if own else place, target / entry.name)
        elif place.is_file():
            shutil.copyfile(place, target / entry.name)


def _link(source: Path, target: Path) -> None:
    try:
        try:
            os.symlink(source, target, target_is_directory=True)
        except OSError:  # Windows lets only some users make such links. Everyone may make a junction
            _junction(source, target)
    except OSError as error:
        raise CannotRun(f"the installed packages could not be linked into the copy ({error.strerror or error}).") from error


def _junction(source: Path, target: Path) -> None:
    if sys.platform != "win32":
        raise OSError("links are not allowed here")
    import _winapi

    _winapi.CreateJunction(str(source), str(target))


def remove(folder: Path) -> None:
    """Remove the temporary folder of a run. Links inside it are removed first, never what they lead to."""

    def writable(function: Callable[..., object], path: str, _: object) -> None:
        with suppress(OSError):
            if not os.path.islink(path) and not os.path.isjunction(path):
                os.chmod(path, stat.S_IWRITE)
            function(path)

    for here, folders, _ in os.walk(folder):
        for name in folders:
            place = os.path.join(here, name)
            with suppress(OSError):
                if os.path.islink(place) or os.path.isjunction(place):
                    os.unlink(place)
                else:
                    os.chmod(place, stat.S_IRWXU)  # a test can have taken the rights away
    shutil.rmtree(folder, onexc=writable)


def clear_old() -> None:
    """Remove what runs have left that ended with the app itself."""
    with suppress(OSError):
        for folder in Path(tempfile.gettempdir()).glob(f"{_TEMPORARY}*"):
            with suppress(OSError):
                if folder.is_dir() and not folder.is_symlink() and time.time() - folder.stat().st_mtime > _OLD_SECONDS:
                    remove(folder)


def _forget_bytecode(path: Path) -> None:
    """Python may keep the old file in `__pycache__` when the size and second are the same."""
    cache = path.parent / "__pycache__"
    if cache.is_dir():
        for found in cache.glob(f"{path.stem}.*.pyc"):
            try:
                found.unlink()
            except OSError:
                pass


def _write(copy: Path, name: str, text: str) -> None:
    path = copy / name
    if path.is_symlink() or not path.resolve().is_relative_to(copy.resolve()):
        raise PermissionError(f"{name} is not inside the copy")
    mark = b""
    with suppress(FileNotFoundError), open(path, "rb") as file:  # Notepad and PowerShell put a mark before the text
        mark = _MARK if file.read(3) == _MARK else b""
    path.write_bytes(mark + text.encode("utf-8"))
    if path.suffix == ".py":
        _forget_bytecode(path)


# ------------------------------------------------------------------ a run

TestRun = Callable[[Path, str, int, asyncio.Event], Awaitable["CheckResult"]]


def terminal_tests(runner: PtyTerminalRunner, session: SessionInfo) -> TestRun:
    """Run tests the way the app always does, with the terminal's rules, only in the copy and kept in by `mutation_runner`."""
    from harnass.engine import mutation_runner  # it needs the tools, which need the loop

    limit = 0

    async def run(folder: Path, command: str, timeout_s: int, cancel: asyncio.Event) -> CheckResult:
        nonlocal limit
        limit = limit or mutation_runner.memory_limit()
        own = mutation_runner.CopyRunner(runner, folder.parent, limit)
        return await own.check(session, folder, command, timeout_s, cancel)

    return run


@dataclass
class Report:
    """What a run found. `ran` False means that no mutant was tried, which says nothing about the tests."""

    ran: bool
    reason: str = ""  # why it did not run, or why it ended early
    killed: int = 0
    survived: list[Mutant] = field(default_factory=list)
    timed_out: int = 0
    too_big: int = 0  # they used too much memory
    could_not_run: int = 0
    not_reached: int = 0  # left out at a limit, or after Stop
    left_out: int = 0  # functions in which a mistake could do real harm
    not_loaded: list[str] = field(default_factory=list)  # files that no test loads from the copy
    tests: int = 0  # how many tests there are, where the test program says so
    stopped: bool = False
    seconds: float = 0.0

    @property
    def tried(self) -> int:
        return self.killed + len(self.survived) + self.timed_out + self.too_big + self.could_not_run

    @property
    def good(self) -> bool:
        return self.ran and not self.survived

    @property
    def for_user(self) -> str:
        if not self.ran:
            return f"Mutation testing did not run: {self.reason}"
        parts = [f"the tests caught {self.killed} of {self.tried} small mistakes"]
        if self.survived:
            which = "tests that were run" if self.tests != 1 else "test that was run"
            parts.append(f"{len(self.survived)} went unnoticed by the {f'{self.tests} ' if self.tests else ''}{which}")
        if self.timed_out:
            parts.append(f"{self.timed_out} made them hang")
        if self.too_big:
            parts.append(f"{self.too_big} made them use too much memory")
        if self.could_not_run:
            parts.append(f"{self.could_not_run} could not be tried")
        if self.not_reached:
            parts.append(f"{self.not_reached} not tried: {self.reason or 'the limit was reached'}")
        if self.not_loaded:
            parts.append(f"no test loads {', '.join(self.not_loaded[:3])}{' and more' if len(self.not_loaded) > 3 else ''}")
        if self.left_out:
            parts.append(f"{self.left_out} {'function' if self.left_out == 1 else 'functions'} left alone, where a mistake could do harm")
        return "Mutation testing: " + ", ".join(parts)

    @property
    def evidence(self) -> list[str]:
        """Short lines about the mutants that survived."""
        return [f"Not caught: {mutant}" for mutant in self.survived[:_MOST_EVIDENCE]]


class Progress(NamedTuple):
    done: int
    total: int


async def run(
    root: Path,
    changed: dict[str, set[int] | None],
    command: str,
    run_tests: TestRun,
    *,
    max_mutants: int,
    max_seconds: int,
    cancel: asyncio.Event | None = None,
    linked: Iterable[str] = (),
) -> AsyncIterator[Progress | Report]:
    """Try mutants of the changed files in a copy of the project. Yields how far it is, and last the report.

    `linked` are the files that use the changed ones. Their tests may notice a mistake too.
    """
    began = time.monotonic()
    cancel = cancel or asyncio.Event()
    if not command:
        yield Report(False, "no test command was found.")
        return
    gone = threading.Event()  # copying goes on in its thread for a moment when the run is cancelled
    beside: Path | None = None
    try:
        await asyncio.to_thread(_refuse_full_names, root, command)
        texts, choice = await asyncio.to_thread(_choose_in, root, changed, list(linked), max_mutants)
        if not choice.mutants:
            yield Report(False, _DO_HARM if choice.left_out else "the changed code has nothing that could be changed for a test.")
            return
        await asyncio.to_thread(clear_old)
        beside = Path(tempfile.mkdtemp(prefix=_TEMPORARY)).resolve()
        copy = beside / (root.name or "project")
        await asyncio.to_thread(_copy_into, root, copy, _folders_of(texts), gone, cancel)
        report = Report(True, left_out=choice.left_out)
        tests = [name for name in linked if is_test(name)]
        trial = _Trial(copy, texts, command, run_tests, began + max_seconds, cancel, tests)
        async with aclosing(trial.try_all(choice.mutants, report)) as steps:
            async for step in steps:
                yield step
        report.seconds = time.monotonic() - began
        yield report
    except Stopped:
        yield Report(False, "it was stopped.", stopped=True)
    except CannotRun as why:
        yield Report(False, str(why))
    except OSError as error:
        yield Report(False, f"the project could not be copied ({error.strerror or error}).")
    finally:
        gone.set()
        if beside is not None:
            remove(beside)  # here and at once, also when the run is cancelled half way


_DO_HARM = (
    "the changed functions work with files, programs, a database or the network, or others that do so decide by them. "
    "A mistake there could do real harm."
)


def _choose_in(root: Path, changed: dict[str, set[int] | None], linked: list[str], most: int) -> tuple[dict[str, str], Choice]:
    """The texts of the files that may get mutants, and the mutants."""
    ours = {name: lines for name, lines in changed.items() if can_mutate(name) and not is_test(name)}
    code: dict[str, Path] = {}
    for here, _, names, _ in _walk(root, _folders_of(ours)):
        inside = here.relative_to(root)
        code |= {(inside / name).as_posix(): here / name for name in names if can_mutate(name)}
    names = [name for name in ours if name in code][:_MAX_FILES]
    others = [n for n in dict.fromkeys(linked) if n in code and n not in ours and not is_test(n)]
    texts = _read_texts(root, names + others[: _MAX_FILES - len(names)])
    try:
        return texts, choose(texts, {name: ours[name] for name in names if name in texts}, most, code=read_code(code.items()))
    except TooMuchCode:
        raise CannotRun("the project is too large to see where a mistake could do harm.") from None


def _copy_into(root: Path, copy: Path, needed: set[str], gone: threading.Event, cancel: asyncio.Event) -> None:
    try:
        copy_project(root, copy, needed, lambda: gone.is_set() or cancel.is_set())
    finally:
        if gone.is_set():  # nobody waits any more
            remove(copy.parent)


@dataclass
class _Trial:
    """The copy, and how the tests run in it."""

    copy: Path
    texts: dict[str, str]
    command: str
    run_tests: TestRun
    deadline: float
    cancel: asyncio.Event
    linked_tests: list[str]
    each: int = 0  # how many seconds a mutant may take
    tests: list[str] = field(default_factory=list)

    async def try_all(self, mutants: list[Mutant], report: Report) -> AsyncIterator[Progress]:
        yield Progress(0, len(mutants))
        first = await self.run_tests(self.copy, self.command, _left(self.deadline, 600), self.cancel)
        if first.status != _PASSED:
            report.ran = False
            report.stopped = first.status == _STOPPED
            report.reason = _NOT_PASSED.get(first.status, _NOT_WITHOUT)
            if first.status == _TIMED_OUT and "memory" in first.note:
                report.reason = "the tests need more memory than they may use."
            return
        report.tests = first.passed
        self.each = max(_MIN_RUN_SECONDS, int(first.seconds * _SLOWER) + 5)
        self.tests = [n for n in await asyncio.to_thread(_test_files, self.copy) if n not in self.texts]
        for name in dict.fromkeys(m.file for m in mutants):  # with this in it, a file that is loaded fails every time
            result = await self.with_text(name, _cannot_pass(name, self.texts[name]))
            if result is None:
                self._end_early(report, mutants)
                return
            if result.status == _PASSED:
                report.not_loaded.append(name)
        mutants = [m for m in mutants if m.file not in report.not_loaded]
        if not mutants:
            report.ran, report.reason = False, _NOT_LOADED
            return
        for done, mutant in enumerate(mutants):
            result = await self.with_text(mutant.file, mutant.applied(self.texts[mutant.file]))
            if result is not None:
                _count(report, mutant, result)
                yield Progress(done + 1, len(mutants))
            if result is None or self.cancel.is_set():
                self._end_early(report, mutants[done + (result is not None) :])
                return

    def _end_early(self, report: Report, rest: list[Mutant]) -> None:
        report.stopped = self.cancel.is_set()
        report.reason = "it was stopped" if report.stopped else "the time limit was reached"
        report.not_reached = len(rest)
        if not report.tried:
            report.ran = False
            report.reason += "." if report.stopped else " before a mistake could be tried."

    async def with_text(self, name: str, text: str) -> CheckResult | None:
        """Run the tests with this text in one file: first those of the file, and if these pass, all of them.

        None when the time for the whole run is over, or after Stop.
        """
        near = await asyncio.to_thread(related_tests, self.copy, [name], self.tests)
        near = [test for test in self.tests if test in near or test in self.linked_tests]
        first = self.command if len(near) == len(self.tests) else narrowed(self.command, near)
        _write(self.copy, name, text)  # small files: at once, so that a cancel cannot come between
        try:
            for command in dict.fromkeys((first, self.command)):
                left = _left(self.deadline, self.each)
                if self.cancel.is_set() or left < min(self.each, _MIN_RUN_SECONDS):
                    return None
                result = await self.run_tests(self.copy, command, left, self.cancel)
                if result.status == _STOPPED or (result.too_slow and left < self.each):
                    return None  # cut off, which says nothing about the tests
                if result.status in (_FAILED, _TIMED_OUT):
                    break
            return result
        finally:
            _write(self.copy, name, self.texts[name])


def _cannot_pass(name: str, text: str) -> str:
    python = Path(name).suffix.lower() in PYTHON
    return f"{text}\n{'raise RuntimeError' if python else 'throw new Error'}('a deliberate mistake')\n"


# By `TestStatus`, whose values are these words
_PASSED, _FAILED, _STOPPED, _TIMED_OUT = "passed", "failed", "stopped", "timed_out"
_NOT_PASSED = {
    _STOPPED: "it was stopped.",
    _TIMED_OUT: "the tests did not end within the time limit.",
    "no_tests": "no tests were found.",
    "skipped": "all tests were skipped.",
    "could_not_start": "the tests could not start in a copy of the project.",
}
_NOT_WITHOUT = "the tests do not all pass in a copy of the project, with an empty home folder and no keys."
_NOT_LOADED = (
    "the tests do not load the copy. Either no test uses the changed code, or an installed package leads to the original."
)


def _count(report: Report, mutant: Mutant, result: CheckResult) -> None:
    status = result.status
    if status == _FAILED:
        report.killed += 1
    elif status == _PASSED:
        report.survived.append(mutant)
    elif status == _TIMED_OUT and not result.too_slow and "memory" in result.note:
        report.too_big += 1
    elif status == _TIMED_OUT:
        report.timed_out += 1
    elif status != _STOPPED:
        report.could_not_run += 1


def _left(deadline: float, most: int) -> int:
    return max(0, min(most, int(deadline - time.monotonic())))


def _read_texts(root: Path, names: list[str]) -> dict[str, str]:
    texts = {}
    for name in names:
        try:
            texts[name] = (root / name).read_bytes().decode("utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue
    return texts


def _test_files(root: Path) -> list[str]:
    from harnass.tools.written_files import walk

    found = []
    for entry in walk(root):
        name = Path(entry.path).relative_to(root).as_posix()
        if can_mutate(name) and is_test(name):
            found.append(name)
    return found
