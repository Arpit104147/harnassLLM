"""Mutation testing: small, deliberate mistakes in the changed code, to see whether the tests notice them.

A mistake that no test notices ("a mutant that survives") shows a place that the tests do not really check.
Everything runs in a copy of the project in a temporary folder, so the user's files are only ever read, also
when the run is stopped or fails. One test process at a time, with limits on the number of mutants and on time.
No model is asked anything.
"""

from __future__ import annotations

import ast
import asyncio
import difflib
import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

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
_LEFT_OUT = frozenset(
    {".git", ".hg", ".svn", ".harness", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox",
     "graphify-out", "coverage", ".next", ".turbo", ".parcel-cache", ".cache", "target"}
)  # fmt: skip
# Folders that the copy only links to: what is installed, which nobody changes and which is often large
_LINKED = frozenset({"node_modules", "bower_components", ".venv", "venv", "env", ".env"})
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
    rank: int = 0  # 0 in changed code, 1 elsewhere in a changed file, 2 in a file linked to it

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

_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")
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


class _Places:
    """Turns the line and byte column of the syntax tree into a place in the text."""

    def __init__(self, text: str) -> None:
        self.lines = _LINE_RE.findall(text)
        self.starts = [0]
        for line in self.lines:
            self.starts.append(self.starts[-1] + len(line))

    def at(self, line: int, column: int) -> int:
        text = self.lines[line - 1] if 0 < line <= len(self.lines) else ""
        return self.starts[line - 1] + len(text.encode("utf-8")[:column].decode("utf-8", "replace"))

    def of(self, node: ast.AST) -> tuple[int, int]:
        return self.at(node.lineno, node.col_offset), self.at(node.end_lineno or node.lineno, node.end_col_offset or 0)  # type: ignore[attr-defined]


