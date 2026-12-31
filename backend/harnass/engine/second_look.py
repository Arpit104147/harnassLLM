"""Looks over finished work once more, with a fresh and short context.

A small model often sees a mistake in its own work when it only has to look at the changes. It also
sees mistakes that are not there. So a complaint is confirmed only if it quotes the words of the task
that ask for something else, and if a small test proves it. The app checks both. The test is in the
project only while it runs. Everything else is a doubt: the user sees it, the model is not told to fix it.
Long jobs look after each task, a Code answer once at its end.
"""

from __future__ import annotations

import ast
import asyncio
import difflib
import json
import os
import re
import shlex
import uuid
from collections.abc import Sequence
from contextlib import aclosing, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from harnass.config import TerminalMode
from harnass.engine import syntax_check
from harnass.engine.checks import CheckResult, TestStatus, _test_runs, run_check
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.parser import parse_model_output
from harnass.engine.project_facts import find_test_command
from harnass.engine.research_checks import quote_in
from harnass.engine.stopping import until_cancelled
from harnass.engine.task_changes import TaskChanges, digest
from harnass.models import SessionInfo, StreamEvent
from harnass.permissions.policy import TerminalPolicyEngine
from harnass.providers.base import BaseProviderAdapter, ProviderError, ProviderRequest
from harnass.scrubber import SecretScrubber
from harnass.storage import WorkspaceLayout

if TYPE_CHECKING:
    from harnass.engine.answer_tests import AnswerTests
    from harnass.tools.pty_runner import PtyTerminalRunner

#: Set by the evals to compare with and without
OFF_ENV = "HARNASS_NO_SECOND_LOOK"
CODE_SUFFIXES = frozenset({".py", *syntax_check._TREE})
_MAX_DIFF_LINES = 300
_MAX_DIFF_CHARS = 12_000
_SAMPLE_CHARS = 1_200
_MAX_MISTAKES = 2
_MAX_TEST_CHARS = 4_000
_ANSWER_TOKENS = 1_500
_TEST_SECONDS = 120
_SKIPPED_FOLDERS = frozenset({".git", ".harness", "node_modules", ".venv", "venv", "__pycache__", "target", "dist"})
_OWN_TESTS = ("harness_second_look", "harness-second-look")
# A test that could not even start proves nothing
_NOT_LOADED_RE = re.compile(
    r"ImportError|ModuleNotFoundError|SyntaxError|NameError|ReferenceError|fixture '\w+' not found"
    r"|Cannot find (?:module|package)|Failed to (?:load|resolve)|Cannot use import|_FailedTest"
    r"|ERR_MODULE_NOT_FOUND|ERR_REQUIRE_ESM|ERR_UNKNOWN_FILE_EXTENSION|does not provide an export named"
)
# How `node --test` names a failing test, with the TAP and with the spec reporter
_NODE_FAILED_RE = re.compile(r"^\s*(?:not ok \d+ - |✖ )(.+?)(?: \([\d.]+m?s\))?\s*$", re.M)
_SEVERITIES = ("high", "medium", "low")

PROMPT = """You look over finished work with fresh eyes. Name only real defects: a wrong result, a crash, a missed edge case (limits, empty or invalid input, a repeated action, a change of state, timing, error recovery, number precision), an unfinished part, a security hole, parts that do not fit together, or something the task asks for that is missing. Most finished work has none.

The task, as the user wrote it:
{task}

The changes:
```diff
{diff}
```
{tests}
A test of this project ({sample_name}) begins like this:
```
{sample}
```

For each defect: copy the exact words of the task that it breaks, at least 4 words. Give severity and confidence (high, medium or low) and the evidence: the lines that show it. Write the whole content of a small new test file in the same style that fails because of the defect, or "" if you cannot. The test imports only what exists, checks real results (never assert true or compare a value with itself) and expects only what the task asks. Random inputs get a fixed seed.
Answer only with JSON like this, with at most 2 entries, or with an empty list:
{{"mistakes": [{{"file": "...", "line": 1, "what": "...", "severity": "high", "confidence": "medium", "evidence": "...", "asked": "...", "test": "..."}}]}}"""

