"""Zero-LLM deterministic code-craft nudges emitted as soft post-edit advisories.

Only checks newly written or rewritten lines (never pre-existing debt) and returns at most two
concise hints so laptop context stays compact. Disabled when `HARNASS_NO_CRAFT_CHECK` is set.
"""

from __future__ import annotations

import ast
import difflib
import os
import re
from collections import Counter
from pathlib import Path


OFF_ENV = "HARNASS_NO_CRAFT_CHECK"
MAX_NOTES = 2
MAX_FUNC_LINES = 80
MAX_NESTING = 5
MIN_DUP_LINES = 6
MAX_LINE = 200

CODE_SUFFIXES = frozenset(
    {
        ".py",
        ".pyi",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".c",
        ".cc",
        ".cpp",
        ".cs",
        ".rb",
        ".php",
        ".swift",
        ".scala",
    }
)

_TODO_RE = re.compile(r"\b(?:TODO|FIXME|XXX)\b")
_BARE_EXCEPT_RE = re.compile(r"^\s*except\s*:\s*(?:#.*)?$")
_CONTROL_HEAD_RE = re.compile(
    r"^\s*(?:if|elif|else|for|while|try|except|with|switch|case|catch|match)\b"
)
_JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\s+([A-Za-z_]\w*)|"
    r"(?:const|let|var)\s+([A-Za-z_]\w*)\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>|"
    r"func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\(|"
    r"(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)\s*[(<])"
)
_NOT_IMPL_RE = re.compile(r"\braise\s+NotImplementedError\b")


def _added_line_numbers(old: str | None, new: str) -> set[int]:
    """Return 1-indexed line numbers in `new` that were added or replaced."""
    new_lines = new.splitlines()
    if old is None:
        return set(range(1, len(new_lines) + 1))
    matcher = difflib.SequenceMatcher(None, old.splitlines(), new_lines, autojunk=False)
    return {
        n
        for tag, _, _, start, end in matcher.get_opcodes()
        if tag != "equal"
        for n in range(start + 1, end + 1)
    }


def _check_python_ast(text: str, added: set[int]) -> list[str]:
    notes: list[str] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return notes

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = node.lineno
            end = getattr(node, "end_lineno", start) or start
            if not any(ln in added for ln in range(start, end + 1)):
                continue
            body_lines = text.splitlines()[start - 1 : end]
            non_blank = sum(1 for ln in body_lines if ln.strip() and not ln.lstrip().startswith("#"))
            if non_blank > MAX_FUNC_LINES:
                notes.append(
                    f"function `{node.name}` (line {start}) is {non_blank} non-blank lines; "
                    "consider splitting it into smaller helpers"
                )
            # Detect stub-only bodies unless marked abstract
            decorators = {ast.unparse(d) for d in node.decorator_list} if node.decorator_list else set()
            is_abstract = any("abstractmethod" in d or "overload" in d for d in decorators)
            if not is_abstract and len(node.body) == 1:
                only = node.body[0]
                if isinstance(only, ast.Pass):
                    notes.append(f"function `{node.name}` (line {start}) only contains `pass` (unfinished stub?)")
                elif (
                    isinstance(only, ast.Raise)
                    and only.exc is not None
                    and "NotImplementedError" in ast.unparse(only.exc)
                ):
                    notes.append(
                        f"function `{node.name}` (line {start}) raises `NotImplementedError` (unfinished stub?)"
                    )
        elif isinstance(node, ast.ExceptHandler) and node.type is None and node.lineno in added:
            has_raise_or_log = any(
                isinstance(sub, ast.Raise)
                or (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr in ("error", "warning", "exception", "debug", "info")
                )
                for sub in ast.walk(node)
            )
            if not has_raise_or_log:
                notes.append(
                    f"bare `except:` on line {node.lineno} silently catches everything; "
                    "catch a specific exception or log/re-raise"
                )
    return notes


def _check_brace_functions(lines: list[str], added: set[int]) -> list[str]:
    notes: list[str] = []
    i = 0
    while i < len(lines):
        match = _JS_FUNC_RE.match(lines[i])
        if not match or "{" not in lines[i]:
            i += 1
            continue
        name = next((g for g in match.groups() if g), "anonymous")
        start = i + 1
        depth = 0
        end = i
        for j in range(i, len(lines)):
            depth += lines[j].count("{") - lines[j].count("}")
            end = j
            if depth <= 0 and j >= i:
                break
        if any(ln in added for ln in range(start, end + 2)):
            non_blank = sum(
                1 for ln in lines[i : end + 1] if ln.strip() and not ln.lstrip().startswith("//")
            )
            if non_blank > MAX_FUNC_LINES:
                notes.append(
                    f"function `{name}` (line {start}) is {non_blank} non-blank lines; "
                    "consider splitting it into smaller helpers"
                )
        i = max(i + 1, end + 1)
    return notes


