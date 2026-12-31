"""Reads a file the model just changed, and names the mistakes that the change brought in.

Only reading: nothing of the project is run or imported, except its own ruff and tsc. What was
wrong before the change is not the model's fault, and any trouble of the check itself stays silent.
"""

from __future__ import annotations

import asyncio
import difflib
import importlib
import json
import os
import re
import shutil
import subprocess
import tomllib
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import yaml

#: Set by the evals to compare with and without
OFF_ENV = "HARNASS_NO_SYNTAX_CHECK"
NOTE_START = "The file is saved, but "
HINT_START = "The file is saved. "
_MAX_BYTES = 1024 * 1024
_MAX_PLACES = 2
_LINE_CHARS = 120
_RUFF_SECONDS = 5
_TSC_SECONDS = 10
_LSP_SECONDS = 3  # a server that starts now answers at the next edit
_SKIP_TSC: set[str] = set()  # sessions where tsc once took too long
_TSC_SEEN: dict[tuple[str, Path], tuple[str, Counter[str]]] = {}  # what it said about a text


class Problem(NamedTuple):
    line: int
    what: str  # said after "line N "
    text: str  # the line itself

    @property
    def key(self) -> str:
        return f"{self.what}\0{self.text}"


# suffix: (name for the model, module of the reader, function that gives the language)
_TREE = {
    **dict.fromkeys((".js", ".mjs", ".cjs", ".jsx"), ("JavaScript", "javascript", "language")),
    **dict.fromkeys((".ts", ".mts", ".cts"), ("TypeScript", "typescript", "language_typescript")),
    ".tsx": ("TypeScript", "typescript", "language_tsx"),
    ".c": ("C", "c", "language"),
    **dict.fromkeys((".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh"), ("C++", "cpp", "language")),
    ".m": ("Objective-C", "objc", "language"),
    ".cs": ("C#", "c_sharp", "language"),
    ".go": ("Go", "go", "language"),
    ".rs": ("Rust", "rust", "language"),
    ".java": ("Java", "java", "language"),
    **dict.fromkeys((".kt", ".kts"), ("Kotlin", "kotlin", "language")),
    ".swift": ("Swift", "swift", "language"),
    ".rb": ("Ruby", "ruby", "language"),
    ".php": ("PHP", "php", "language_php"),
    ".lua": ("Lua", "lua", "language"),
    **dict.fromkeys((".sh", ".bash"), ("Bash", "bash", "language")),
    ".scala": ("Scala", "scala", "language"),
    **dict.fromkeys((".ex", ".exs"), ("Elixir", "elixir", "language")),
    ".jl": ("Julia", "julia", "language"),
    **dict.fromkeys((".f90", ".f95", ".f03"), ("Fortran", "fortran", "language")),
    ".ps1": ("PowerShell", "powershell", "language"),
    **dict.fromkeys((".v", ".sv"), ("Verilog", "verilog", "language")),
    ".zig": ("Zig", "zig", "language"),
}
# Macros, or a weak reader, make good code look wrong here. So only a first mistake in an old file counts
_UNSURE = {"C", "C++", "Objective-C", "Kotlin", "PowerShell", "Verilog", "Fortran"}


def note_for(path: Path, root: Path, old: str | None, new: str, session_id: str = "") -> str:
    """Return what to tell the model about `path`, now `new`, after it was `old`. Often nothing."""
    if os.environ.get(OFF_ENV):
        return ""
    try:
        if len(new) > _MAX_BYTES or "\0" in new or (old is not None and (len(old) > _MAX_BYTES or "\0" in old)):
            return ""
        found = _syntax(path, old, new)
        if found is None:  # the syntax is fine, so the project's own tools may look
            found = _by_tools(path, root, old, new, session_id)
        return _say(found)
    except Exception:  # the check must never get in the way of the work
        return ""


