"""Find the command that runs a project's tests, without starting anything of the project."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path

from harnass.engine.prompt import _IGNORED_SCAN_DIRS, _PRIMARY_CODE_EXTENSIONS, _blocked_non_code_roots
from harnass.tools.pty_runner import find_python_environment


# Only the languages whose tests the app knows how to start. Files of one group are tested together
_LANGUAGES = {
    suffix: language
    for language, suffixes in {
        "Python": ".py .pyi",
        "JavaScript": ".js .jsx .mjs .cjs .ts .tsx .mts .cts .vue .svelte .astro",
        "Rust": ".rs",
        "Go": ".go",
    }.items()
    for suffix in suffixes.split()
}
_MAX_FILES = 20_000
# Folder names from the project end up in a command, so only plain ones are used
_PLAIN_NAME_RE = re.compile(r"\w[\w.-]{0,30}")
_PYTHON_TEST_RE = re.compile(r"test_.*\.py|.*_test\.py")
_JS_TEST_RE = re.compile(r".*\.(?:test|spec)\.\w+")
# What `node --test` runs by itself when it is given no files
_NODE_SUFFIXES = (".js", ".mjs", ".cjs")
_NODE_DEFAULT_RE = re.compile(r"(?:.*[.\-_]test|test-.*|test)\.[mc]?js")
_NODE_PATH_RE = re.compile(r"\w[\w./-]*")
_IMPORT_RE = re.compile(
    r"""(?:\brequire\s*\(\s*|\bimport\s*\(\s*|\bfrom\s+|^\s*import\s+)(['"])([^'"\n]+)\1""", re.MULTILINE
)
_NODE_BUILTINS = frozenset(
    "assert async_hooks buffer child_process cluster console constants crypto dgram diagnostics_channel dns domain "
    "events fs http http2 https inspector module net os path perf_hooks process punycode querystring readline repl "
    "stream string_decoder sys timers tls trace_events tty url util v8 vm wasi worker_threads zlib".split()
)


def find_test_command(root: Path, *, allow_cold_cargo: bool = False) -> str:
    """Return the command that runs the tests, or nothing if none is sure to start.

    It is for the language with the most code files. A second language that clearly has tests of
    its own is added. Many projects are really two, such as `backend` and `frontend`, so the
    folders count too.
    """
    root = Path(root).expanduser().resolve()
    files = [] if root in _blocked_non_code_roots() else _code_files(root)
    if not files:
        return ""
    counts = Counter(_LANGUAGES.get(f.suffix.lower(), f.suffix.lower()) for f in files)
    folders = Counter(f.parts[0] for f in files if len(f.parts) > 1)
    places = ["", *(name for name, _ in folders.most_common() if _PLAIN_NAME_RE.fullmatch(name))]

    chosen: list[tuple[str, str]] = []  # folder and command
    for rank, (language, _) in enumerate(counts.most_common()):
        if found := _command_for(
            language,
            root,
            places,
            files,
            needs_tests=bool(chosen),
            allow_cold_cargo=allow_cold_cargo,
        ):
            chosen.append(found)
        elif rank == 0 and _has_make_test(root / "Makefile") and shutil.which("make"):
            return "make test"  # the project's own way, when the app knows no other
        if len(chosen) == 2:
            break
    if not chosen:
        usable = _has_make_test(root / "Makefile") and shutil.which("make")
        return "make test" if usable else ""
    if len(chosen) == 1:
        folder, command = chosen[0]
        return f"cd {folder} && {command}" if folder else command
    # In brackets, so that the second part does not start in the first one's folder
    return " && ".join(f"(cd {folder} && {command})" if folder else command for folder, command in chosen)


def _command_for(
    language: str,
    root: Path,
    places: list[str],
    files: list[Path],
    *,
    needs_tests: bool,
    allow_cold_cargo: bool = False,
) -> tuple[str, str] | None:
    for folder in places:
        place = root / folder
        here = [f.relative_to(folder) for f in files if not folder or f.parts[0] == folder]
        here = [f for f in here if _LANGUAGES.get(f.suffix.lower()) == language]
        if not here:
            continue
        command = ""
        if language == "Python":
            command = _python_tests(root, place, here)
        elif language == "JavaScript":
            if not needs_tests or any(_JS_TEST_RE.fullmatch(f.name) or "__tests__" in f.parts for f in here):
                command = _npm_tests(root, place)
            # The tests folder of a project is not a project, and a test script of its own comes first
            if not command and folder not in ("test", "tests") and not (_test_script(place) or _test_script(root)):
                command = _node_tests(root, place, here)
        elif language == "Rust":
            # A `target` folder means that it was built here before, so nothing has to be downloaded.
            # In benchmark mode we also allow a cold `cargo test` when test files/annotations exist.
            has_tests = any("#[test]" in _text(place / f) for f in here[:200]) or (place / "tests").is_dir()
            cargo_ready = (place / "target").is_dir() or (allow_cold_cargo and has_tests)
            if (place / "Cargo.toml").is_file() and cargo_ready and (not needs_tests or has_tests):
                command = "cargo test -q" if shutil.which("cargo") else ""
        elif language == "Go" and any(f.name.endswith("_test.go") for f in here):
            command = "go test ./..." if (place / "go.mod").is_file() and shutil.which("go") else ""
        if command:
            return folder, command
    return None


def _code_files(root: Path) -> list[Path]:
    """List the code files by their path in the project, up to a limit that keeps this quick."""
    found: list[Path] = []
    seen = 0
    for folder, folders, names in os.walk(root):
        folders[:] = sorted(f for f in folders if f not in _IGNORED_SCAN_DIRS and not f.startswith("."))
        inside = Path(folder).relative_to(root)
        found += [inside / n for n in names if Path(n).suffix.lower() in _PRIMARY_CODE_EXTENSIONS]
        seen += len(names)
        if seen > _MAX_FILES:
            break
    return found


def _has_make_test(makefile: Path) -> bool:
    return bool(re.search(r"^test\s*:(?!=)", _text(makefile), re.MULTILINE))


def _npm_tests(root: Path, place: Path) -> str:
    try:
        package = json.loads((place / "package.json").read_text(encoding="utf-8"))
        script = str(package["scripts"]["test"])
        needs = package.get("dependencies") or package.get("devDependencies")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""
    # "no test specified" is what `npm init` writes, and a watcher never ends
    if not script or "no test specified" in script or "watch" in script or not shutil.which("npm"):
        return ""
    if needs and not any((p / "node_modules").is_dir() for p in (place, root)):
        return ""
    # Vitest waits for changes unless it is told to run once
    once = script.split()[0] == "vitest" and not {"run", "--run"} & set(script.split())
    return "npm test -- --run" if once else "npm test"


def _test_script(place: Path) -> str:
    """The test script of `package.json`, without the one that `npm init` writes."""
    try:
        script = str(json.loads((place / "package.json").read_text(encoding="utf-8"))["scripts"]["test"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return "" if "no test specified" in script else script.strip()


def _node_tests(root: Path, place: Path, files: list[Path]) -> str:
    """`node --test` for tests written with what comes with Node, when every package they load is there."""
    scripts = [f for f in files if f.suffix.lower() in _NODE_SUFFIXES]
    usual = [f for f in scripts if _NODE_DEFAULT_RE.fullmatch(f.name) or "test" in f.parts[:-1]]
    named = [f for f in scripts if ".spec." in f.name.lower() or "tests" in f.parts[:-1]]
    imports = {f: _imports(place / f) for f in dict.fromkeys([*usual, *named])}
    tests = [f for f, names in imports.items() if any(_is_node_test(name) for name in names)]
    if not tests or not shutil.which("node") or not _packages_there(root, place, tests):
        return ""
    if set(tests) == set(usual):
        return "node --test"  # Node finds them itself, also the ones that are written later
    paths = [f.as_posix() for f in tests if _NODE_PATH_RE.fullmatch(f.as_posix())]
    return f"node --test {' '.join(sorted(paths))}" if paths else ""


def _imports(path: Path) -> list[str]:
    return [found[2] for found in _IMPORT_RE.finditer(_text(path))]


def _is_node_test(name: str) -> bool:
    return name == "node:test" or name.split("/")[0] in ("assert", "node:assert")


def _packages_there(root: Path, place: Path, tests: list[Path]) -> bool:
    """Whether every package that the tests load, also through the project's own files, is installed."""
    todo, seen = [(place / f).resolve() for f in tests], set()
    while todo and len(seen) < 300:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        for name in _imports(path):
            if name.startswith((".", "/")):
                todo += [p for p in _local_file(path.parent / name) if p.is_relative_to(root)]
            elif not name.startswith(("node:", "#")) and name.split("/")[0] not in _NODE_BUILTINS:
                package = "/".join(name.split("/")[: 2 if name.startswith("@") else 1])
                folders = [place, *place.parents]
                folders = folders[: folders.index(root) + 1] if root in folders else [place]
                if not any((folder / "node_modules" / package).is_dir() for folder in folders):
                    return False
    return True


def _local_file(path: Path) -> list[Path]:
    """The file that an import such as `./calc` means, as Node looks for it."""
    tries = [path, *(path.with_name(path.name + s) for s in _NODE_SUFFIXES), path / "index.js"]
    return [p.resolve() for p in tries if p.is_file()][:1]


def _python_tests(root: Path, place: Path, files: list[Path]) -> str:
    tests = [f for f in files if _PYTHON_TEST_RE.fullmatch(f.name)]
    near = [f for f in tests if len(f.parts) == 1 or f.parts[0] in ("test", "tests")]
    if not near and not (tests and _names_pytest(place)):
        return ""
    python, has_pytest = _python_of(root, place)
    if has_pytest:
        return f"{python} -m pytest -q"
    first = next((f for f in near if f.name.startswith("test_")), None)
    if not python or first is None or "unittest" not in _text(place / first):
        return ""
    in_package = len(first.parts) == 1 or (place / first.parts[0] / "__init__.py").exists()
    return f"{python} -m unittest" + ("" if in_package else f" discover {first.parts[0]}")


def _names_pytest(place: Path) -> bool:
    return (
        any((place / name).exists() for name in ("pytest.ini", "conftest.py"))
        or "pytest" in _text(place / "pyproject.toml")
        or "pytest" in _text(place / "setup.cfg")
        or "pytest" in _text(place / "tox.ini")
    )


def _text(path: Path) -> str:
    try:
        with path.open(encoding="utf-8", errors="replace") as file:
            return file.read(50_000)
    except OSError:
        return ""


def _python_of(root: Path, place: Path) -> tuple[str, bool]:
    """Return how to call the Python that tests this part, and whether it has pytest.

    The terminal puts the `.venv` of the folder it starts in first on the PATH, so there it is
    just `python`. The `.venv` of a sub-folder has to be named.
    """
    if place != root and (own := find_python_environment(place)):
        py_rel = f"{own.name}/Scripts/python.exe" if (own / "Scripts" / "python.exe").is_file() else f"{own.name}/bin/python"
        return py_rel, _has_pytest(own)
    if environment := find_python_environment(root):
        return "python", _has_pytest(environment)
    python = shutil.which("python3") or shutil.which("python")
    if python is None or Path(python).absolute().is_relative_to(root):
        return "", False
    check = "import importlib.util, sys; sys.exit(importlib.util.find_spec('pytest') is None)"
    try:
        import tempfile

        cwd = tempfile.gettempdir() if os.name == "nt" else "/"
        done = subprocess.run([python, "-c", check], cwd=cwd, capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return Path(python).name, False
    return Path(python).name, done.returncode == 0


def _has_pytest(environment: Path) -> bool:
    return any(environment.glob("lib/python3*/site-packages/pytest")) or (
        environment / "Lib" / "site-packages" / "pytest"
    ).exists()


def find_style_tools(root: Path) -> str:
    """Return a concise one-line summary of detected repo lint/format tools, or empty string."""
    tools: list[str] = []
    if any((root / name).is_file() for name in (".venv/bin/ruff", ".venv/Scripts/ruff.exe")) or (
        "[tool.ruff" in _text(root / "pyproject.toml")
    ):
        tools.append("ruff")
    if any((root / name).is_file() for name in (".venv/bin/black", ".venv/Scripts/black.exe")) or (
        "[tool.black" in _text(root / "pyproject.toml")
    ):
        tools.append("black")
    for label, paths in (
        ("tsc", ("node_modules/.bin/tsc", "node_modules/.bin/tsc.cmd")),
        ("eslint", ("node_modules/.bin/eslint", "node_modules/.bin/eslint.cmd")),
        ("prettier", ("node_modules/.bin/prettier", "node_modules/.bin/prettier.cmd")),
    ):
        if any((root / p).is_file() for p in paths):
            tools.append(label)
    if (root / "Cargo.toml").is_file():
        tools.append("rustfmt")
    if (root / "go.mod").is_file():
        tools.append("gofmt")
    if not tools:
        return ""
    return f"Style tools: {', '.join(tools)}."


_MAX_STATED_BYTES = 200_000


def stated_by_project(root: Path) -> str:
    """What the project already says about itself: its AGENTS.md (or CLAUDE.md) and the report of its Graphify map.

    A memory that only repeats this is not kept, because the model gets it from there.
    """
    from harnass.engine.session_start import read_project_notes

    parts: list[str] = []
    notes = read_project_notes(root)
    if notes is not None:
        parts.append(notes.text)
    try:
        with (root / "graphify-out" / "GRAPH_REPORT.md").open(encoding="utf-8", errors="replace") as file:
            parts.append(file.read(_MAX_STATED_BYTES))
    except OSError:
        pass
    return "\n".join(parts)