_LEVEL = {"type": "string", "enum": list(_SEVERITIES)}
SHAPE = {
    "type": "json_schema",
    "json_schema": {
        "name": "mistakes",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "mistakes": {
                    "type": "array",
                    "maxItems": _MAX_MISTAKES,
                    "items": {
                        "type": "object",
                        "properties": {
                            "file": {"type": "string"},
                            "line": {"type": "integer"},
                            "what": {"type": "string"},
                            "severity": _LEVEL,
                            "confidence": _LEVEL,
                            "evidence": {"type": "string"},
                            "asked": {"type": "string"},
                            "test": {"type": "string"},
                        },
                        "required": ["file", "line", "what", "severity", "confidence", "evidence", "asked", "test"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["mistakes"],
            "additionalProperties": False,
        },
    },
}


class Mistake(NamedTuple):
    file: str
    line: int
    what: str
    test: str
    asked: str = ""  # the words of the task that ask for something else
    severity: str = "medium"
    confidence: str = "medium"
    evidence: str = ""
    why_not: str = ""  # why its test proves nothing, for a doubt

    @property
    def where(self) -> str:
        return f"{self.file}, line {self.line}: {_one_line(self.what, 120)}"


class Review(NamedTuple):
    """What a second look says: complaints whose test may prove them, and doubts that no test proves."""

    to_test: list[Mistake]
    doubts: list[Mistake]


class Proof(NamedTuple):
    """A mistake, confirmed by its own test that ran and failed."""

    mistake: Mistake
    placed: tuple[str, str]  # the file of the test, and the command that runs only it
    result: CheckResult


class Runner(NamedTuple):
    """How to run one test file with the tool of the job's test command."""

    kind: str  # pytest, unittest, vitest, jest, node or go
    folder: str  # where the command goes to first, inside the project
    program: str  # with the options that have to stay


def find_runner(command: str, root: Path) -> Runner | None:
    """The tool in the test command that can run a single file, if there is one."""
    for part in _test_runs(command):
        part = part.strip()
        while part.startswith("(") and part.endswith(")"):
            part = part[1:-1].strip()
        moved = re.match(r"cd ([\w./-]+) && (.*)$", part)
        folder, rest = (moved[1], moved[2]) if moved else ("", part)
        if found := re.match(r"(\S+ -m unittest)\b", rest):
            return Runner("unittest", folder, found[1])
        if found := re.match(r"(.*?\bpytest)\b(.*)$", rest):
            return Runner("pytest", folder, " ".join([found[1], *_options(found[2])]))
        if re.match(r"go test\b", rest):
            return Runner("go", folder, "go test")
        if found := re.match(r"node((?: --?[\w-]+(?:=\S+)?)*?) --test(?=\s|$)(.*)$", rest):
            return Runner("node", folder, " ".join(["node", *found[1].split(), "--test", *_node_options(found[2])]))
        scripts = ""
        if re.match(r"(npm|pnpm|yarn)( run)? test\b", rest):
            with suppress(OSError, ValueError, AttributeError, KeyError, TypeError):
                scripts = str(json.loads((root / folder / "package.json").read_text("utf-8"))["scripts"]["test"])
        for kind, run in (("vitest", "vitest run"), ("jest", "jest")):
            if re.search(rf"\b{kind}\b", f"{rest} {scripts}") and (root / folder / "node_modules/.bin" / kind).exists():
                return Runner(kind, folder, f"node_modules/.bin/{run}")
        if re.match(r"node\b.* --test(?=\s|$)", scripts):
            return Runner("node", folder, "node --test")
    return None


def _options(text: str) -> list[str]:
    """The options of a pytest call, without the files and the choice of tests."""
    kept: list[str] = []
    words = iter(text.split())
    for word in words:
        if word in ("-p", "-c", "-o"):
            kept += [word, next(words, "")]
        elif word in ("-k", "-m"):
            next(words, "")
        elif word.startswith("-"):
            kept.append(word)
    return kept


def _node_options(text: str) -> list[str]:
    """The options after `node --test`, without the files and the choice of tests."""
    return [w for w in text.split() if w.startswith("--") and "=" in w and not w.startswith(("--test-name", "--test-skip"))]


def _is_test(name: str, kind: str, folder: Path | None = None) -> bool:
    if kind in ("pytest", "unittest"):
        return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))
    if kind == "go":
        return name.endswith("_test.go")
    if kind == "node":  # the files that `node --test` finds by itself
        if not re.search(r"\.[cm]?js$", name):
            return False
        return bool(re.search(r"(?:^|[.\-_])test\.[cm]?js$|^test-", name)) or (folder is not None and "test" in folder.parts)
    return re.search(r"\.(test|spec)\.[cm]?[jt]sx?$", name) is not None