async def lsp_note(path: Path, root: Path, config: object, old: str | None, new: str) -> str:
    """What an installed language server finds that the syntax cannot show: a name that exists nowhere, a call
    with the wrong number of arguments. Only on the lines that just changed. Nothing without such a server.

    It can be wrong, about names that are made at run time or a file that comes next, so this is only a hint."""
    if os.environ.get(OFF_ENV) or len(new) > _MAX_BYTES:
        return ""
    try:
        from harnass.tools import lsp  # here, because the tools import this module

        manager = lsp.get_lsp(root, config)
        if manager is None or not manager.handles(path):
            return ""
        found = [d for d in await manager.diagnostics([path], wait_s=_LSP_SECONDS) if lsp.is_semantic(d)]
        if not found:
            return ""
        # In a thread, because a long file takes seconds, and the whole app would stand still
        changed = None if old is None else await asyncio.to_thread(_changed_lines, old, new)
        lines = new.splitlines()
        problems = [
            Problem(d.line, f"({d.source}: {d.message.splitlines()[0][:_LINE_CHARS]})", _line_of(lines, d.line))
            for d in sorted(found, key=lambda d: d.line)
            if changed is None or d.line in changed
        ][:_MAX_PLACES]
        if not problems:
            return ""
        first, *rest = problems
        more = f", and line {rest[0].line} too {rest[0].what}" if rest else ""
        shown = "\n".join(f"{p.line}: {p.text}" for p in problems)
        return f"{HINT_START}Line {first.line} may have a mistake {first.what}{more}. Check it, and leave it if it is right.\n{shown}"
    except Exception:  # the check must never get in the way of the work
        return ""


def first_mistake(path: Path, text: str) -> str:
    """Name the first mistake in the syntax of a whole file, without asking the tools of the project."""
    try:
        found = _syntax(path, None, text) if len(text) <= _MAX_BYTES and "\0" not in text else None
    except Exception:  # the check must never get in the way of the work
        return ""
    return f"line {found[0].line} {found[0].what} ({found[0].text})" if found else ""


def _say(found: list[Problem] | None) -> str:
    if not found:
        return ""
    first, rest = found[0], found[1:_MAX_PLACES]
    more = f" Line {rest[0].line} {rest[0].what} too." if rest and rest[0].what != first.what else ""
    if rest and not more:
        more = f" So is line {rest[0].line}." if first.what.startswith("is ") else f" Line {rest[0].line} too."
    lines = "\n".join(f"{p.line}: {p.text}" for p in found[:_MAX_PLACES])
    return f"{NOTE_START}line {first.line} {first.what}.{more} Repair it now.\n{lines}"


def _line_of(lines: list[str], number: int) -> str:
    return lines[number - 1].strip()[:_LINE_CHARS] if 0 < number <= len(lines) else ""


# ------------------------------------------------------------------------- the syntax


def _syntax(path: Path, old: str | None, new: str) -> list[Problem] | None:
    """New syntax mistakes, or None if the new file has none at all."""
    suffix = path.suffix.lower()
    if suffix in (".py", ".pyi", ".json", ".toml", ".yaml", ".yml"):
        problem = _first_error(suffix, new)
        if problem is None:
            return None
        # Only the first mistake is known, so a file that was broken before is left alone
        return [] if old is not None and _first_error(suffix, old) else [problem]
    if suffix not in _TREE:
        return None
    name, module, function = _TREE[suffix]
    now = _nodes(module, function, name, new)
    if not now:
        return None
    if name in _UNSURE and old is None:
        return []
    before = _nodes(module, function, name, old) if old is not None else []
    if len(now) <= len(before) or (name in _UNSURE and before):
        return []
    seen = Counter(p.text for p in before)
    new_ones = []
    for problem in now:
        if seen[problem.text]:
            seen[problem.text] -= 1
        else:
            new_ones.append(problem)
    return new_ones


def _first_error(suffix: str, text: str) -> Problem | None:
    lines = text.splitlines()
    try:
        if suffix in (".py", ".pyi"):
            name = "Python"
            compile(text, "<file>", "exec", dont_inherit=True)
        elif suffix == ".json":
            name = "JSON"
            json.loads(text.removeprefix("\ufeff"))
        elif suffix == ".toml":
            name = "TOML"
            tomllib.loads(text)
        else:
            name = "YAML"
            list(yaml.compose_all(text, Loader=yaml.SafeLoader))
        return None
    except SyntaxError as exc:
        number, message = exc.lineno or 1, exc.msg
    except json.JSONDecodeError as exc:
        number, message = exc.lineno, exc.msg
    except tomllib.TOMLDecodeError as exc:
        at = re.search(r"\(at line (\d+)", str(exc))
        number, message = int(at[1]) if at else len(lines), str(exc).split(" (at ")[0]
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        number, message = mark.line + 1 if mark else 1, exc.problem or "cannot be read"
    number = min(number, max(1, len(lines)))
    return Problem(number, f"is not valid {name}: {message}", _line_of(lines, number))


def _nodes(module: str, function: str, name: str, text: str) -> list[Problem]:
    """The places a tree-sitter reader could not make sense of, in order."""
    from tree_sitter import Language, Parser

    language = getattr(importlib.import_module(f"tree_sitter_{module}"), function)()
    data = text.encode("utf-8", "replace")
    root = Parser(Language(language)).parse(data).root_node
    lines = text.split("\n")
    return [_problem(node, name, lines) for node in _broken(root)]


