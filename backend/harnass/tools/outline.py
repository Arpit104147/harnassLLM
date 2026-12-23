"""Finds the parts of a file worth naming: functions, classes and headings with their lines."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple


_MAX_ENTRIES = 60
# Inside a function longer than this, the functions it defines are listed too
_LONG_FUNCTION = 100

_DEFINITION_RE = re.compile(
    r"^\s*(?:(?:export|default|declare|public|private|protected|internal|static|final|abstract|sealed"
    r"|async|unsafe|extern|override|open|data|pub(?:\([^)]*\))?)\s+)*"
    r"(?P<kind>def|class|function\*?|interface|type|enum|fn|func|struct|impl|trait|mod|namespace|object|record)\s+"
    r"(?:\([^)]*\)\s*)?(?P<name>[A-Za-z_$][\w$]*)"
)
# `export const App = memo(` and `const add = (a, b) =>` define functions too
_ASSIGNED_RE = re.compile(
    r"^(?:export\s+)?(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\b[^=]*=\s*"
    r"(?:async\b|function\b|\(|[\w$.]+\(|[\w$]+\s*=>)"
)
_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")


class Landmark(NamedTuple):
    """One named part of a file."""

    start: int
    end: int | None  # unknown when only the first line was recognised
    label: str
    name: str  # with the class before it, such as `Cart.total`
    depth: int


def landmarks(path: Path, text: str, lines: list[str]) -> list[Landmark]:
    """Return the named parts of a file in order."""
    suffix = path.suffix.lower()
    if suffix in (".py", ".pyi"):
        try:
            return list(_python_parts(ast.parse(text).body))
        except (SyntaxError, ValueError, RecursionError):
            pass  # go by the look of the lines instead
    if suffix in (".md", ".markdown"):
        return list(_headings(lines))
    found = []
    for number, line in enumerate(lines, start=1):
        if match := _DEFINITION_RE.match(line):
            depth = 1 if line[:1].isspace() else 0
            found.append(Landmark(number, None, f"{match['kind']} {match['name']}", match["name"], depth))
        elif match := _ASSIGNED_RE.match(line):
            found.append(Landmark(number, None, f"const {match['name']}", match["name"], 0))
    return found


def _python_parts(body: list[ast.stmt], owner: str = "", depth: int = 0) -> Iterator[Landmark]:
    for node in body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        end = node.end_lineno or node.lineno
        is_class = isinstance(node, ast.ClassDef)
        name = f"{owner}.{node.name}" if owner else node.name
        yield Landmark(start, end, f"{'class' if is_class else 'def'} {node.name}", name, depth)
        if is_class or end - start > _LONG_FUNCTION:
            yield from _python_parts(node.body, name, depth + 1)


def _headings(lines: list[str]) -> Iterator[Landmark]:
    in_code = False
    for number, line in enumerate(lines, start=1):
        if _FENCE_RE.match(line):
            in_code = not in_code
        elif not in_code and (match := _HEADING_RE.match(line)):
            yield Landmark(number, None, match[2][:60], match[2][:36], len(match[1]) - 1)


def outline(parts: list[Landmark]) -> str:
    """Write the parts of a file as a list, the outer ones only if there are too many."""
    if len(parts) > _MAX_ENTRIES:
        parts = [p for p in parts if p.depth == 0]
    rows = [
        f"{'  ' * p.depth}{p.start}{f'-{p.end}' if p.end else ''} {p.label}" for p in parts[:_MAX_ENTRIES]
    ]
    if len(parts) > _MAX_ENTRIES:
        rows.append(f"and {len(parts) - _MAX_ENTRIES} more")
    return "\n".join(rows)
