"""Looks over a finished task once more, with a fresh and short context.

A small model often sees a mistake in its own work when it only has to look at the changes. It also
sees mistakes that are not there. So a complaint counts only if it quotes the words of the task that
ask for something else, and if a small test proves it. The app checks both. The test is in the project
only while it runs.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import shlex
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any, NamedTuple

from harnass.engine import syntax_check
from harnass.engine.checks import CheckResult, _test_runs
from harnass.engine.research_checks import quote_in
from harnass.engine.task_changes import TaskChanges, digest
from harnass.scrubber import SecretScrubber
from harnass.storage import WorkspaceLayout

#: Set by the evals to compare with and without
OFF_ENV = "HARNASS_NO_SECOND_LOOK"
CODE_SUFFIXES = frozenset({".py", *syntax_check._TREE})
_MAX_DIFF_LINES = 300
_MAX_DIFF_CHARS = 12_000
_SAMPLE_CHARS = 1_200
_MAX_MISTAKES = 2
_MAX_TEST_CHARS = 4_000
_SKIPPED_FOLDERS = frozenset({".git", ".harness", "node_modules", ".venv", "venv", "__pycache__", "target", "dist"})
# A test that could not even start proves nothing
_NOT_LOADED_RE = re.compile(
    r"ImportError|ModuleNotFoundError|SyntaxError|NameError|ReferenceError|fixture '\w+' not found"
    r"|Cannot find (?:module|package)|Failed to (?:load|resolve)|Cannot use import|_FailedTest"
)

PROMPT = """You look over finished work. Name only real mistakes: a wrong result or a crash where the task asks for something else. Most finished work has none.

The task:
{task}

The changes:
```diff
{diff}
```

A test of this project ({sample_name}) begins like this:
```
{sample}
```

For each mistake, copy the exact words of the task that ask for something else, at least 4 words, and write the whole content of a small new test file in the same style that fails because of the mistake.
Answer only with JSON like this, with at most 2 entries, or with an empty list:
{{"mistakes": [{{"file": "...", "line": 1, "what": "...", "asked": "...", "test": "..."}}]}}"""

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
                            "asked": {"type": "string"},
                            "test": {"type": "string"},
                        },
                        "required": ["file", "line", "what", "asked", "test"],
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


class Runner(NamedTuple):
    """How to run one test file with the tool of the job's test command."""

    kind: str  # pytest, unittest, vitest, jest or go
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
        scripts = ""
        if re.match(r"(npm|pnpm|yarn)( run)? test\b", rest):
            with suppress(OSError, ValueError, AttributeError):
                scripts = json.loads((root / folder / "package.json").read_text("utf-8"))["scripts"]["test"]
        for kind, run in (("vitest", "vitest run"), ("jest", "jest")):
            if re.search(rf"\b{kind}\b", f"{rest} {scripts}") and (root / folder / "node_modules/.bin" / kind).exists():
                return Runner(kind, folder, f"node_modules/.bin/{run}")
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


def _is_test(name: str, kind: str) -> bool:
    if kind in ("pytest", "unittest"):
        return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))
    if kind == "go":
        return name.endswith("_test.go")
    return re.search(r"\.(test|spec)\.[cm]?[jt]sx?$", name) is not None


def find_sample(root: Path, runner: Runner) -> Path | None:
    """One of the project's tests, to show the style and where tests live."""
    looked = 0
    for folder, folders, files in os.walk(root / runner.folder):
        folders[:] = sorted(f for f in folders if f not in _SKIPPED_FOLDERS)
        for name in sorted(files):
            if _is_test(name, runner.kind) and "harness_second_look" not in name:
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


def read_mistakes(text: str, task: str) -> list[Mistake]:
    """The complaints in an answer that rest on words of the task. Any other form says nothing."""
    start = text.find("{")
    try:
        entries = json.JSONDecoder().raw_decode(text[start:])[0]["mistakes"] if start >= 0 else []
        return [
            Mistake(
                str(e["file"]), int(e["line"]), " ".join(str(e["what"]).split())[:200], str(e["test"]), str(e["asked"])
            )
            for e in entries
            if str(e.get("test", "")).strip()
            and len(str(e["test"])) <= _MAX_TEST_CHARS
            and quote_in(task, str(e["asked"])) is not None
        ][:_MAX_MISTAKES]
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def proves(result: CheckResult, runner: Runner) -> bool:
    """Whether the test ran and failed, and not only failed to start."""
    if not result.ran or result.ok or not result.failing:
        return False
    if runner.kind == "pytest" and not any("::" in name for name in result.failing):
        return False
    said = "\n".join([*result.failing, result.first_error, *result.errors.values()])
    return _NOT_LOADED_RE.search(said) is None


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


def prompt_for(task: str, diff: str, root: Path, sample: Path) -> str:
    text = sample.read_text("utf-8", "replace")[:_SAMPLE_CHARS]
    return PROMPT.format(
        task=task, diff=diff, sample_name=sample.relative_to(root).as_posix(), sample=SecretScrubber.scrub(text)
    )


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