def find_sample(root: Path, runner: Runner) -> Path | None:
    """One of the project's tests, to show the style and where tests live."""
    looked = 0
    base = root / runner.folder
    for folder, folders, files in os.walk(base):
        folders[:] = sorted(f for f in folders if f not in _SKIPPED_FOLDERS)
        inside = Path(folder).relative_to(base)
        for name in sorted(files):
            if _is_test(name, runner.kind, inside) and not any(own in name for own in _OWN_TESTS):
                return Path(folder, name)
        looked += len(files)
        if looked > 5_000:
            break
    return None


def place(root: Path, runner: Runner, sample: Path, mistake: Mistake) -> tuple[str, str] | None:
    """Where the test of a mistake goes, and the command that runs only it."""
    tag = uuid.uuid4().hex[:8]
    folder = sample.parent
    if runner.kind in ("pytest", "unittest"):
        name = f"test_harness_second_look_{tag}.py"
    elif runner.kind == "go":
        folder = (root / mistake.file).parent
        name = f"harness_second_look_{tag}_test.go"
    elif runner.kind == "node":
        name = f"harness-second-look-{tag}.test{_module_suffix(mistake.test, sample)}"
    else:
        name = f"harness-second-look-{tag}{''.join(sample.suffixes[-2:])}"
    path = folder / name
    base = root / runner.folder
    if not folder.resolve().is_relative_to(base.resolve()) or not folder.is_dir():
        return None
    inside = shlex.quote(path.relative_to(base).as_posix())
    if runner.kind == "go":
        names = re.findall(r"^func (Test\w*)\(", mistake.test, re.M)
        if not names:
            return None
        package = shlex.quote("./" + folder.relative_to(base).as_posix())
        command = f"{runner.program} -run '^({'|'.join(names)})$' {package}"
    else:
        command = f"{runner.program} {inside}"
    if runner.folder:
        command = f"cd {runner.folder} && {command}"
    return path.relative_to(root).as_posix(), command


def _module_suffix(test: str, sample: Path) -> str:
    """.mjs for a test that imports, .cjs for one that requires. Otherwise as the sample does it."""
    imports = re.search(r"^\s*(?:import|export)\b", test, re.M) is not None
    requires = re.search(r"\brequire\s*\(", test) is not None
    if imports != requires:
        return ".mjs" if imports else ".cjs"
    if sample.suffix in (".mjs", ".cjs"):
        return sample.suffix
    with suppress(OSError):
        if re.search(r"^\s*import\b", sample.read_text("utf-8", "replace"), re.M):
            return ".mjs"
    return ".cjs"


def read_review(text: str, task: str, kind: str = "pytest") -> Review:
    """The complaints in an answer. Any other form says nothing.

    Only a complaint that rests on words of the task and comes with a fair test may be proven.
    """
    start = text.find("{")
    try:
        entries = json.JSONDecoder().raw_decode(text[start:])[0]["mistakes"] if start >= 0 else []
        found = [
            Mistake(
                str(e["file"]),
                int(e["line"]),
                _one_line(str(e["what"]), 200),
                str(e.get("test") or ""),
                str(e.get("asked") or ""),
                _level(e.get("severity")),
                _level(e.get("confidence")),
                _one_line(str(e.get("evidence") or ""), 300),
            )
            for e in entries[:_MAX_MISTAKES]
            if str(e["what"]).strip()
        ]
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        return Review([], [])
    to_test, doubts = [], []
    for mistake in found:
        why = test_problem(mistake, task, kind)
        if why:
            doubts.append(mistake._replace(why_not=why))
        else:
            to_test.append(mistake)
    return Review(to_test, doubts)


def read_mistakes(text: str, task: str, kind: str = "pytest") -> list[Mistake]:
    """The complaints in an answer that a test may prove."""
    return read_review(text, task, kind).to_test


