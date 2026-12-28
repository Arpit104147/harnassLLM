"""Programs that only check a project run by themselves. With some options, they write or delete files, too."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

from harnass.permissions.protected import full_path

# Parts of the names of options that write, for pytest and its many plugins. `--basetemp` even deletes the folder first
_PYTEST_WRITES_RE = re.compile(
    r"temp|junit|html|xml|json|report|save|store|storage|record|update|regen|generate|write|out(?:put|file|dir)?\b|-out|log-file"
    r"|snapshot|paste|debug|override|clear|clean|delete|remove|svg|profile|allure|export|dump|artifact|download"
)
_PYTEST_HARMLESS_RE = re.compile(
    r"--(?:cache-show|cache-clear|doctest-report|no-cov-on-fail|show-capture|cov-report=(?:term(?:-missing)?(?::skip-covered)?|)|timeout.*)(?:=.*)?"
)
# What `-o name=value` may change for one run, because it writes nothing
_PYTEST_SETTINGS = frozenset(
    "asyncio_mode console_output_style faulthandler_timeout filterwarnings log_cli log_cli_level log_level markers minversion "
    "norecursedirs python_classes python_files python_functions pythonpath testpaths timeout xfail_strict".split()
)
_TSC_WRITES = frozenset(
    "--build -b --init --generatetrace --generatecpuprofile --tsbuildinfofile --incremental --composite --watch -w".split()
)


def _pytest_writes(args: list[str]) -> str | None:
    at = 0
    while at < len(args):
        arg = args[at]
        if arg.startswith("@"):
            return arg  # more options, from a file
        setting = None
        if arg in ("-o", "--override-ini"):
            at += 1
            setting = args[at] if at < len(args) else ""
        elif arg.startswith("--override-ini="):
            setting = arg.partition("=")[2]
        elif arg.startswith("-o"):
            setting = arg[2:]
        if setting is not None:
            name, _, value = setting.partition("=")
            if name == "addopts":  # options once more
                try:
                    if inner := _pytest_writes(shlex.split(value)):
                        return inner
                except ValueError:
                    return arg
            elif name.strip() not in _PYTEST_SETTINGS:
                return f"-o {setting}"
        elif arg == "--cov-report" and (args[at + 1 :] or [""])[0].startswith("term"):
            at += 1
        elif arg.startswith("--") and _PYTEST_WRITES_RE.search(arg.partition("=")[0]) and not _PYTEST_HARMLESS_RE.fullmatch(arg):
            return arg
        at += 1
    return None


def _ruff_writes(args: list[str]) -> str | None:
    for at, arg in enumerate(args):
        if arg.startswith(("--fix", "--add-", "--output-file", "--cache-dir", "--watch")):
            return arg
        if re.match(r"-[a-zA-Z]*[ow]", arg):
            return arg
        if arg.startswith("--config"):  # a file, or a setting such as `fix=true`
            value = arg.partition("=")[2] if arg.startswith("--config=") else (args[at + 1 :] or [""])[0]
            if "=" in value:
                return f"--config {value}"
    return None


def _tsc_writes(args: list[str]) -> str | None:
    names = [a.lower() for a in args]
    if "--noemit" not in names:
        return "without --noEmit"
    if any(a == "--noemit" and b == "false" for a, b in zip(names, names[1:], strict=False)):
        return "--noEmit false"
    return next((a for a, name in zip(args, names, strict=True) if name in _TSC_WRITES or name.startswith("@")), None)


def _npx_tsc(args: list[str], cwd: Path, workspace_root: Path) -> str | None:
    root, here = full_path(workspace_root), full_path(cwd)
    folders = [f for f in (here, *here.parents) if f == root or root in f.parents]
    if not any((f / "node_modules/.bin/tsc").exists() for f in folders):
        return "`npx tsc` would download a program first, because TypeScript is not installed in this project."
    return _why("tsc", _tsc_writes(args))


def _why(head: str, option: str | None) -> str | None:
    return f"`{head}` with `{option}` can write or delete files, or run for ever." if option else None


def only_checks(head: str, args: list[str], cwd: Path, workspace_root: Path) -> bool | str:
    """True for a program that only reads the project or runs its tests, and otherwise why it would do more.

    False means that this program is not one of them.
    """
    tests = None
    if head == "pytest":
        tests = args
    elif head in ("python", "python3") and args[:2] == ["-m", "pytest"] or (head == "uv" and args[:2] == ["run", "pytest"]):
        tests = args[2:]
    if tests is not None:
        return _why("pytest", _pytest_writes(tests)) or True
    if head in ("python", "python3") and args[:1] == ["-m"] and args[1:2] in (["unittest"], ["py_compile"]):
        return True
    if head == "cargo" and args[:1] in (["check"], ["test"]):
        return _why("cargo", next((a for a in args if a == "--config" or a.startswith("--config=")), None)) or True
    if head == "ruff" and args[:1] == ["check"]:
        return _why("ruff", _ruff_writes(args[1:])) or True
    if head == "node" and args[:1] == ["--check"]:  # checks the syntax and runs nothing
        return _why("node", next((a for a in args[1:] if a.startswith("-")), None)) or True
    if head == "npx" and args[:1] == ["tsc"]:
        return _npx_tsc(args[1:], cwd, workspace_root) or True
    if head == "tsc":
        return _why("tsc", _tsc_writes(args)) or True
    return head == "hostnamectl" and args in ([], ["status"])