def _broken(node) -> Iterator:
    stack = [node]
    while stack:
        node = stack.pop()
        if node.is_error or node.is_missing:
            yield node
        elif node.has_error:
            stack.extend(reversed(node.children))


def _problem(node, name: str, lines: list[str]) -> Problem:
    number = node.start_point[0] + 1
    missing = f": `{node.type}` is missing" if node.is_missing else ""
    return Problem(number, f"is not valid {name}{missing}", _line_of(lines, number))


# ------------------------------------------------------------------- the project's tools


def _by_tools(path: Path, root: Path, old: str | None, new: str, session_id: str) -> list[Problem]:
    suffix = path.suffix.lower()
    if suffix in (".py", ".pyi"):
        found = _by_ruff(path, root, old, new)
        fmt = _by_python_format(path, root, old, new)
        return [*found, *fmt]
    if suffix in (".ts", ".tsx"):
        found = _by_tsc(path, root, old, new, session_id)
        lint = _by_eslint(path, root, old, new)
        return [*found, *lint]
    if suffix in (".js", ".jsx", ".mjs", ".cjs"):
        return _by_eslint(path, root, old, new)
    if suffix == ".go":
        return _by_gofmt(path, root, old, new)
    return []


def _own_tool(path: Path, root: Path, *places: str) -> tuple[Path, Path] | None:
    """The tool in the folder of the file or one above it, inside the project."""
    for folder in path.parents:
        for place in places:
            if (folder / place).is_file():
                return folder / place, folder
        if folder == root:
            break
    return None