def _level(value: object) -> str:
    """high, medium or low. A number from 0 to 1 counts too."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return "high" if value >= 0.75 else "medium" if value >= 0.4 else "low"
    word = str(value or "").strip().lower()
    return word if word in _SEVERITIES else "medium"


def _one_line(text: str, length: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= length else text[: length - 3].rsplit(" ", 1)[0] + "..."


# ------------------------------------------------------------------------- what makes a test fair


def test_problem(mistake: Mistake, task: str, kind: str) -> str:
    """Why the test of a complaint cannot prove it, or nothing."""
    test = mistake.test
    if not test.strip():
        return "it came without a test"
    if len(test) > _MAX_TEST_CHARS:
        return "its test is too long"
    if quote_in(task, mistake.asked) is None:
        return "the task does not ask for it"  # its test would invent what is wanted
    if _always_the_same(test, kind):
        return "its test checks nothing"
    return ""


def _always_the_same(test: str, kind: str) -> bool:
    """Whether a check in the test can only pass or only fail, whatever the code does."""
    if kind in ("pytest", "unittest"):
        return _python_fixed(test)
    if kind == "go":
        return re.search(r"^\s*if (?:true|false)\s*\{", test, re.M) is not None
    return _js_fixed(test)


def _python_fixed(test: str) -> bool:
    try:
        tree = ast.parse(test)
    except SyntaxError:
        return False  # it fails to load, which proves nothing either
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert) and _fixed(node.test):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr.startswith("assert"):
            args = node.args
            if len(args) == 1 and _literal(args[0]):
                return True
            if len(args) >= 2 and _same_or_literal(args[0], args[1]):
                return True
    return False


def _fixed(expr: ast.expr) -> bool:
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        return _fixed(expr.operand)
    if isinstance(expr, ast.Compare) and len(expr.ops) == 1:
        return _same_or_literal(expr.left, expr.comparators[0])
    return _literal(expr)


def _same_or_literal(left: ast.expr, right: ast.expr) -> bool:
    return ast.dump(left) == ast.dump(right) or (_literal(left) and _literal(right))


def _literal(expr: ast.expr) -> bool:
    try:
        ast.literal_eval(expr)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return False
    return True


_JS_LITERAL_RE = re.compile(r"""(?:true|false|null|undefined|NaN|-?\d[\d_.eE+-]*|'[^']*'|"[^"]*"|`[^`$]*`|\[\]|\{\})""")
_JS_CHECK_RE = re.compile(r"\b(expect|assert(?:\.\w+)?)\s*\(")


def _js_fixed(test: str) -> bool:
    for found in _JS_CHECK_RE.finditer(test):
        args, end = _js_arguments(test, found.end())
        if found[1] == "expect":
            matcher = re.match(r"\s*\)\s*(?:\.not)?\.\s*\w+\s*\(", test[end:])
            if matcher is None or len(args) != 1:
                continue
            expected, _ = _js_arguments(test, end + matcher.end())
            subject = args[0]
            if _JS_LITERAL_RE.fullmatch(subject) and (not expected or _JS_LITERAL_RE.fullmatch(expected[0])):
                return True
            if expected and _same_js(subject, expected[0]):
                return True
        elif found[1] in ("assert", "assert.ok", "assert.equal", "assert.strictEqual", "assert.deepEqual",
                          "assert.deepStrictEqual", "assert.notEqual", "assert.notStrictEqual"):  # fmt: skip
            if len(args) == 1 and _JS_LITERAL_RE.fullmatch(args[0]):
                return True
            if len(args) >= 2 and (_same_js(args[0], args[1]) or all(_JS_LITERAL_RE.fullmatch(a) for a in args[:2])):
                return True
    return False


def _same_js(left: str, right: str) -> bool:
    return "".join(left.split()) == "".join(right.split())


def _js_arguments(text: str, at: int) -> tuple[list[str], int]:
    """The arguments of a call whose `(` ends just before `at`, and where its `)` is."""
    args, depth, start, quote, i = [], 0, at, "", at
    while i < len(text):
        char = text[i]
        if quote:
            if char == "\\":
                i += 1
            elif char == quote:
                quote = ""
        elif char in "'\"`":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                if text[start:i].strip():
                    args.append(text[start:i].strip())
                return args, i
            depth -= 1
        elif char == "," and depth == 0:
            args.append(text[start:i].strip())
            start = i + 1
        i += 1
    return args, len(text)