def _check_nesting(lines: list[str], added: set[int], is_python: bool) -> str | None:
    if is_python:
        for ln in sorted(added):
            if ln > len(lines):
                continue
            raw = lines[ln - 1]
            if not _CONTROL_HEAD_RE.match(raw):
                continue
            indent = len(raw) - len(raw.lstrip(" "))
            if indent >= (MAX_NESTING - 1) * 4:
                return f"deep nesting around line {ln}; consider early returns or extracting a helper"
        return None

    depth = 0
    for idx, raw in enumerate(lines, 1):
        stripped = raw.strip()
        if idx in added and _CONTROL_HEAD_RE.match(raw) and depth >= MAX_NESTING:
            return f"deep nesting around line {idx}; consider early returns or extracting a helper"
        if not stripped.startswith("//"):
            depth += stripped.count("{") - stripped.count("}")
            depth = max(0, depth)
    return None


def _check_duplicates(lines: list[str], added: set[int]) -> str | None:
    added_norm = [
        (idx, lines[idx - 1].strip())
        for idx in sorted(added)
        if 1 <= idx <= len(lines)
        and len(lines[idx - 1].strip()) >= 12
        and not lines[idx - 1].strip().startswith(("#", "//", "import ", "from ", "return ", "}", "{", ")"))
    ]
    if len(added_norm) < MIN_DUP_LINES * 2:
        return None
    windows: Counter[tuple[str, ...]] = Counter()
    first_seen: dict[tuple[str, ...], int] = {}
    for pos in range(len(added_norm) - MIN_DUP_LINES + 1):
        seq = added_norm[pos : pos + MIN_DUP_LINES]
        # Require contiguous lines
        if seq[-1][0] - seq[0][0] != MIN_DUP_LINES - 1:
            continue
        key = tuple(item[1] for item in seq)
        windows[key] += 1
        first_seen.setdefault(key, seq[0][0])
        if windows[key] >= 2 and seq[0][0] >= first_seen[key] + MIN_DUP_LINES:
            return (
                f"duplicate {MIN_DUP_LINES}+ line block added near lines {first_seen[key]} and {seq[0][0]}; "
                "consider reusing a helper"
            )
    return None


def long_lines(path: Path, old: str | None, new: str) -> str:
    """Say so if new code is squeezed into lines that the model cannot read or change later."""
    if os.environ.get(OFF_ENV) or path.suffix.lower() not in CODE_SUFFIXES or ".min." in path.name:
        return ""
    lines = new.splitlines()
    added = _added_line_numbers(old, new)
    # Long texts and tables are fine, several statements in one line are not
    squeezed = [n for n in sorted(added) if len(lines[n - 1]) > MAX_LINE and lines[n - 1].count(";") >= 6]
    if len(squeezed) < 3:
        return ""
    longest = max(len(lines[n - 1]) for n in squeezed)
    return (
        f"{len(squeezed)} lines hold many statements each, the longest has {longest} letters. Write one statement "
        "per line, because you have to read and change this again. If a file gets too long, split it"
    )


def note_for(path: Path, old: str | None, new: str) -> str:
    """Return a concise advisory string for newly introduced code-craft issues, or empty string."""
    if os.environ.get(OFF_ENV):
        return ""
    suffix = path.suffix.lower()
    if suffix not in CODE_SUFFIXES or not new.strip():
        return ""
    added = _added_line_numbers(old, new)
    if not added:
        return ""
    lines = new.splitlines()
    notes: list[str] = []
    is_python = suffix in (".py", ".pyi")

    if is_python:
        notes.extend(_check_python_ast(new, added))
    else:
        notes.extend(_check_brace_functions(lines, added))

    if nesting := _check_nesting(lines, added, is_python):
        notes.append(nesting)

    todo_lines = [ln for ln in sorted(added) if ln <= len(lines) and _TODO_RE.search(lines[ln - 1])]
    if todo_lines:
        notes.append(f"new TODO/FIXME marker left on line {todo_lines[0]}")

    if not is_python:
        stub_lines = [ln for ln in sorted(added) if ln <= len(lines) and _NOT_IMPL_RE.search(lines[ln - 1])]
        if stub_lines:
            notes.append(f"`NotImplementedError` placeholder on line {stub_lines[0]}")
    elif any(ln <= len(lines) and _BARE_EXCEPT_RE.match(lines[ln - 1]) for ln in added) and not any(
        "bare `except:`" in n for n in notes
    ):
        ln = next(n for n in sorted(added) if n <= len(lines) and _BARE_EXCEPT_RE.match(lines[n - 1]))
        notes.append(f"bare `except:` on line {ln}; catch a specific exception")

    if dup := _check_duplicates(lines, added):
        notes.append(dup)
    if squeezed := long_lines(path, old, new):
        notes.insert(0, squeezed)

    if not notes:
        return ""
    picked = notes[:MAX_NOTES]
    return "Craft note (optional): " + "; ".join(picked) + "."