def _run(command: list[str], cwd: Path, seconds: float, stdin: str | None = None) -> str:
    keep = ("PATH", "HOME", "LANG", "SYSTEMROOT", "TMPDIR", "TEMP", "USERPROFILE")
    done = subprocess.run(
        command,
        cwd=cwd,
        # Not as text: on Windows every line would get another ending, and `gofmt` minds that
        input=None if stdin is None else stdin.replace("\r\n", "\n").encode(),
        capture_output=True,
        timeout=seconds,
        env={k: os.environ[k] for k in keep if k in os.environ},
        stdin=None if stdin is not None else subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return done.stdout.decode("utf-8", "replace").replace("\r\n", "\n")[:100_000]


def _by_ruff(path: Path, root: Path, old: str | None, new: str) -> list[Problem]:
    tool = _own_tool(path, root, ".venv/bin/ruff", ".venv/Scripts/ruff.exe")
    if tool is None:
        return []

    def look(text: str) -> list[Problem]:
        command = [str(tool[0]), "check", "--select", "E9,F63,F7,F82", "--no-fix", "--no-cache"]
        command += ["--output-format", "concise", "--stdin-filename", str(path), "-"]
        lines = text.splitlines()
        found = re.finditer(r"^.*?:(\d+):\d+: (\S+) (.*)$", _run(command, tool[1], _RUFF_SECONDS, text), re.M)
        return [
            Problem(int(m[1]), f"has a mistake (ruff {m[2]}: {m[3]})", _line_of(lines, int(m[1])))
            for m in found
        ]

    now = look(new)
    before = Counter(p.key for p in look(old)) if now and old is not None else Counter()
    return _only_new(now, before)


def _only_new(now: list[Problem], before: Counter[str]) -> list[Problem]:
    found = []
    for problem in now:
        if before[problem.key]:
            before[problem.key] -= 1
        else:
            found.append(problem)
    return found


def _by_python_format(path: Path, root: Path, old: str | None, new: str) -> list[Problem]:
    """Flag newly unformatted Python files when ruff or black is installed in the project venv."""
    if old is not None and old.rstrip() == new.rstrip():
        return []
    ruff = _own_tool(path, root, ".venv/bin/ruff", ".venv/Scripts/ruff.exe")
    black = _own_tool(path, root, ".venv/bin/black", ".venv/Scripts/black.exe")
    if ruff is not None:
        cmd = [str(ruff[0]), "format", "--check", "--stdin-filename", str(path), "-"]
        cwd = ruff[1]
        tool_name = "ruff format"
    elif black is not None:
        cmd = [str(black[0]), "--check", "-q", "-"]
        cwd = black[1]
        tool_name = "black"
    else:
        return []

    def needs_format(text: str) -> bool:
        try:
            keep = ("PATH", "HOME", "LANG", "SYSTEMROOT", "TMPDIR", "TEMP", "USERPROFILE")
            done = subprocess.run(
                cmd,
                cwd=cwd,
                input=text.replace("\r\n", "\n").encode(),
                capture_output=True,
                timeout=_RUFF_SECONDS,
                env={k: os.environ[k] for k in keep if k in os.environ},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return done.returncode == 1
        except (OSError, subprocess.SubprocessError):
            return False

    if not needs_format(new):
        return []
    if old is not None and needs_format(old):
        return []
    return [Problem(1, f"differs from `{tool_name}` formatting", "")]


def _has_eslint_config(folder: Path) -> bool:
    names = (
        "eslint.config.js",
        "eslint.config.mjs",
        "eslint.config.cjs",
        "eslint.config.ts",
        ".eslintrc",
        ".eslintrc.js",
        ".eslintrc.cjs",
        ".eslintrc.json",
        ".eslintrc.yml",
        ".eslintrc.yaml",
    )
    return any((folder / name).is_file() for name in names)


def _by_eslint(path: Path, root: Path, old: str | None, new: str) -> list[Problem]:
    tool = _own_tool(path, root, "node_modules/.bin/eslint.cmd", "node_modules/.bin/eslint")
    if tool is None or not _has_eslint_config(tool[1]):
        return []

    def look(text: str) -> list[Problem]:
        command = [str(tool[0]), "--stdin", "--stdin-filename", str(path), "-f", "json"]
        try:
            out = _run(command, tool[1], _RUFF_SECONDS, text)
            data = json.loads(out)
        except (OSError, subprocess.SubprocessError, ValueError):
            return []
        if not isinstance(data, list) or not data:
            return []
        lines = text.splitlines()
        problems: list[Problem] = []
        for msg in data[0].get("messages", []):
            if not isinstance(msg, dict) or msg.get("severity", 0) < 2:
                continue
            line_no = int(msg.get("line") or 1)
            rule = msg.get("ruleId") or "error"
            detail = str(msg.get("message") or "").strip()
            problems.append(
                Problem(line_no, f"has a mistake (eslint {rule}: {detail})", _line_of(lines, line_no))
            )
        return problems

    now = look(new)
    before = Counter(p.key for p in look(old)) if now and old is not None else Counter()
    return _only_new(now, before)


def _by_gofmt(path: Path, root: Path, old: str | None, new: str) -> list[Problem]:
    if old is not None and old.rstrip() == new.rstrip():
        return []
    gofmt = shutil.which("gofmt")
    if not gofmt:
        return []

    def differs(text: str) -> bool:
        try:
            out = _run([gofmt, "-d"], root, _RUFF_SECONDS, text)
            return bool(out.strip())
        except (OSError, subprocess.SubprocessError):
            return False

    if not differs(new):
        return []
    if old is not None and differs(old):
        return []
    return [Problem(1, "differs from `gofmt` formatting", "")]


def _by_tsc(path: Path, root: Path, old: str | None, new: str, session_id: str) -> list[Problem]:
    """tsc reads the whole project from disk, so what it said before is kept from the last edit."""
    tool = (
        None
        if session_id in _SKIP_TSC
        else _own_tool(path, root, "node_modules/.bin/tsc.cmd", "node_modules/.bin/tsc")
    )
    if tool is None or not (tool[1] / "tsconfig.json").is_file():
        return []
    command = [str(tool[0]), "--noEmit", "--pretty", "false", "--incremental", "false", "-p", "tsconfig.json"]
    try:
        output = _run(command, tool[1], _TSC_SECONDS)
    except subprocess.TimeoutExpired:
        _SKIP_TSC.add(session_id)
        return []
    lines = new.splitlines()
    now = [
        Problem(int(m[2]), f"has a mistake (tsc {m[3]})", _line_of(lines, int(m[2])))
        for m in re.finditer(r"^(.+?)\((\d+),\d+\): error (TS\d+: .*)$", output, re.M)
        if (tool[1] / m[1]).resolve() == path
    ]
    seen = _TSC_SEEN.get((session_id, path))
    _TSC_SEEN[(session_id, path)] = (new, Counter(p.key for p in now))
    if old is None:
        return now
    if seen and seen[0] == old:
        return _only_new(now, Counter(seen[1]))
    changed = _changed_lines(old, new)  # no look at the old file: only what was just written counts
    return [p for p in now if p.line in changed]


def _changed_lines(old: str, new: str) -> set[int]:
    matcher = difflib.SequenceMatcher(None, old.splitlines(), new.splitlines(), autojunk=False)
    return {n for tag, _, _, start, end in matcher.get_opcodes() if tag != "equal" for n in range(start + 1, end + 1)}