def python_mutants(name: str, text: str, lines: set[int] | None = None) -> list[Mutant]:
    """Every mutant of the functions of a Python file. In functions that touch `lines` they rank first."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    places = _Places(text)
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


def _python_node(name: str, text: str, places: _Places, node: ast.AST, rank: int) -> Iterable[Mutant]:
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


def _operator(text: str, places: _Places, left: ast.AST, right: ast.AST, pattern: str) -> tuple[int, int] | None:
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

    def make(kind: str, start: int, end: int, new: str) -> Mutant:
        line = line_of(start)
        near = lines is None or any(abs(line - n) <= _NEAR for n in lines)
        return Mutant(name, line, kind, start, end, text[start:end], new, 0 if near else 1)

    found: list[Mutant] = []
    for match in _JS_OP_RE.finditer(code):
        op = match[1]
        found.append(make("comparison", match.start(1), match.end(1), _JS_COMPARE[op]))
        if op in _JS_BOUNDARY:
            found.append(make("boundary", match.start(1), match.end(1), _JS_BOUNDARY[op]))
    for match in _JS_NUMBER_RE.finditer(code):
        group = 1 if match[1] else 2
        found.append(make("boundary", match.start(group), match.end(group), str(int(match[group]) + 1)))
    for match in _JS_MATH_RE.finditer(code):
        found.append(make("arithmetic", match.start(1), match.end(1), _JS_ARITHMETIC[match[1]]))
    for match in _JS_CONDITION_RE.finditer(code):
        close = _closing(code, match.end() - 1)
        if close and code[match.end() : close].strip():
            found.append(make("condition", match.end(), close, f"!({text[match.end() : close]})"))
    for match in _JS_RETURN_RE.finditer(code):
        if mutant := _js_return(text, code, match.end(), make):
            found.append(mutant)
    for match in _JS_CALL_RE.finditer(code):
        if mutant := _js_call(text, code, match, make):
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


def choose(texts: dict[str, str], lines: dict[str, set[int] | None], most: int, *, linked: Iterable[str] = ()) -> list[Mutant]:
    """The mutants to try, at most `most`: changed code first, and each kind of mistake in turn."""
    linked = set(linked)
    every: list[Mutant] = []
    for name, text in texts.items():
        found = mutants_of(name, text, lines.get(name))
        if name in linked and name not in lines:
            found = [m._replace(rank=2) for m in found]
        every += found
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
        from harnass.engine.retrieval import CodeIndex  # type: ignore[import-not-found]
    except ImportError:
        return []
    try:
        index = CodeIndex(root, config)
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


class TooLarge(Exception):
    pass


def copy_project(root: Path) -> Path:
    """Copy the project into a new temporary folder. What is installed is only linked to, and nothing is written in `root`."""
    target = Path(tempfile.mkdtemp(prefix="harnass-mutation-"))
    files = size = 0
    try:
        for folder, folders, names in os.walk(root, followlinks=False):
            here = Path(folder)
            inside = target / here.relative_to(root)
            keep = []
            for name in folders:
                source = here / name
                if name in _LINKED:
                    try:
                        os.symlink(source, inside / name, target_is_directory=True)
                    except OSError:  # Windows without the right to link: the tests may not find what they need
                        pass
                elif name not in _LEFT_OUT and not source.is_symlink():
                    (inside / name).mkdir()
                    keep.append(name)
            folders[:] = keep
            for name in names:
                source = here / name
                try:
                    size += source.stat().st_size
                except OSError:
                    continue
                files += 1
                if files > _MAX_COPY_FILES or size > _MAX_COPY_BYTES:
                    raise TooLarge
                try:
                    shutil.copyfile(source, inside / name)
                    shutil.copymode(source, inside / name)
                except OSError:
                    continue
    except BaseException:
        remove(target)
        raise
    return target


def remove(folder: Path) -> None:
    """Remove the copy. Links inside it are removed, never what they lead to."""

    def writable(function: Callable[..., object], path: str, _: object) -> None:
        try:
            os.chmod(path, stat.S_IWRITE)
            function(path)
        except OSError:
            pass

    shutil.rmtree(folder, onexc=writable)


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
    path.write_bytes(text.encode("utf-8"))
    if path.suffix == ".py":
        _forget_bytecode(path)


# ------------------------------------------------------------------ a run

TestRun = Callable[[Path, str, int, asyncio.Event], Awaitable["CheckResult"]]


def terminal_tests(runner: PtyTerminalRunner, session: SessionInfo) -> TestRun:
    """Run tests the way the app always does, with the terminal's rules, only in the copy."""

    async def run(folder: Path, command: str, timeout_s: int, cancel: asyncio.Event) -> CheckResult:
        from harnass.engine.checks import run_check  # it needs the tools, which need the loop

        there = session.model_copy(update={"workspace_root": str(folder)})
        return await run_check(runner, there, command, timeout_s=timeout_s, cancel_event=cancel)

    return run


