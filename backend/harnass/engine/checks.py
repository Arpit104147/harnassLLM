"""Run a project's tests and work out what a model needs to know to fix them."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from harnass.models import SessionInfo, ToolCall
from harnass.tools.pty_runner import PtyTerminalRunner


_MAX_FOR_MODEL = 1_600
_MAX_NAMES = 8
# Errors kept per run: enough to show the one of a new failure, even after some old ones
_MAX_ERRORS = 40
_FAILED_BEFORE = "The tests failed before too, so this could not be checked."
_NONE_FOUND = "No tests were found."
_STOPPED = "You stopped the tests."
_ALL_SKIPPED = "All tests were skipped, so nothing was checked."
_LONG_S = 30.0  # tests that take so long can also reach the time limit because the computer is busy


class TestStatus(StrEnum):
    """How a run ended, in one word."""

    __test__ = False  # not a test class for pytest

    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"  # every test that ran was skipped or is still to do
    TIMED_OUT = "timed_out"
    COULD_NOT_START = "could_not_start"
    STOPPED = "stopped"  # by the user
    NO_TESTS = "no_tests"
    NOT_SET = "not_set"  # there is no test command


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
    # Counted where the test tool says so, else 0
    passed: int = 0
    skipped: int = 0
    # Worked out from the rest when it is not given, also for runs saved before it existed
    status: TestStatus = TestStatus.NOT_SET

    @model_validator(mode="after")
    def _fill_status(self) -> CheckResult:
        if "status" not in self.model_fields_set:
            self.status = _status_of(self)
        return self


def _status_of(result: CheckResult) -> TestStatus:
    if not result.command.strip():
        return TestStatus.NOT_SET
    if result.too_slow:
        return TestStatus.TIMED_OUT
    if not result.ran:
        return TestStatus.STOPPED if result.note == _STOPPED else TestStatus.COULD_NOT_START
    if not result.ok:
        return TestStatus.FAILED
    if result.note == _NONE_FOUND:
        return TestStatus.NO_TESTS
    if result.note:
        return TestStatus.COULD_NOT_START  # a part of the command could not run
    return TestStatus.SKIPPED if result.skipped and not result.passed else TestStatus.PASSED


def _status_of_all(results: list[CheckResult]) -> TestStatus:
    """One status for the parts of a command: the worst one, and a pass only where something passed."""
    statuses = [r.status for r in results]
    for worst in (TestStatus.FAILED, TestStatus.STOPPED, TestStatus.TIMED_OUT, TestStatus.COULD_NOT_START, TestStatus.NOT_SET):
        if worst in statuses:
            return worst
    if TestStatus.PASSED in statuses:
        return TestStatus.PASSED
    return TestStatus.SKIPPED if TestStatus.SKIPPED in statuses else TestStatus.NO_TESTS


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
        # Of a part that ran, or else of one that could not start
        first_error=next((r.first_error for r in [*ran, *results] if r.first_error), ""),
        errors={name: text for r in ran for name, text in r.errors.items()},
        seconds=time.monotonic() - start,
        too_slow=any(r.too_slow for r in results),
        note=" ".join(dict.fromkeys(r.note for r in results if r.note)),
        passed=sum(r.passed for r in results),
        skipped=sum(r.skipped for r in results),
        status=_status_of_all(results),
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
    if after.status is TestStatus.SKIPPED:
        if before is not None and before.status is TestStatus.PASSED:
            why = "The tests ran before, and now all are skipped. Let them run again, unless the user wants that."
            return Verdict(good=False, for_user=_ALL_SKIPPED, for_model=why)
        return Verdict(good=True, for_user=_ALL_SKIPPED)
    if after.ran and after.ok and not after.note and after.status is TestStatus.PASSED:
        return Verdict(good=True, outcome=Outcome.PASSED, for_user="All tests pass.")
    if not after.ran or after.ok:
        if not _broke_off(before, after):
            return Verdict(good=True, for_user=after.note)
        why = "They ran before, so something in your changes stops them now."
        if _NONE_FOUND in after.note:
            why = "There were tests before. Bring them back, unless the user wants them gone."
        elif after.first_error:
            why += "\n\nFirst error:\n" + _fit(after.first_error, _MAX_FOR_MODEL - len(why) - 14)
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
    r"\b(?:pytest|unittest|tox|nox)\b|\b(?:npm|pnpm|yarn|bun|make|cargo|go|mvn|gradlew?) (?:run )?test|\bnode --test\b"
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
        return not_run(_STOPPED)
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
            return not_run(_STOPPED)
        if "timed out after" in error:
            return not_run(f"The tests did not end within {timeout_s} seconds and were stopped.", too_slow=True)
        if "printed more than" in error:
            return not_run("The tests printed far too much and were stopped.")
        if done.exit_code is None:
            return not_run(f"The tests were not started: {error}")

    output = done.output
    if done.scratch_path:
        output = Path(done.scratch_path).read_text(encoding="utf-8", errors="replace")
    counts = _node_counts(output)
    if done.ok:
        if counts is not None:
            note = "" if counts.get("tests") else _NONE_FOUND
            return CheckResult(command=command, ran=True, ok=True, note=note, **_passed_and_skipped(counts))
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
    if found := _NODE_NOT_FOUND_RE.search(output):
        return not_run(f"The tests could not start: Node could not find {_cut(found[1], 120)}.")
    if counts is not None:
        return _node_result(command, lines, counts)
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

# ------------------------------------------------------------------------------- node --test

# The summary of both reporters: TAP when the output is not a terminal, spec when it is
_NODE_SUMMARY_RE = re.compile(r"^(?:# |ℹ )(tests|pass|fail|cancelled|skipped|todo) (\d+)$", re.MULTILINE)
_NODE_NOT_FOUND_RE = re.compile(r"^Could not find '([^'\n]+)'$", re.MULTILINE)
_TAP_SUBTEST_RE = re.compile(r"( *)# Subtest: (.*)$")
_TAP_RESULT_RE = re.compile(r"( *)(not ok|ok) \d+ - (.*?)(?: # (?:SKIP|TODO)\b.*)?$")
_SPEC_RESULT_RE = re.compile(r"( *)([✔✖﹣▶]) (.*?)(?: \([\d.]+m?s\))?(?: # (?:SKIP|TODO)\b.*)?$")
_YAML_KEY_RE = re.compile(r"( *)(\w+):(?: (.*))?$")
_FILE_NAME_RE = re.compile(r".*\.[mc]?[jt]s$")
# What stops a file before its first test: the code cannot be read, or a module is missing
_LOAD_ERROR_RE = re.compile(
    r"^\s*((?:SyntaxError|\w*Error \[(?:ERR_MODULE_NOT_FOUND|ERR_REQUIRE_ESM|ERR_UNKNOWN_FILE_EXTENSION)\]): .*"
    r"|Error: Cannot find module .*)$",
    re.MULTILINE,
)


def _node_counts(output: str) -> dict[str, int] | None:
    """The numbers in the summary of `node --test`, or nothing for the output of another tool."""
    counts = {name: int(number) for name, number in _NODE_SUMMARY_RE.findall(output)}
    return counts if "tests" in counts and "pass" in counts else None


def _passed_and_skipped(counts: dict[str, int]) -> dict[str, int]:
    return {"passed": counts.get("pass", 0), "skipped": counts.get("skipped", 0) + counts.get("todo", 0)}


def _node_result(command: str, lines: list[str], counts: dict[str, int]) -> CheckResult:
    failing, errors, unloaded = _read_node(lines)
    numbers = _passed_and_skipped(counts)
    first = next(iter(errors.values()), "") or _end_of(lines)
    if unloaded and set(failing) <= unloaded and not counts.get("pass"):
        reason = next((m[1] for name in failing if (m := _LOAD_ERROR_RE.search(errors.get(name, "")))), "")
        where = ", ".join(failing[:3])
        note = f"The tests could not start ({_cut(where, 120)}): {_cut(reason, 160)}." if reason else "The tests could not start."
        return CheckResult(command=command, ran=False, ok=False, first_error=first, errors=errors, note=note, **numbers)
    return CheckResult(
        command=command,
        ran=True,
        ok=False,
        failing=failing,
        unnamed=[] if failing else [command],
        first_error=first,
        errors=errors,
        **numbers,
    )


def _read_node(lines: list[str]) -> tuple[list[str], dict[str, str], set[str]]:
    """Read both reporters of `node --test`: the failing tests, their errors, and the files that did not load."""
    failing: list[str] = []
    errors: dict[str, str] = {}
    unloaded: set[str] = set()
    path: list[str] = []  # the suites around the line
    printed: list[str] = []  # what a file wrote before its result, such as the error that stopped it
    yaml: list[str] | None = None
    current = ""
    listed: list[tuple[str, list[str]]] = []  # the list of failing tests at the end of the spec reporter
    in_list = False

    def failed(name: str, depth: int) -> None:
        nonlocal current
        current = name
        failing.append(name)
        said = [line.removeprefix("# ") for line in printed]
        if depth == 0 and _FILE_NAME_RE.fullmatch(name) and any(line.strip() for line in said):
            errors[name] = _tidy_node(said)
            if _LOAD_ERROR_RE.search(errors[name]):
                unloaded.add(name)

    for line in lines:
        if in_list:
            if found := re.match(r"✖ (.*?)(?: \([\d.]+m?s\))?$", line):
                listed.append((found[1], []))
            elif listed and not line.startswith("test at "):
                listed[-1][1].append(line.removeprefix("  "))
            continue
        if yaml is not None:
            if line.strip() == "...":
                _close_yaml(yaml, current, failing, errors)
                yaml = None
            else:
                yaml.append(line)
            continue
        if line.startswith("✖ failing tests:"):
            in_list = True
        elif found := _TAP_SUBTEST_RE.fullmatch(line):
            path[len(found[1]) // 4 :] = [found[2]]
        elif found := _TAP_RESULT_RE.fullmatch(line):
            depth = len(found[1]) // 4
            name = " > ".join([*path[:depth], found[3]])
            del path[depth:]
            current = ""
            if found[2] == "not ok":
                failed(name, depth)
            printed = []
        elif line.strip() == "---" and not printed:
            yaml = []
        elif found := _SPEC_RESULT_RE.fullmatch(line):
            depth, mark, name = len(found[1]) // 2, found[2], found[3]
            if mark == "▶":
                path[depth:] = [name]
                continue
            ends_suite = len(path) > depth and path[depth] == name
            full = " > ".join([*path[:depth], name])
            del path[depth:]
            if mark == "✖" and not ends_suite:
                failed(full, depth)
            printed = []
        elif not _NODE_SUMMARY_RE.match(line) and not line.strip().startswith(("TAP version", "1..")):
            printed.append(line)
    for name, block in listed:
        for full in failing:
            if full.rsplit(" > ", 1)[-1] == name and full not in errors:
                errors[full] = _tidy_node(block)
                break
    return list(dict.fromkeys(failing)), errors, unloaded


def _close_yaml(yaml: list[str], name: str, failing: list[str], errors: dict[str, str]) -> None:
    """The details of a TAP result: the error, what was expected, and where."""
    values: dict[str, list[str]] = {}
    key, base = "", None
    for line in yaml:
        found = _YAML_KEY_RE.fullmatch(line)
        if found and (base is None or len(found[1]) == base):
            base, key = len(found[1]), found[2]
            values[key] = [found[3] or ""]
        elif key:
            values[key].append(line.strip())
    if not name:
        return
    if values.get("failureType") == ["'subtestsFailed'"]:
        failing.remove(name)  # a suite fails because a test in it does, and that one is named
        return
    if name in errors:  # a file that did not load: what it printed says more
        return
    message = [v for v in values.get("error", []) if v not in ("|-", "|", ">-")]
    lines = [m.strip("'") for m in message]
    for part in ("expected", "actual"):
        if part in values:
            lines.append(f"{part}: {' '.join(v for v in values[part] if v)}")
    stack = [v for v in values.get("stack", []) if v not in ("", "|-") and not _inside_node(v)]
    if stack:
        lines.append(f"at {stack[0]}")
    elif "location" in values:
        lines.append(f"at {values['location'][0].strip(chr(39))}")
    if text := _tidy(lines):
        errors[name] = text


def _tidy_node(block: list[str]) -> str:
    """An error of Node without the lines from inside Node itself."""
    return _tidy([line for line in block if not _inside_node(line)])


def _inside_node(line: str) -> bool:
    text = line.strip()
    return text.startswith(("node:", "at node:", "Node.js v")) or "(node:" in text or "(<anonymous>)" in text or text in ("{", "}")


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
