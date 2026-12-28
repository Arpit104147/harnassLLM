"""Finds the line that names an error in the output of a command.

Kept free of other harnass imports so the tools and engine packages can both use it.
"""

from __future__ import annotations

import re

_NAMED_ERROR_RE = re.compile(r"(?:[\w.]+\.)?\w*(?:Error|Exception)(?: \[\w+\])?: \S")
# Test programs and compilers: `FAILED test_a.py::test_x - assert 1 == 2`, `a.ts(3,5): error TS2304: …`, `./a.go:3:5: undefined: x`
_OTHER_ERRORS_RE = re.compile(
    r"^(?:FAILED \S+ - |E\s{2,}(?!\+ ))(\S.*)|\berror(?:\[\w{1,16}\]| \w{0,12}\d)?: (\S.*)|^\S+:\d+(?::\d+)?: (undefined: .*)", re.IGNORECASE
)


def named_error(output: str) -> str:
    """The last line that names an error, such as `TypeError: …`, or nothing."""
    return next((line.strip()[:240] for line in reversed(output.splitlines()) if _NAMED_ERROR_RE.match(line.strip())), "")


def error_in(output: str) -> str:
    """The last error, also of a test program or a compiler, without the place where it happened, or nothing."""
    for line in reversed(output.splitlines()):
        line = line.strip()[:400]
        if named := named_error(line):
            return named
        if found := _OTHER_ERRORS_RE.search(line):
            return next(part for part in found.groups() if part)[:240]
    return ""
