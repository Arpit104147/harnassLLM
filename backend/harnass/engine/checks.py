"""Run a project's tests and work out what a model needs to know to fix them."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field

from harnass.models import SessionInfo, ToolCall
from harnass.tools.pty_runner import PtyTerminalRunner


_MAX_FOR_MODEL = 1_600
_MAX_NAMES = 8
# Errors kept per run: enough to show the one of a new failure, even after some old ones
_MAX_ERRORS = 40
_FAILED_BEFORE = "The tests failed before too, so this could not be checked."
_NONE_FOUND = "No tests were found."
_LONG_S = 30.0  # tests that take so long can also reach the time limit because the computer is busy


class CheckResult(BaseModel):
    """One run of the test command."""

    command: str
    # False when the tests could not be run or did not end. This says nothing about the code
    ran: bool
    ok: bool
    failing: list[str] = Field(default_factory=list)
    # The parts of the command that failed without naming a test
    unnamed: list[str] = Field(default_factory=list)
    first_error: str = ""
    # The error of each failing test
    errors: dict[str, str] = Field(default_factory=dict)
    seconds: float = 0.0
    too_slow: bool = False  # stopped at the time limit
    note: str = ""  # in plain words, for the user. Without one, everything ran


class Outcome(StrEnum):
    """What the tests say about the work."""

    PASSED = "passed"
    FAILED = "failed"
    FAILED_BEFORE = "failed_before"  # only what failed before the work, too
    NOT_CHECKED = "not_checked"  # they did not run or did not end, there are none, or nobody can tell what fails


class Verdict(BaseModel):
    """What a run means for the task that was just done."""

    good: bool  # the model has nothing to repair. Whether a test has really passed only `outcome` says
    outcome: Outcome = Outcome.NOT_CHECKED
    new_failures: list[str] = Field(default_factory=list)
    already_failing: list[str] = Field(default_factory=list)
    for_model: str = ""
    for_user: str = ""


async def run_check(
    runner: PtyTerminalRunner,
    session: SessionInfo,
    command: str,
    *,
    timeout_s: int = 600,
    cancel_event: asyncio.Event | None = None,
    on_output: Callable[[str], Awaitable[None]] | None = None,
) -> CheckResult:
    """Run the test command through the terminal tool, with its safety rules.

    The user saw and confirmed the command, so it does not ask again. Where it joins several test
    runs with `&&`, each one runs even if the one before failed, so that no failure stays hidden.
    """
    start = time.monotonic()
    results: list[CheckResult] = []
    for part in _test_runs(command):
        result = await _run_one(
            runner, session, part, timeout_s=timeout_s, cancel_event=cancel_event, on_output=on_output
        )
        results.append(result)
        if cancel_event is not None and cancel_event.is_set() and not result.ran:
            return result.model_copy(update={"command": command, "seconds": time.monotonic() - start})
    ran = [r for r in results if r.ran]
    return CheckResult(
        command=command,
        ran=bool(ran),
        ok=bool(ran) and all(r.ok for r in ran),
        failing=list(dict.fromkeys(name for r in ran for name in r.failing)),
        unnamed=[part for r in ran for part in r.unnamed],
        first_error=next((r.first_error for r in ran if r.first_error), ""),
        errors={name: text for r in ran for name, text in r.errors.items()},
        seconds=time.monotonic() - start,
        too_slow=any(r.too_slow for r in results),
        note=" ".join(dict.fromkeys(r.note for r in results if r.note)),
    )


def patience(before: CheckResult | None, most: int) -> int:
    """How many seconds to wait for the next run. A new endless loop should not cost ten minutes."""
    return min(most, max(120, int(before.seconds * 5))) if before is not None and before.ran else most


def _broke_off(before: CheckResult | None, after: CheckResult) -> bool:
    """Whether the tests ran before the work and do not any more, so that it must be the work that stops them."""
    if before is None or not before.ran or before.note:
        return False
    return not (after.too_slow and before.seconds > _LONG_S and before.seconds * 2 > after.seconds)


def judge(before: CheckResult | None, after: CheckResult) -> Verdict:
    """Compare a run with the one from before the work. Only what it broke counts against it."""
    if after.ran and after.ok and not after.note:
        return Verdict(good=True, outcome=Outcome.PASSED, for_user="All tests pass.")
    if not after.ran or after.ok:
        if not _broke_off(before, after):
            return Verdict(good=True, for_user=after.note)
        why = "They ran before, so something in your changes stops them now."
        if _NONE_FOUND in after.note:
            why = "There were tests before. Bring them back, unless the user wants them gone."
        return Verdict(good=False, for_user=after.note, for_model=why)
    old = set(before.failing) if before is not None else set()
    old_unnamed = set(before.unnamed) if before is not None else set()
    if old_unnamed and not old:
        return Verdict(good=True, for_user=_FAILED_BEFORE)
    # A file that could not even be loaded before had no test that passed
    unloaded = tuple(n.split("_FailedTest.")[1] + "." for n in old if "_FailedTest." in n)  # unittest
    new = [
        n for n in after.failing if n not in old and n.split("::")[0] not in old and not n.startswith(unloaded)
    ]
    already = [n for n in after.failing if n not in new]
    broken = [part for part in after.unnamed if part not in old_unnamed]
    if not new and not broken:
        if already:
            return Verdict(
                good=True,
                outcome=Outcome.FAILED_BEFORE,
                already_failing=already,
                for_user=f"{_count(already)}, the same as before.",
            )
        return Verdict(good=True, for_user=_FAILED_BEFORE)

    if new:
        head = f"{_count(new)} now:\n" + "".join(f"- {_cut(n, 120)}\n" for n in new[:_MAX_NAMES])
        if len(new) > _MAX_NAMES:
            head += f"- and {len(new) - _MAX_NAMES} more\n"
        error = next((after.errors[n] for n in new if n in after.errors), after.first_error)
        short = ", ".join(_short_name(n) for n in new[:3])
        more = f" and {len(new) - 3} more" if len(new) > 3 else ""
        for_user = f"{_count(new)}: {short}{more}."
    else:
        head = f"The tests fail: `{_cut(broken[0], 200)}`\n"
        error = after.first_error
        for_user = "The tests fail."
    if error:
        head += "\nFirst error:\n"
    return Verdict(
        good=False,
        outcome=Outcome.FAILED,
        new_failures=new,
        already_failing=already,
        for_model=(head + _fit(error, _MAX_FOR_MODEL - len(head))).rstrip(),
        for_user=for_user,
    )


def _count(names: list[str]) -> str:
    return "1 test fails" if len(names) == 1 else f"{len(names)} tests fail"


def _short_name(name: str) -> str:
    return _cut(re.split(r"::| > ", name)[-1], 60)


def _cut(text: str, length: int) -> str:
    return text if len(text) <= length else text[: length - 3] + "..."


# ------------------------------------------------------------------------------- running

_TEST_RUN_RE = re.compile(
    r"\b(?:pytest|unittest|tox|nox)\b|\b(?:npm|pnpm|yarn|bun|make|cargo|go|mvn|gradlew?) (?:run )?test"
)


def _test_runs(command: str) -> list[str]:
    """Split `a && b` into its test runs. Anything else runs as it is written."""
    parts, depth, start = [], 0, 0
    for match in re.finditer(r"[()]| && ", command):
        if match[0] == "(":
            depth += 1
        elif match[0] == ")":
            depth -= 1
        elif not depth:
            parts.append(command[start : match.start()].strip())
            start = match.end()
    parts.append(command[start:].strip())
    # A `cd` outside of brackets also moves what comes after it, and quotes could hide an `&&`
    splits = not re.search(r"[\"'\\]", command) and all(
        _TEST_RUN_RE.search(p) and not p.startswith("cd ") for p in parts
    )
    return parts if splits else [command.strip()]


async def _run_one(
    runner: PtyTerminalRunner,
    session: SessionInfo,
    command: str,
    *,
    timeout_s: int,
    cancel_event: asyncio.Event | None,
    on_output: Callable[[str], Awaitable[None]] | None,
) -> CheckResult:
    def not_run(note: str, *, too_slow: bool = False) -> CheckResult:
        return CheckResult(command=command, ran=False, ok=False, too_slow=too_slow, note=note)

    if not command:
        return not_run("No test command is set.")
    if cancel_event is not None and cancel_event.is_set():
        return not_run("You stopped the tests.")
    done = await runner.exec_cmd(
        session,
        ToolCall(id="check", name="run", arguments={"command": command, "timeout": timeout_s}),
        cancel_event=cancel_event,
        on_output=on_output,
        typed_by_user=True,
    )
    if not done.ok:
        error = done.error or ""
        if "user cancellation" in error:
            return not_run("You stopped the tests.")
        if "timed out after" in error:
            return not_run(f"The tests did not end within {timeout_s} seconds and were stopped.", too_slow=True)
        if "printed more than" in error:
            return not_run("The tests printed far too much and were stopped.")
        if done.exit_code is None:
            return not_run(f"The tests were not started: {error}")

    output = done.output
    if done.scratch_path:
        output = Path(done.scratch_path).read_text(encoding="utf-8", errors="replace")
    if done.ok:
        note = _NONE_FOUND if _NO_TESTS_RE.search(output) else ""
        return CheckResult(command=command, ran=True, ok=True, note=note)
    if done.exit_code in (126, 127) or _NOT_KNOWN_RE.search(output):
        found = re.search(r"([\w./+-]+): (?:command )?(?:not found|Permission denied)", output) or _NOT_KNOWN_RE.search(output)
        which = f" ({found[1]})" if found else ""
        return not_run(f"The tests could not run: a program is missing or cannot be started{which}.")
    if found := _NO_RUNNER_RE.search(output):
        return not_run(f"The tests could not run: {found[1]} is not installed.")
    # pytest and unittest end with 5 when there is nothing to test
    if done.exit_code == 5 or _NO_TESTS_RE.search(output):
        return CheckResult(command=command, ran=True, ok=True, note=_NONE_FOUND)

    lines = output.splitlines()
    failing, errors = _read_failures(lines)
    first = next(iter(errors.values()), "") or _compile_error(lines) or _end_of(lines)
    return CheckResult(
        command=command,
        ran=True,
        ok=False,
        failing=failing,
        unnamed=[] if failing else [command],
        first_error=first,
        errors=errors,
    )


# ------------------------------------------------------------------------------- reading

# How PowerShell says that a program is missing
_NOT_KNOWN_RE = re.compile(r"^\s*(?:[\w./+-]+ ?: )?The term '([^'\n]+)' is not recognized as (?:a|the) name of a cmdlet", re.MULTILINE)
_NO_RUNNER_RE = re.compile(r"^\S*python[\d.]*(?:\.exe)?: No module named (pytest|tox|nox)$", re.MULTILINE)
_NO_TESTS_RE = re.compile(
    r"^(?:no tests ran in |NO TESTS RAN$|No tests? (?:files )?found, exiting with code)", re.MULTILINE
)

# pytest names the tests in its summary, and shows their errors earlier under a heading
_PYTEST_SUMMARY_RE = re.compile(r"(?:FAILED|ERROR) ([^\[\n]+?(?:\[.*?\])?)(?: - .*)?$")
_PYTEST_HEADING_RE = re.compile(r"_{2,} (.+?) _{2,}$")
# Where the other tools say that a test failed. What follows is its error
_STARTS = {
    "unittest": re.compile(r"(?:FAIL|ERROR): (\S+) \(([^)]+)\)"),
    "jest": re.compile(r"\s+● (?!Console)(.+)$"),
    "vitest": re.compile(r"\s*FAIL {2}(\S.*?)(?: \[ .* \])?(?: \d+ ?m?s)?$"),
    "cargo": re.compile(r"(?:---- (\S+) stdout ----|test (\S+)(?: - should panic)? \.\.\. FAILED)$"),
    "go": re.compile(r"\s*--- FAIL: (\S+)"),
}
_JEST_FILE_RE = re.compile(r"\s*(?:FAIL|PASS) (\S+\.\w+)")
_END_RE = re.compile(
    r"={5,}|-{20,}$|⎯{3,}|Ran \d+ tests?|Test Suites:|Summary of all|failures:$|test result:|FAIL\b|ok\s+\S|exit status"
)
# Lines that tell a model nothing
_NOISE_RE = re.compile(
    r"[.FEsxX]+(?: +\[ *\d+%\])?$|[=\-_⎯]{5,}.*$|\s*[~^]+\s*$|Hint: make sure|Traceback:$"
    r"|\d+ (?:passed|failed|errors?)\b.* in [\d.]+s|Ran \d+ tests? in|FAILED \(|OK\b"
    r"|(?:Tests|Test Suites|Test Files|Snapshots|Time|Duration|Start at):? +\d"
    r"|note: run with `RUST_BACKTRACE|test result:"
)


def _read_failures(lines: list[str]) -> tuple[list[str], dict[str, str]]:
    """Return the names of the failing tests and the error of each, as far as the output tells."""
    names, errors = _read_pytest(lines)
    name, kind, block, jest_file = "", "", [], ""

    def close() -> None:
        if name and len(errors) < _MAX_ERRORS and any(line.strip() for line in block[1:]):
            errors.setdefault(name, _tidy(block))

    for line in lines:
        if found := _JEST_FILE_RE.match(line):
            jest_file = found[1]
        for tool, pattern in _STARTS.items():
            if match := pattern.match(line):
                close()
                kind, block = tool, [line]
                name = _name_of(tool, match, jest_file)
                names.append(name)
                if tool == "cargo" and match[2]:
                    name = ""  # only the name, its error comes later
                break
        else:
            if name and (_END_RE.match(line) and not (kind == "unittest" and line.startswith("-"))):
                close()
                name = ""
            elif name and len(block) < 200:
                block.append(line)
    close()
    # A file that did not load is named twice by some tools, once with the reason
    return list(dict.fromkeys(names)), errors


def _name_of(tool: str, match: re.Match[str], jest_file: str) -> str:
    if tool == "unittest":
        test, where = match[1], match[2]
        return where if where.endswith(f".{test}") else f"{where}.{test}"
    if tool == "jest":
        return f"{jest_file} > {match[1].strip()}" if jest_file else match[1].strip()
    if tool == "cargo":
        return match[1] or match[2]
    return match[1].strip()


def _read_pytest(lines: list[str]) -> tuple[list[str], dict[str, str]]:
    names: list[str] = []
    blocks: list[tuple[str, list[str]]] = []
    block: list[str] | None = None
    section = ""
    for line in lines:
        if line.startswith("=="):
            section, block = line.strip("= "), None
        elif section == "short test summary info":
            if match := _PYTEST_SUMMARY_RE.match(line):
                names.append(match[1])
        elif section in ("FAILURES", "ERRORS"):
            if match := _PYTEST_HEADING_RE.match(line):
                block = [line.strip("_ ")]
                blocks.append((block[0], block))
            elif block is not None and len(block) < 400:
                block.append(line)

    errors: dict[str, str] = {}
    for name in names[:_MAX_ERRORS]:
        path, _, test = name.partition("::")
        head = test.replace("::", ".") or path
        matching = [
            body
            for title, body in blocks
            if title == head or re.fullmatch(rf"ERROR (?:collecting|at \w+ of) {re.escape(head)}", title)
        ]
        here = [body for body in matching if any(path in line for line in body)]
        if matching:
            body = (here or matching)[0]
            # What the test printed comes after the error, and is left out
            end = next((i for i, line in enumerate(body) if re.match(r"-{3,} Captured ", line)), len(body))
            errors[name] = _tidy(body[:end])
    return list(dict.fromkeys(names)), errors


def _tidy(block: list[str]) -> str:
    """Drop empty lines, noise and the insides of Python itself."""
    kept: list[str] = []
    in_python = False
    for line in block:
        if re.match(r'(?:/usr/\S+:\d+: in |\s+File "(?:/usr/|<frozen))', line):
            in_python = True
            continue
        if in_python and line.startswith("    "):
            continue
        in_python = False
        if line.strip() and not _NOISE_RE.match(line):
            kept.append(_cut(line.rstrip(), 200))
    return "\n".join(kept)


def _compile_error(lines: list[str]) -> str:
    """The first thing a compiler complained about, for Rust and Go."""
    for i, line in enumerate(lines):
        if re.match(r"error(?:\[\w+\])?: |# \S+$|\S+\.go:\d+:\d+: ", line):
            end = next((j for j in range(i + 1, min(i + 20, len(lines))) if not lines[j].strip()), i + 20)
            return _tidy(lines[i:end])
    return ""


def _end_of(lines: list[str]) -> str:
    """The last lines of an output that the app does not understand."""
    kept = _tidy(lines[-80:])
    return kept if len(kept) <= 1_200 else kept[-1_200:].partition("\n")[2] or kept[-1_200:]


def _fit(error: str, room: int) -> str:
    """Shorten an error. The heading stays, then what comes from the failing line on."""
    if len(error) <= room:
        return error
    lines = error.splitlines()
    at = next((i for i, line in enumerate(lines) if re.match(r"(?:>|E) ", line)), 0)
    if at:
        error = "\n".join([_cut(lines[0], 200), "...", *lines[at:]])
        if len(error) <= room:
            return error
        # The place of the error is the last line, and worth keeping
        end = f"\n...\n{lines[-1]}"
        return error[: room - len(end)] + end
    return error[: room - 4] + "\n..."