_JS_IMPORT_RE = re.compile(r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)(['"])([^'"\n]+)\1""")
_NODE_OWN = frozenset(
    "assert async_hooks buffer child_process crypto dns events fs http https module net os path perf_hooks "
    "process querystring readline stream string_decoder test timers tty url util vm worker_threads zlib".split()
)


def missing_import(root: Path, name: str, test: str) -> str:
    """For a JavaScript test at `name`: something it imports that does not exist, or nothing."""
    if not re.search(r"\.[cm]?[jt]sx?$", name):
        return ""
    folder = (root / name).parent
    for _, wanted in _JS_IMPORT_RE.findall(test):
        if wanted.startswith("node:"):
            continue
        if wanted.startswith((".", "/")):
            target = (folder / wanted) if wanted.startswith(".") else Path(wanted)
            ends = ("", ".js", ".mjs", ".cjs", ".ts", ".json", "/index.js", "/index.ts")
            if not any(Path(f"{target}{end}").is_file() for end in ends):
                return wanted
            continue
        parts = wanted.split("/")
        package = "/".join(parts[:2]) if wanted.startswith("@") else parts[0]
        if package in _NODE_OWN:
            continue
        here = folder
        while not (here / "node_modules" / package).exists():
            if here == root or here == here.parent:
                return wanted
            here = here.parent
    return ""


def _why_it_proves_nothing(result: CheckResult) -> str:
    """A test that could not even load is told apart from one that never ran at all."""
    if result.ran or result.status is TestStatus.COULD_NOT_START:
        return "its test did not load"
    return "its test did not run"


def proves(result: CheckResult, runner: Runner) -> bool:
    """Whether the test ran and failed, and not only failed to start."""
    if not result.ran or result.ok:
        return False
    said = "\n".join([*result.failing, result.first_error, *result.errors.values()])
    if _NOT_LOADED_RE.search(said):
        return False
    if runner.kind == "node":
        # A file that could not load fails as a whole, under its own name
        names = [*result.failing, *_NODE_FAILED_RE.findall(said)]
        return any(not re.search(r"\.[cm]?[jt]s$", name.strip()) and name.strip() != "failing tests:" for name in names)
    if not result.failing:
        return False
    return runner.kind != "pytest" or any("::" in name for name in result.failing)


def diff_of(changed: list[tuple[str, bytes | None, bytes | None]]) -> str:
    """The changes as one diff. From a long one, the largest parts."""
    hunks: list[tuple[str, list[str]]] = []
    for name, before, after in changed:
        if Path(name).suffix.lower() not in CODE_SUFFIXES:
            continue
        old, new = ((data or b"").decode("utf-8", "replace").splitlines() for data in (before, after))
        current: list[str] = []
        for line in list(difflib.unified_diff(old, new, lineterm="", n=3))[2:]:
            if line.startswith("@@"):
                current = [line]
                hunks.append((name, current))
            else:
                current.append(line)
    chosen, lines, chars = set(), 0, 0
    for at in sorted(range(len(hunks)), key=lambda i: -len(hunks[i][1])):
        del hunks[at][1][_MAX_DIFF_LINES - 1 :]  # one huge part is cut, not left out
        part = hunks[at][1]
        size = sum(len(line) + 1 for line in part)
        if lines + len(part) <= _MAX_DIFF_LINES and chars + size <= _MAX_DIFF_CHARS:
            chosen.add(at)
            lines, chars = lines + len(part), chars + size
    out: list[str] = []
    named = ""
    for at, (name, part) in enumerate(hunks):
        if at not in chosen:
            continue
        if name != named:
            out.append(f"--- {name}")
            named = name
        out += part
    return SecretScrubber.scrub("\n".join(out))


def prompt_for(task: str, diff: str, root: Path, sample: Path, tests: str = "") -> str:
    text = sample.read_text("utf-8", "replace")[:_SAMPLE_CHARS]
    return PROMPT.format(
        task=task,
        diff=diff,
        tests=f"Test results: {SecretScrubber.scrub(tests)}\n" if tests else "",
        sample_name=sample.relative_to(root).as_posix(),
        sample=SecretScrubber.scrub(text),
    )


async def ask_plain(
    adapter: BaseProviderAdapter,
    session: SessionInfo,
    prompt: str,
    shape: dict,
    tokens: int,
    cancel: asyncio.Event,
    context_length: int | None = None,
) -> str:
    """One request with nothing but `prompt`, without tools. Empty means that it did not work."""
    dialect = ModelDialectRegistry.detect(session.active_model_id)
    room = (context_length or 1_000_000) - len(prompt) // 3 - 256
    quick = ModelDialectRegistry.build_reasoning_extra_body(
        session.active_model_id, session.reasoning_mode, reasoning_level="off"
    )
    for asked in ({"response_format": shape}, {}):  # not every server knows the first
        request = ProviderRequest(
            model_id=session.active_model_id,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=max(512, min(tokens, room)),
            dialect=dialect,
            extra_body={**quick, **asked},
            session_id=session.id,
        )
        written: list[str] = []
        stream = adapter.stream_chat(request, cancel)
        try:
            async with aclosing(until_cancelled(stream, cancel)) as chunks:
                async for chunk in chunks:
                    written.append(chunk.content_delta)
        except ProviderError:
            continue
        answer = "".join(written)
        return parse_model_output(answer, dialect=dialect).content or answer
    return ""


# ------------------------------------------------------------------------- what is said


def repair_text(proofs: Sequence[Proof]) -> tuple[str, str]:
    """For the user, and for the model: what a second look has proven. Each test goes along."""
    where = "; ".join(proof.mistake.where for proof in proofs)
    said = f"A second look found {'a mistake' if len(proofs) == 1 else f'{len(proofs)} mistakes'} in {where}"
    parts = [said]
    for proof in proofs:
        error = proof.result.first_error.strip().rsplit("\n", 1)[-1]
        parts.append(f"This small test fails ({error}):\n```\n{proof.mistake.test.strip()}\n```")
    return said, "\n".join(parts)


def doubts_event(doubts: Sequence[Mistake]) -> StreamEvent | None:
    """Doubts that no test proves. The user sees them, the model is not asked to repair them."""
    if not doubts:
        return None
    count = "1 doubt" if len(doubts) == 1 else f"{len(doubts)} doubts"
    lines = [
        f"- {d.where} ({d.severity}, {d.confidence} confidence). Not proven: {d.why_not or 'its test did not fail'}."
        + (f" {d.evidence}" if d.evidence else "")
        for d in doubts
    ]
    data = {
        "good": True,
        "outcome": "not_checked",
        "for_user": f"A second look has {count} that no test proves",
        "detail": SecretScrubber.scrub("\n".join(lines)),
    }
    return StreamEvent(type="test_check", data=data)


# ------------------------------------------------------------------------- one look


class Look(NamedTuple):
    proofs: list[Proof]
    doubts: list[Mistake]


class Reviewer:
    """Asks for a second look and runs the test of each complaint, which is in the project only for that."""

    def __init__(
        self, terminal: PtyTerminalRunner, layout: WorkspaceLayout, *, terminal_mode: TerminalMode | None = None
    ) -> None:
        self.terminal = terminal
        self.layout = layout
        self.terminal_mode = terminal_mode  # in place of the session's, as for the tests after an answer

    def _session(self, session: SessionInfo) -> SessionInfo:
        if self.terminal_mode is None:
            return session
        return session.model_copy(update={"terminal_mode": self.terminal_mode})

    async def command(self, session: SessionInfo, checking: AnswerTests | None = None) -> str:
        """The test command of an answer: the one its tests run with, or one that may run without a question."""
        if checking is not None and checking.command is not None:
            return checking.command
        session = self._session(session)
        root = Path(session.workspace_root)
        found = await asyncio.to_thread(find_test_command, root)
        return found if found and self._may_run(session, found) else ""

    @staticmethod
    def _may_run(session: SessionInfo, command: str) -> bool:
        root = Path(session.workspace_root)
        rules = TerminalPolicyEngine.evaluate(command, root, root, session.terminal_mode)
        return rules.allowed and not rules.requires_approval

    async def look(
        self,
        adapter: BaseProviderAdapter,
        session: SessionInfo,
        *,
        task: str,
        diff: str,
        runner: Runner,
        sample: Path,
        cancel: asyncio.Event,
        tests: str = "",
        context_length: int | None = None,
        ask_rules: bool = False,
    ) -> Look:
        """Ask once, and run the test of each complaint. Only a test that ran and failed proves one."""
        root = self.layout.workspace_root
        prompt = prompt_for(task, diff, root, sample, tests)
        answer = await ask_plain(adapter, session, prompt, SHAPE, _ANSWER_TOKENS, cancel, context_length)
        review = read_review(answer, task, runner.kind)
        proofs, doubts = [], list(review.doubts)
        for mistake in review.to_test:
            if cancel.is_set():
                break
            placed = place(root, runner, sample, mistake)
            why = await self._why_not(session, placed, mistake, ask_rules)
            if why or placed is None:
                doubts.append(mistake._replace(why_not=why))
                continue
            result = await self.run_one(session, placed, mistake.test, cancel)
            if proves(result, runner):
                proofs.append(Proof(mistake, placed, result))
            elif not (result.ran and result.ok):  # a test that passes speaks against it
                doubts.append(mistake._replace(why_not=_why_it_proves_nothing(result)))
        return Look(proofs, doubts)

    async def _why_not(
        self, session: SessionInfo, placed: tuple[str, str] | None, mistake: Mistake, ask_rules: bool
    ) -> str:
        """Why the test of a complaint does not run, or nothing."""
        if placed is None:
            return "its test has no place in the project"
        if wanted := missing_import(self.layout.workspace_root, placed[0], mistake.test):
            return f"its test imports {wanted}, which does not exist"
        if ask_rules and not self._may_run(self._session(session), placed[1]):
            return "its test would need a yes to run"
        if not await self.may_write(session, placed[0], mistake.test):
            return "its test was not allowed"
        return ""

    async def may_write(self, session: SessionInfo, name: str, text: str) -> bool:
        """The test is code of the model that runs, so it is asked for like any other edit."""
        session = self._session(session)
        root = self.layout.workspace_root
        diff = "".join(f"+{line}\n" for line in text.splitlines())
        asked = await self.terminal.permissions.authorize_edit(
            session.id, root, root / name, f"+++ {name} (a test that is removed again)\n{diff}", session.terminal_mode
        )
        return asked.allowed

    async def run_one(self, session: SessionInfo, placed: tuple[str, str], text: str, cancel: asyncio.Event) -> CheckResult:
        """Run the one test of a second look. The file is in the project only for this."""
        name, command = placed
        session = self._session(session)
        try:
            remove_test(self.layout, session.id)  # one that a crash left behind
            write_test(self.layout, session.id, name, text)
            return await run_check(self.terminal, session, command, timeout_s=_TEST_SECONDS, cancel_event=cancel)
        except OSError:
            return CheckResult(command=command, ran=False, ok=False)
        finally:
            remove_test(self.layout, session.id)


# ------------------------------------------------------------------------- the test file


def _marker(layout: WorkspaceLayout, session_id: str) -> Path:
    return layout.sessions_dir / session_id / "second-look.json"


def write_test(layout: WorkspaceLayout, session_id: str, name: str, text: str) -> None:
    """Put the test into the project. It is noted first, so that it is removed even after a crash."""
    data = text.encode("utf-8", "replace")
    marker = _marker(layout, session_id)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"file": name, "digest": digest(data)}), encoding="utf-8")
    with open(layout.workspace_root / name, "xb") as out:  # never over a file of the user
        out.write(data)


def remove_test(layout: WorkspaceLayout, session_id: str) -> None:
    """Take the test out again, if it is still the one the app wrote."""
    marker = _marker(layout, session_id)
    with suppress(OSError, ValueError, KeyError):
        noted: dict[str, Any] = json.loads(marker.read_text(encoding="utf-8"))
        path = layout.workspace_root / noted["file"]
        if path.is_file() and digest(path.read_bytes()) == noted["digest"]:
            path.unlink()
            for compiled in (path.parent / "__pycache__").glob(f"{path.stem}.*"):
                compiled.unlink()
        marker.unlink()


def clean_up(layout: WorkspaceLayout, session_id: str) -> None:
    """After a crash in the middle of a second look: the test goes, and a half repair is undone."""
    remove_test(layout, session_id)
    changes = TaskChanges(layout, session_id)
    if "look" in changes.data:
        changes.bring_back(changes.data.pop("look"))
        changes.save()