@dataclass
class Report:
    """What a run found. `ran` False means that no mutant was tried, which says nothing about the tests."""

    ran: bool
    reason: str = ""  # why it did not run, or why it ended early
    killed: int = 0
    survived: list[Mutant] = field(default_factory=list)
    timed_out: int = 0
    could_not_run: int = 0
    not_reached: int = 0  # left out at a limit, or after Stop
    stopped: bool = False
    seconds: float = 0.0

    @property
    def tried(self) -> int:
        return self.killed + len(self.survived) + self.timed_out + self.could_not_run

    @property
    def good(self) -> bool:
        return self.ran and not self.survived

    @property
    def for_user(self) -> str:
        if not self.ran:
            return f"Mutation testing did not run: {self.reason}"
        parts = [f"the tests caught {self.killed} of {self.tried} small mistakes"]
        if self.survived:
            parts.append(f"{len(self.survived)} went unnoticed")
        if self.timed_out:
            parts.append(f"{self.timed_out} made them hang")
        if self.could_not_run:
            parts.append(f"{self.could_not_run} could not be tried")
        if self.not_reached:
            parts.append(f"{self.not_reached} not tried: {self.reason or 'the limit was reached'}")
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
    """Try mutants of the changed files in a copy of the project. Yields how far it is, and last the report."""
    began = time.monotonic()
    cancel = cancel or asyncio.Event()
    deadline = began + max_seconds
    names = [n for n in changed if can_mutate(n) and not is_test(n)][:_MAX_FILES]
    others = [n for n in dict.fromkeys(linked) if can_mutate(n) and not is_test(n) and n not in changed]
    names += others[: max(0, _MAX_FILES - len(names))]
    texts = await asyncio.to_thread(_read_texts, root, names)
    mutants = await asyncio.to_thread(choose, texts, changed, max_mutants, linked=others)
    if not command:
        yield Report(False, "no test command was found.")
        return
    if not mutants:
        yield Report(False, "the changed code has nothing that could be changed for a test.")
        return
    try:
        copy = await asyncio.to_thread(copy_project, root)
    except TooLarge:
        yield Report(False, "the project is too large to copy.")
        return
    except OSError as error:
        yield Report(False, f"the project could not be copied ({error.strerror or error}).")
        return
    try:
        report = Report(True)
        async for step in _try_all(copy, texts, mutants, command, run_tests, deadline, cancel, report):
            yield step
        report.seconds = time.monotonic() - began
        yield report
    finally:
        remove(copy)  # here and at once, also when the run is cancelled half way


async def _try_all(
    copy: Path,
    texts: dict[str, str],
    mutants: list[Mutant],
    command: str,
    run_tests: TestRun,
    deadline: float,
    cancel: asyncio.Event,
    report: Report,
) -> AsyncIterator[Progress]:
    yield Progress(0, len(mutants))
    first = await run_tests(copy, command, _left(deadline, 600), cancel)
    if first.status != _PASSED:
        report.ran = False
        report.stopped = first.status == _STOPPED
        report.reason = _NOT_PASSED.get(first.status, "the tests do not all pass without a mistake in the code.")
        return
    each = max(_MIN_RUN_SECONDS, int(first.seconds * _SLOWER) + 5)
    tests = [n for n in await asyncio.to_thread(_test_files, copy) if n not in texts]
    for done, mutant in enumerate(mutants):
        left = _left(deadline, each)
        if cancel.is_set() or left < min(each, _MIN_RUN_SECONDS):
            report.stopped = cancel.is_set()
            report.not_reached = len(mutants) - done
            report.reason = "it was stopped" if report.stopped else "the time limit was reached"
            return
        near = await asyncio.to_thread(related_tests, copy, [mutant.file], tests)
        original = texts[mutant.file]
        _write(copy, mutant.file, mutant.applied(original))  # small files: at once, so that a cancel cannot come between
        try:
            result = await run_tests(copy, narrowed(command, near), left, cancel)
        finally:
            _write(copy, mutant.file, original)
        _count(report, mutant, result)
        if result.status == _STOPPED or cancel.is_set():
            report.stopped = True
            report.not_reached = len(mutants) - done - (0 if result.status == _STOPPED else 1)
            report.reason = "it was stopped"
            return
        yield Progress(done + 1, len(mutants))


# By `TestStatus`, whose values are these words
_PASSED, _FAILED, _STOPPED, _TIMED_OUT = "passed", "failed", "stopped", "timed_out"
_NOT_PASSED = {
    _STOPPED: "it was stopped.",
    _TIMED_OUT: "the tests did not end within the time limit.",
    "no_tests": "no tests were found.",
    "skipped": "all tests were skipped.",
    "could_not_start": "the tests could not start in a copy of the project.",
}


def _count(report: Report, mutant: Mutant, result: CheckResult) -> None:
    status = result.status
    if status == _FAILED:
        report.killed += 1
    elif status == _PASSED:
        report.survived.append(mutant)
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
            texts[name] = (root / name).read_bytes().decode("utf-8")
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
