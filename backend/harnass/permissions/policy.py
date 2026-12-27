"""Sensitive path classification and 3-mode deterministic terminal rules.

The rules judge what a command does, using `shell_parse`, not how it is written. They are a
seat belt against mistakes and obvious harm. A script the user allows can still do anything,
so commands that are not clearly harmless always ask first.
"""

from __future__ import annotations

import fnmatch
import glob
import itertools
import os
import posixpath
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from harnass.config import TerminalMode
from harnass.permissions.shell_parse import ShellCommand, ShellWord, parse_shell


# --------------------------------------------------------------------------- protected files

_SENSITIVE_FILENAMES = frozenset(
    {
        ".envrc",
        ".netrc",
        ".npmrc",
        ".pypirc",
        ".pgpass",
        ".my.cnf",
        ".htpasswd",
        ".dockercfg",
        ".vault-token",
        ".git-credentials",
        "id_rsa",
        "id_dsa",
        "id_ed25519",
        "id_ecdsa",
        "shadow",
        "sudoers",
        "authorized_keys",
        "credentials",
    }
)
_SENSITIVE_DIR_MARKERS = (".ssh", ".gnupg", ".aws", ".kube", ".azure", ".password-store")
_SENSITIVE_PATH_ENDINGS = (
    (".docker", "config.json"),
    (".config", "gcloud"),
    (".config", "gh"),
    # This app's own keys, chats, extra tools and saved permissions
    ("local-harness", "settings.json"),
    ("local-harness", "mcp.json"),
    ("local-harness", "permissions.db"),
    ("local-harness", "sessions.db"),
    ("local-harness", "read_chats"),
)
_SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx")
_ENV_EXAMPLE_SUFFIXES = (".example", ".sample", ".template", ".dist")


def _full_path(path: Path) -> Path:
    """Fill in `~` and links. Text such as `~5` names no user and stays as it is, like in bash."""
    return Path(os.path.realpath(os.path.expanduser(path)))


def is_guarded_folder(path: Path, workspace_root: Path) -> bool:
    """Return True for folders in a project whose files change what the computer or the model does.

    A file in `.git/hooks` runs with the next commit, and `.harness` holds rules and skills.
    """
    try:
        inside = _full_path(path).relative_to(_full_path(workspace_root))
    except (OSError, ValueError):
        return False
    return any(part in (".git", ".harness", ".venv", "venv", "node_modules") for part in inside.parts)


def is_within_workspace(path: Path, workspace_root: Path) -> bool:
    """Return True if resolved `path` is inside or equal to `workspace_root`."""
    try:
        resolved_ws = _full_path(workspace_root)
        resolved_target = _full_path(path)
        return resolved_target == resolved_ws or resolved_ws in resolved_target.parents
    except OSError:
        return False


def _is_env_file(name: str) -> bool:
    if name.endswith(_ENV_EXAMPLE_SUFFIXES):
        return False
    return name.startswith((".env.", ".env-", ".env_")) or name.endswith(".env")


def is_sensitive_path(path: Path) -> bool:
    """Return True if `path` points to credentials, keys, `.env*`, or system secrets."""
    raw = str(path)
    expanded = os.path.expanduser(raw)
    name = path.name.lower()

    if name in _SENSITIVE_FILENAMES or _is_env_file(name):
        return True
    if name.endswith(_SENSITIVE_SUFFIXES):
        return True
    if ("credentials" in name or name.startswith("secrets.")) and name.endswith(
        (".json", ".yaml", ".yml", ".toml")
    ):
        return True

    parts = [p.lower() for p in Path(expanded).parts]
    if any(marker in parts for marker in _SENSITIVE_DIR_MARKERS):
        return True
    if any(pair in _SENSITIVE_PATH_ENDINGS for pair in itertools.pairwise(parts)):
        return True

    for sys_secret in ("/etc/shadow", "/etc/gshadow", "/etc/sudoers"):
        if expanded == sys_secret or raw == sys_secret or expanded.startswith("/etc/sudoers.d/"):
            return True
    return False


# Also finds `.env` inside a script argument such as `open('.env')`, or in `HEAD:.env`
_DOTENV_TOKEN_RE = re.compile(
    r"(?:^|[/'\"=\s,(:])(\.env(?:[.\-_][A-Za-z0-9_\-.]+)?)(?=$|[\s'\",;):])",
    re.IGNORECASE,
)


def _extract_path_candidates(tok: str) -> list[str]:
    """Return raw token plus embedded path values from `flag=path` or `-fpath` arguments."""
    candidates = [tok]
    if "=" in tok:
        val = tok.split("=", 1)[1]
        if val:
            candidates.append(val)
    if len(tok) > 2 and tok.startswith("-") and not tok.startswith("--"):
        tail = tok[2:]
        if (
            tail.startswith(("/", "~"))
            or ".." in Path(tail).parts
            or is_sensitive_path(Path(tail))
            or bool(_DOTENV_TOKEN_RE.search(tail))
        ):
            candidates.append(tail)
    if ":" in tok and not tok.startswith(("http://", "https://", ":(exclude)")):
        after_colon = tok.split(":", 1)[1]
        if after_colon:
            candidates.append(after_colon)
    return candidates


def _token_looks_sensitive(tok: str) -> bool:
    """Check if a command argument token (or embedded `flag=path`) references a sensitive path."""
    if tok.startswith(("--exclude=", "--ignore=", "!", ":!", ":(exclude)")):
        return False  # names a file pattern to leave out (not --exclude-dir)
    for cand in _extract_path_candidates(tok):
        lower = cand.lower()
        if any(
            marker in lower
            for marker in (
                "/.ssh",
                "~/.ssh",
                "/.gnupg",
                "~/.gnupg",
                "/.aws",
                "~/.aws",
                "/etc/shadow",
                "/etc/sudoers",
                "id_rsa",
                "id_ed25519",
            )
        ):
            return True
        if any(_is_env_file(m.lower()) for m in _DOTENV_TOKEN_RE.findall(cand)):
            return True
        if not cand.startswith("-") and is_sensitive_path(Path(cand)):
            return True
    return False


# ------------------------------------------------------------- what a command really runs

_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "ash", "fish"})
_INTERPRETER_RE = re.compile(r"(?:python|perl|ruby|node|php|deno|bun|lua)[\d.]*")
_INLINE_CODE_OPTIONS = frozenset({"-c", "-e", "-m", "-p", "-r", "-E", "--eval", "--print"})
_ELEVATORS = frozenset({"sudo", "doas", "pkexec"})
_RESERVED_WORDS = frozenset(
    {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "time", "coproc"}
)
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_]\w*\+?=")

# Programs that only start another one, with their options that take a separate value
_WRAPPERS: dict[str, frozenset[str]] = {
    "sudo": frozenset("-u -g -h -p -C -r -t -T -U -D -R --user --group --host --chdir".split()),
    "doas": frozenset({"-u", "-C"}),
    "pkexec": frozenset({"--user"}),
    "env": frozenset({"-u", "-C", "--unset", "--chdir"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "ionice": frozenset({"-c", "-n"}),
    "stdbuf": frozenset({"-i", "-o", "-e"}),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "xargs": frozenset("-n -P -I -d -L -s -a -E".split()),
    "exec": frozenset({"-a"}),
    "command": frozenset(),
    "builtin": frozenset(),
    "nohup": frozenset(),
    "setsid": frozenset(),
    "time": frozenset({"-f", "-o"}),
}


def _unwrap(words: list[ShellWord], *, through_sudo: bool) -> list[ShellWord]:
    """Peel `env`, `timeout`, `xargs`, assignments and similar off the command they start."""
    cur = list(words)
    while cur:
        text = cur[0].text
        if text in _RESERVED_WORDS or _ASSIGNMENT_RE.match(text):
            cur = cur[1:]
            continue
        head = Path(text).name
        if head not in _WRAPPERS or (head in _ELEVATORS and not through_sudo):
            return cur
        if head == "command" and any(w.text in ("-v", "-V") for w in cur[1:]):
            return cur
        value_options = _WRAPPERS[head]
        idx = 1
        while idx < len(cur):
            option = cur[idx].text
            if option in value_options:
                idx += 2
            elif option.startswith("-") or (head == "env" and _ASSIGNMENT_RE.match(option)):
                idx += 1
            else:
                break
        if head == "timeout":
            idx += 1  # the duration
        if idx >= len(cur):
            return cur[:1]  # the wrapper on its own, such as a bare `env`
        cur = cur[idx:]
    return cur


def _split_options(args: list[str]) -> tuple[list[str], list[str]]:
    """Split arguments into options and operands; everything after `--` is an operand."""
    options: list[str] = []
    operands: list[str] = []
    for idx, arg in enumerate(args):
        if arg == "--":
            operands.extend(args[idx + 1 :])
            break
        (options if arg.startswith("-") and arg != "-" else operands).append(arg)
    return options, operands


def _has_short_flag(options: list[str], letters: str) -> bool:
    return any(not o.startswith("--") and set(o[1:]) & set(letters) for o in options)


_SHELL_VALUE_OPTIONS = frozenset({"-o", "+o", "--rcfile", "--init-file"})


def _code_word(head: str, args: list[ShellWord]) -> ShellWord | None:
    """The argument an interpreter runs as code: a `-c` script, or else the script file."""
    inline = {"-c"} if head in _SHELLS else _INLINE_CODE_OPTIONS
    idx = 0
    while idx < len(args):
        word = args[idx]
        text = word.text
        if head in _SHELLS and text in _SHELL_VALUE_OPTIONS:
            idx += 2
            continue
        clustered = head in _SHELLS and bool(re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", text))
        if (text in inline or clustered) and text != "-m":
            return args[idx + 1] if idx + 1 < len(args) else None
        if not text.startswith(("-", "+")):
            return word
        idx += 1
    return None


def _shell_scripts(command: ShellCommand, words: list[ShellWord]) -> Iterator[str]:
    """Yield shell code this command runs from its arguments or a here-document."""
    if not words:
        return
    head, args = Path(words[0].text).name, words[1:]
    if head == "eval":
        yield " ".join(w.text for w in args)
    elif head in _SHELLS:
        code = _code_word(head, args)
        if code is not None and any(
            w.text == "-c" or re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", w.text) for w in args
        ):
            yield code.text
        yield from command.heredocs
        for operator, target in command.redirects:
            if operator.endswith("<<<"):
                yield target


# ----------------------------------------------------------------- never allowed, in any mode

_FORK_BOMB_RE = re.compile(r"([\w:.]+)\s*\(\)\s*\{\s*\1\s*\|\s*\1\s*&\s*\}")
_RAW_DISK_RE = re.compile(
    r"/dev/(?:sd[a-z]|hd[a-z]|vd[a-z]|xvd[a-z]|nvme\d|mmcblk\d|md\d|dm-\d|disk/|mapper/)"
)
_DISK_TOOLS_RE = re.compile(
    r"mkfs(?:\..+)?|wipefs|mkswap|blkdiscard|shred|[cs]?fdisk|s?gdisk|parted|dd|tee|cp|mv"
)
_BOOT_PATH_RE = re.compile(r"/(?:boot|sys/firmware|proc/sysrq-trigger)(?:/|$)")
_SYSTEM_TREES = frozenset(
    "/bin /boot /dev /etc /lib /lib32 /lib64 /proc /sbin /sys /usr /var".split()
)
_DOWNLOADERS = frozenset({"curl", "wget", "aria2c"})
_WIPE_REASON = "Blocked: this would delete or take over a system folder or a home folder."
_PIPE_REASON = "Blocked: this runs code from the internet without anyone reading it first."


_WINDOWS = sys.platform == "win32"
# In PowerShell and in cmd
_WINDOWS_DELETES = frozenset({"rm", "ri", "remove-item", "rd", "rmdir", "del", "erase"})
_WINDOWS_TREES = ("/c/windows", "/c/program files", "/c/program files (x86)", "/c/programdata")
_WINDOWS_DISK_TOOLS = frozenset({"format", "format.com", "format-volume", "clear-disk", "initialize-disk", "diskpart", "diskpart.exe"})


def _plain(path: str) -> str:
    """Write a path in one way: on Windows, `C:\\Users\\Me` becomes `/c/users/me`."""
    if not _WINDOWS:
        return path
    return re.sub(r"^([a-z]):(?=/|$)", r"/\1", path.replace("\\", "/").lower())


def _home() -> str:
    return _plain(str(Path.home()))


def _known_folder(text: str, here: str | None) -> str | None:
    """The folder or file a path argument certainly reaches, before the shell fills in the rest.

    `/etc/*` gives `/etc`, `$HOME/$X` gives the home folder because `$X` may be empty, and
    `$OTHER/x` gives None.
    """
    home = _home()
    if _WINDOWS:
        text = re.sub(r"\$env:(?:userprofile|home)\b|%userprofile%", lambda _m: home, _plain(text))
    text = re.sub(r"^~(?=/|$)|\$HOME\b|\$\{HOME\}", lambda _m: home, text, flags=re.I if _WINDOWS else 0)
    if here is not None:
        text = re.sub(r"\$PWD\b|\$\{PWD\}", lambda _m: here, text)
    unknown = re.search(r"[*?\[{$`]", text)
    if unknown:
        cut = text.rfind("/", 0, unknown.start()) + 1
        part = text[cut:].split("/", 1)[0]
        certain = re.sub(r"\$\{[^}]*\}|\$\w+|\$\(.*|`.*|[*?.\[\]!{},]", "", part)
        if cut == 0 and part[:1] in "$`":
            return None
        text = text[:cut] + certain
    if not text.startswith("/"):
        if here is None:
            return None
        text = f"{here}/{text}"
    return posixpath.normpath("/" + text.lstrip("/"))


def _is_vital(path: str, workspace: str, *, inside_system: bool = True) -> bool:
    """True for folders whose loss breaks the computer or wipes someone's files."""
    home = _home()
    if path in ("/", home) or home.startswith(f"{path}/"):
        return True
    if path.startswith(f"{workspace}/"):
        return False
    top = "/" + path.split("/")[1]
    if path == top:
        return path != "/tmp"
    if posixpath.dirname(path) in ("/home", posixpath.dirname(home)):  # of another person
        return True
    if _WINDOWS and inside_system and any(path == tree or path.startswith(f"{tree}/") for tree in _WINDOWS_TREES):
        return True
    return inside_system and top in _SYSTEM_TREES and not path.startswith("/var/tmp/")


def _wipes_vital_folder(head: str, args: list[str], here: str | None, workspace: str) -> bool:
    options, operands = _split_options(args)

    def _vital(paths: list[str], *, inside_system: bool = True) -> bool:
        known = (_known_folder(p, here) for p in paths)
        return any(k and _is_vital(k, workspace, inside_system=inside_system) for k in known)

    if _WINDOWS and head.lower() in _WINDOWS_DELETES:
        recursive = "/s" in (a.lower() for a in args) or _has_short_flag(options, "rR") or any(o.startswith("--r") for o in options)
        everything = "--no-preserve-root" in options
        return everything or (recursive and _vital([place for place in operands if not re.fullmatch(r"/\w", place)]))
    if head == "rm":
        if "--no-preserve-root" in options:
            return True
        recursive = _has_short_flag(options, "rR") or any(o.startswith("--r") for o in options)
        return recursive and _vital(operands)
    if head in ("chmod", "chown", "chgrp"):
        recursive = _has_short_flag(options, "R") or any(o.startswith("--rec") for o in options)
        return recursive and _vital(operands[1:])
    if head == "mv":
        return _vital(operands[:-1], inside_system=False)
    if head == "find":
        roots = list(itertools.takewhile(lambda a: a[:1] not in "-(!", args)) or ["."]
        deletes = "-delete" in args or any(
            args[i].startswith(("-exec", "-ok")) and Path(args[i + 1]).name in ("rm", "shred")
            for i in range(len(args) - 1)
        )
        filtered = any(a in ("-name", "-iname", "-path", "-ipath", "-regex") for a in args)
        home = _home()
        if filtered:  # cleaning up *.pyc files under home is normal
            roots = [r for r in roots if _known_folder(r, here) != home]
        return deletes and _vital(roots)
    return False


def _reads_code_from_stdin(head: str, args: list[str]) -> bool:
    options, operands = _split_options(args)
    if head in _SHELLS:
        if _has_short_flag(options, "s"):
            return True
        return not _has_short_flag(options, "c") and not [o for o in operands if o != "-"]
    if _INTERPRETER_RE.fullmatch(head):
        inline = any(o in _INLINE_CODE_OPTIONS for o in options) or _has_short_flag(options, "ce")
        return not inline and not [o for o in operands if o != "-"]
    return False


def _downloads(commands: list[ShellCommand]) -> bool:
    heads = (_unwrap(c.words, through_sudo=True)[:1] for c in commands)
    return any(Path(h[0].text).name in _DOWNLOADERS for h in heads if h)


def _find_harm(commands: list[ShellCommand], here: str | None, workspace: str) -> str | None:
    """Return why these commands must never run, or None."""
    downloaded = listed_vital = False
    for command in commands:
        if command.joined_by not in ("|", "|&"):
            downloaded = listed_vital = False
        for operator, target in command.redirects:
            if ">" in operator and (_RAW_DISK_RE.match(target) or _BOOT_PATH_RE.match(target)):
                return "Blocked: this would overwrite a disk or the boot files."
        for nested in command.nested:
            if harm := _find_harm(nested, here, workspace):
                return harm

        words = _unwrap(command.words, through_sudo=True)
        if not words:
            continue
        head, args = Path(words[0].text).name, [w.text for w in words[1:]]
        if head == "cd":
            here = _known_folder(args[0] if args else "~", here)
            continue
        if _DISK_TOOLS_RE.fullmatch(head) and any(
            _RAW_DISK_RE.match(a.removeprefix("of=")) for a in args if not a.startswith("if=")
        ):
            if not (head == "dd" and not any(a.startswith("of=/dev/") for a in args)):
                return "Blocked: this would overwrite or erase a disk."
        if _WINDOWS and head.lower() in _WINDOWS_DISK_TOOLS:
            return "Blocked: this would overwrite or erase a disk."
        if _wipes_vital_folder(head, args, here, workspace):
            return _WIPE_REASON
        if listed_vital and head == "rm" and any(w.text == "xargs" for w in command.words):
            return _WIPE_REASON
        if head == "find" and _wipes_vital_folder("find", [*args, "-delete"], here, workspace):
            listed_vital = True

        if downloaded and _reads_code_from_stdin(head, args):
            return _PIPE_REASON
        downloaded |= head in _DOWNLOADERS
        if head in ("eval", "source", ".") or head in _SHELLS or _INTERPRETER_RE.fullmatch(head):
            code = [_code_word(head, words[1:])] if head not in ("eval", ".", "source") else words[1:]
            if any(w and w.expands for w in code) and any(_downloads(n) for n in command.nested):
                return _PIPE_REASON
        for script in _shell_scripts(command, words):
            try:
                inner = parse_shell(script)
            except ValueError:
                continue
            if harm := _find_harm(inner, here, workspace):
                return harm
    return None


# ---------------------------------------------------------- runs by itself, without asking

_READERS = frozenset(
    "ls pwd head tail wc rg grep cat stat file which echo find sort uniq cut tr "
    "free df uname lscpu uptime nproc lsblk lspci lsusb glxinfo vulkaninfo inxi".split()
)
_READ_ONLY_GIT = frozenset({"status", "diff", "log", "show"})
_SYSTEM_PROGRAMS = _READERS | {"cd", "sed", "git", "cargo", "node", "npx", "tsc", "hostnamectl"}
# `sed -n 10,40p file` shows lines. Any other script could write files or start programs
_SED_SHOWS_LINES_RE = re.compile(r"\d+(?:,(?:\d+|\$))?p")
# Options that make a reading command write files or start other programs
_ACTIVE_OPTIONS: dict[str, tuple[str, ...]] = {
    "rg": ("--pre", "--hostname-bin"),
    "find": ("-exec", "-ok", "-delete", "-fprint", "-fls"),
    "file": ("-C", "--compile"),
    "git": ("--ou", "--ext-diff"),  # git accepts shortened options such as --outpu=x
    "sort": ("--o", "--co", "--fi"),  # --output, --compress-program, --files0-from
    "inxi": ("-U", "--update"),
}
# Tests, and a check of the syntax that runs nothing
_HARMLESS_MODULES = (["pytest"], ["unittest"], ["py_compile"])
_TOOL_IN_PROJECT_RE = re.compile(
    r"(?:.*/)?(?:\.?venv/bin/(?:pytest|python3?|ruff)|node_modules/\.bin/tsc)"
)
_SYSTEM_BIN_DIRS = frozenset({"/bin", "/usr/bin", "/usr/local/bin"})
_SEARCH_VALUE_OPTIONS = frozenset(
    "-A -B -C -m -d -D -g -t -T -j -M --glob --iglob --type --max-count --context".split()
)
_MAX_SEARCH_ENTRIES = 40_000


@dataclass(frozen=True)
class _Problem:
    """Why a command does not simply run."""

    reason: str
    protected: bool = False  # it would touch secrets or files outside the project


def _protected_in_search(head: str, args: list[str], cwd: Path, workspace_root: Path) -> str | None:
    """Name a protected file that a recursive grep or rg would read, if there is one."""
    options, operands = [], []
    includes: list[str] = []
    file_excludes: list[str] = []
    dir_excludes: list[str] = []
    pattern_given = False
    idx = 0
    while idx < len(args):
        arg = args[idx]
        name, _, value = arg.partition("=")
        if name in ("--include", "--exclude", "--exclude-dir", "-g", "--glob", "--iglob"):
            if not value:
                idx += 1
                value = args[idx] if idx < len(args) else ""
            cleaned = value.lstrip("!").rstrip("/")
            if name == "--exclude-dir":
                dir_excludes.append(cleaned)
            elif name == "--exclude":
                file_excludes.append(cleaned)
            elif value.startswith("!"):
                dir_excludes.append(cleaned)
                file_excludes.append(cleaned)
            else:
                includes.append(cleaned)
        elif name in ("-e", "-f", "--regexp", "--file"):
            pattern_given = True
            idx += 0 if value else 1
        elif arg in _SEARCH_VALUE_OPTIONS:
            idx += 1
        elif arg.startswith("-") and arg != "-":
            options.append(arg)
        else:
            operands.append(arg)
        idx += 1

    hidden = True
    if head == "grep":
        recursive = _has_short_flag(options, "rR") or any("recursive" in o for o in options)
        if not recursive:
            return None
        follows = _has_short_flag(options, "R") or any(o.startswith("--d") for o in options)
    else:
        u_count = sum(
            o[1:].count("u") for o in options if o.startswith("-") and not o.startswith("--")
        ) + sum(1 for o in options if o == "--unrestricted")
        follows = (
            _has_short_flag(options, "L")
            or any(o.startswith("--fol") for o in options)
            or u_count >= 3
        )
        hidden = (
            "--hidden" in options
            or u_count >= 2
            or any(not o.startswith("--") and "." in o[1:] for o in options)
        )

    def _matches(name: str, patterns: list[str]) -> bool:
        return any(fnmatch.fnmatch(name, p) for p in patterns)

    seen = 0
    for root in operands[0 if pattern_given else 1 :] or ["."]:
        for folder, dirs, files in os.walk(cwd / root):
            dirs[:] = [
                d for d in dirs if not _matches(d, dir_excludes) and (hidden or not d.startswith("."))
            ]
            seen += len(files) + len(dirs)
            if seen > _MAX_SEARCH_ENTRIES:
                return "a very large folder"
            for name in [*dirs, *files] if follows else ():
                if not is_within_workspace(Path(folder) / name, workspace_root):
                    return f"`{name}`, a link to a place outside the workspace"
            for name in files:
                if not hidden and name.startswith("."):
                    continue
                if _matches(name, file_excludes) or (includes and not _matches(name, includes)):
                    continue
                if is_sensitive_path(Path(folder) / name):
                    return f"`{os.path.relpath(os.path.join(folder, name), cwd)}`"
    return None


def _check_auto_run(
    command: ShellCommand, cwd: Path, workspace_root: Path, *, in_shell: bool
) -> _Problem | None:
    """Return None if a command only reads the project or runs its tests, else the problem.

    `in_shell` is True when bash will run it and therefore fill in variables and wildcards.
    """
    argv = command.argv
    if not argv:
        return _Problem("Empty command.")
    if command.words[0].expands or command.words[0].globs:
        return _Problem("Dynamic program name requires user approval.")
    program, args = argv[0], argv[1:]
    head = Path(program).name

    for word in command.words[1:]:
        tok = word.text
        if _token_looks_sensitive(tok):
            return _Problem(f"Sensitive path reference `{tok}` is blocked.", protected=True)
        for cand in _extract_path_candidates(tok):
            if cand.startswith(("/", "~")) or ".." in Path(cand).parts:
                candidate = Path(os.path.expanduser(cand))
                if not candidate.is_absolute():
                    candidate = cwd / candidate
                if cand != "/dev/null" and not is_within_workspace(candidate, workspace_root):
                    return _Problem(f"Path `{tok}` escapes workspace `{workspace_root}`.")
        if in_shell and word.expands:
            return _Problem(f"`{tok}` is only known once the command runs.")
        if tok.startswith("-") and not (in_shell and word.globs):
            continue
        found = [tok]
        if in_shell and word.globs:
            found = list(itertools.islice(glob.iglob(tok, root_dir=cwd), _MAX_SEARCH_ENTRIES))
            if odd := next((name for name in found if name.startswith("-")), None):
                return _Problem(f"The program would take the file `{odd}` for an option.")
        # One name of each folder is enough to see whether a link on the way leads out
        for name in {os.path.dirname(name): name for name in (*found, tok)}.values():
            if not is_within_workspace(cwd / name, workspace_root):
                return _Problem(f"`{name}` leads to a place outside the workspace.", protected=True)
        for name in found:
            target = cwd / name
            linked = os.path.islink(target)  # `target.is_symlink()` fails if the text is too long for a name
            if is_sensitive_path(target) or (linked and is_sensitive_path(_full_path(target))):
                return _Problem(f"`{tok}` includes the protected file `{name}`.", protected=True)
            if linked and not is_within_workspace(target, workspace_root):
                return _Problem(f"`{name}` is a link to a place outside the workspace.", protected=True)

    for operator, target in command.redirects:
        if operator.endswith(">&") and target.isdigit():
            continue  # 2>&1
        if target != "/dev/null":
            return _Problem("Writing to a file needs approval.")

    if "/" in program and not (
        os.path.dirname(program) in _SYSTEM_BIN_DIRS
        or (_TOOL_IN_PROJECT_RE.fullmatch(program) and is_within_workspace(cwd / program, workspace_root))
    ):
        return _Problem(f"`{program}` is a program outside the usual system folders.")
    if active := next((a for a in args if a.startswith(_ACTIVE_OPTIONS.get(head, ("\0",)))), None):
        return _Problem(f"`{head} {active}` can write files or start other programs.")

    if head == "sort" and _has_short_flag([a for a in args if a.startswith("-")], "o"):
        return _Problem("`sort -o` writes a file.")
    if head == "uniq" and (
        sum(a == "-" or not a.startswith("-") for a in args) > 1
        or (in_shell and any(w.globs for w in command.words))
    ):
        return _Problem("`uniq` writes into the second file.")
    if head == "sed" and args[:1] == ["-n"] and _SED_SHOWS_LINES_RE.fullmatch("".join(args[1:2])):
        if not any(a.startswith("-") for a in args[2:]):
            return None
    if head in _READERS:
        if head in ("grep", "rg") and (
            secret := _protected_in_search(head, args, cwd, workspace_root)
        ):
            return _Problem(
                f"This search would also read {secret}. Limit it with `--include`, or use the "
                "file search tool, which skips protected files.",
                protected=True,
            )
        return None
    if head == "git":
        if args and args[0] in _READ_ONLY_GIT:
            return None
        return _Problem("Only `git status|diff|log|show` are allowed in Basic mode.")
    if (
        head == "pytest"
        or (head in ("python", "python3") and args[:1] == ["-m"] and args[1:2] in _HARMLESS_MODULES)
        or (head == "uv" and args[:2] == ["run", "pytest"])
        or (
            head == "cargo"
            and args[:1] in (["check"], ["test"])
            and not any(a == "--config" or a.startswith("--config=") for a in args)
        )
        or (
            head == "ruff"
            and args[:1] == ["check"]
            and not any(
                a in ("--fix", "--fix-only", "-o") or a.startswith(("--fix", "--output-file"))
                for a in args
            )
        )
        or (head == "node" and args[:1] == ["--check"])
        or (head == "tsc" and "--noEmit" in args)
        or (head == "npx" and args[:2] == ["tsc", "--noEmit"])
        or (head == "hostnamectl" and args in ([], ["status"]))
    ):
        return None
    return _Problem(f"`{head}` is outside Basic allowlist.")


# ---------------------------------------------------------------- blocked in Advanced mode

_ADVANCED_BLOCKED_CMDS = frozenset(
    {
        "sudo",
        "su",
        "pkexec",
        "doas",
        "systemctl",
        "service",
        "mount",
        "umount",
        "iptables",
        "ip6tables",
        "nft",
        "ufw",
        "useradd",
        "usermod",
        "userdel",
        "groupadd",
        "passwd",
        "chown",
        "shutdown",
        "reboot",
        "poweroff",
        "halt",
        "mkfs",
        "dd",
        "fdisk",
        "parted",
        "wipefs",
        "ssh",
        "scp",
        "sftp",
        "nc",
        "netcat",
        "ncat",
        "socat",
        "telnet",
        "printenv",
    }
)
_INLINE_SCRIPT_BLOCKED_CMDS = frozenset(
    {
        "sudo",
        "su",
        "pkexec",
        "doas",
        "printenv",
        "mkfs",
        "wipefs",
        "fdisk",
        "parted",
        "systemctl",
        "iptables",
        "ip6tables",
        "useradd",
        "usermod",
        "userdel",
        "passwd",
    }
)
_INLINE_SCRIPT_BLOCKED_RE = re.compile(
    rf"\b(?:{'|'.join(sorted(_INLINE_SCRIPT_BLOCKED_CMDS))})\b"
)
_CHANGES_FILES = frozenset({"rm", "mv", "cp", "chmod", "truncate", "tee"})


def _advanced_block_reason(commands: list[ShellCommand], workspace_root: Path) -> str | None:
    """Return why Advanced mode refuses these commands outright, or None."""
    for command in commands:
        for nested in command.nested:
            if reason := _advanced_block_reason(nested, workspace_root):
                return reason
        words = _unwrap(command.words, through_sudo=False)
        if not words:
            continue
        head, args = Path(words[0].text).name, [w.text for w in words[1:]]
        if head in _ADVANCED_BLOCKED_CMDS:
            return f"Sensitive/privileged command `{head}` is blocked."
        if head == "env" and not args:
            return "Bare `env` secret dump is blocked."
        if head == "chmod" and any("+s" in t or re.fullmatch(r"[2-7]\d{3}", t) for t in args):
            return "Setuid `chmod` is blocked."
        runs_script = head == "node" or bool(_INTERPRETER_RE.fullmatch(head))
        for tok in [*args, *(target for _, target in command.redirects)]:
            if _token_looks_sensitive(tok):
                return f"Sensitive path `{tok}` cannot be accessed via terminal."
            if runs_script and _INLINE_SCRIPT_BLOCKED_RE.search(tok):
                return "Privileged/sensitive command inside inline script is blocked."
            if head in _CHANGES_FILES and any(
                (cand.startswith(("/", "~")) or ".." in Path(cand).parts)
                and cand != "/dev/null"
                and not is_within_workspace(
                    Path(os.path.expanduser(cand))
                    if cand.startswith(("/", "~"))
                    else (workspace_root / cand),
                    workspace_root,
                )
                for cand in _extract_path_candidates(tok)
            ):
                return f"Mutating outside-workspace path `{tok}` is blocked."
        for script in _shell_scripts(command, words):
            try:
                inner = parse_shell(script)
            except ValueError:
                return "The shell script inside this command could not be read."
            if reason := _advanced_block_reason(inner, workspace_root):
                return reason
    return None


def _after_cd(
    commands: list[ShellCommand], cwd: Path, workspace_root: Path
) -> tuple[list[ShellCommand], Path] | None:
    """Read `cd sub && pytest` as `pytest` started in `sub`, if `sub` is in the project.

    Only `&&` and `|` may follow, so that nothing runs in the wrong folder if `cd` fails.
    """
    first, rest = commands[0], commands[1:]
    if not rest or rest[0].joined_by != "&&" or any(c.joined_by not in ("&&", "|", "|&") for c in rest):
        return None
    if len(first.words) != 2 or first.words[0].text != "cd" or first.redirects or first.nested:
        return None
    target = first.words[1]
    if target.expands or target.globs or target.text.startswith(("-", "~")):
        return None
    folder = _full_path(cwd / target.text)
    if not os.path.isdir(folder) or not is_within_workspace(folder, workspace_root):
        return None
    return rest, folder


def _check_in_shell(commands: list[ShellCommand], cwd: Path, workspace_root: Path) -> _Problem | None:
    """Return None if every command of a line is harmless, else what is not."""
    if not commands:
        return _Problem("Empty command.")
    if moved := _after_cd(commands, cwd, workspace_root):
        commands, cwd = moved
    problems = []
    for command in commands:
        if command.nested or command.joined_by not in ("", "&&", "||", "|", "|&", ";", "\n"):
            problems.append(_Problem("Workspace command requires user approval."))
        elif problem := _check_auto_run(command, cwd, workspace_root, in_shell=True):
            problems.append(problem)
    return next((p for p in problems if p.protected), problems[0] if problems else None)


def uses_only_system_programs(command: str) -> bool:
    """Return True for commands such as `ls` and `git log`, most of which run without a question.

    They must start the computer's own programs, never one of the same name from the project.
    """
    commands = parse_shell(command)
    unwrapped = (_unwrap(c.words, through_sudo=True) for c in commands)
    heads = {Path(words[0].text).name for words in unwrapped if words}
    return heads <= _SYSTEM_PROGRAMS and not any(c.nested for c in commands)


# ----------------------------------------------------------------------------- the four modes


_SAFE_PKG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+_:=-]{0,127}$")
_APT_SUBCMDS = frozenset({"update", "upgrade", "install", "remove", "autoremove"})
_APT_FLAGS = frozenset(
    {"-y", "--yes", "--assume-yes", "-q", "-qq", "--quiet", "--no-install-recommends", "-f", "--fix-broken"}
)
_SNAP_SUBCMDS = frozenset({"install", "remove", "refresh"})
_SNAP_FLAGS = frozenset({"--classic", "--beta", "--edge", "--stable", "--purge"})
_FLATPAK_SUBCMDS = frozenset({"install", "uninstall", "update"})
_FLATPAK_FLAGS = frozenset({"-y", "--assumeyes", "--noninteractive", "--system"})


def is_elevated_package_command(command: str) -> list[str] | None:
    """If `command` is a single safe `sudo`/`pkexec` package action, return its direct `pkexec` argv."""
    try:
        commands = parse_shell(command.strip())
    except ValueError:
        return None
    if len(commands) != 1:
        return None
    cmd = commands[0]
    if cmd.nested or cmd.redirects or cmd.joined_by or any(w.expands or w.globs for w in cmd.words):
        return None
    tokens = [w.text for w in cmd.words]
    if len(tokens) < 2 or Path(tokens[0]).name not in ("sudo", "pkexec"):
        return None
    rest = tokens[1:]
    while rest and (rest[0] == "env" or rest[0] == "DEBIAN_FRONTEND=noninteractive"):
        rest = rest[1:]
    if len(rest) < 2:
        return None
    mgr = Path(rest[0]).name
    subcmd = rest[1]
    tail = rest[2:]

    if mgr in ("apt", "apt-get") and subcmd in _APT_SUBCMDS:
        flags: list[str] = []
        pkgs: list[str] = []
        for arg in tail:
            if arg.startswith("-"):
                if arg not in _APT_FLAGS:
                    return None
                if arg not in ("-y", "--yes", "--assume-yes"):
                    flags.append(arg)
            else:
                if not _SAFE_PKG_RE.fullmatch(arg):
                    return None
                pkgs.append(arg)
        if subcmd in ("install", "remove") and not pkgs:
            return None
        if subcmd == "update" and pkgs:
            return None
        return ["pkexec", "env", "DEBIAN_FRONTEND=noninteractive", "apt-get", subcmd, "-y", *flags, *pkgs]

    if mgr == "snap" and subcmd in _SNAP_SUBCMDS:
        flags, pkgs = [], []
        for arg in tail:
            if arg.startswith("-"):
                if arg not in _SNAP_FLAGS:
                    return None
                flags.append(arg)
            else:
                if not _SAFE_PKG_RE.fullmatch(arg):
                    return None
                pkgs.append(arg)
        if subcmd in ("install", "remove") and not pkgs:
            return None
        return ["pkexec", "snap", subcmd, *flags, *pkgs]

    if mgr == "flatpak" and subcmd in _FLATPAK_SUBCMDS:
        flags, pkgs = [], []
        for arg in tail:
            if arg.startswith("-"):
                if arg not in _FLATPAK_FLAGS:
                    return None
                if arg not in ("-y", "--assumeyes"):
                    flags.append(arg)
            else:
                if not _SAFE_PKG_RE.fullmatch(arg):
                    return None
                pkgs.append(arg)
        if subcmd in ("install", "uninstall") and not pkgs:
            return None
        return ["pkexec", "flatpak", subcmd, "-y", *flags, *pkgs]

    return None


@dataclass(frozen=True)
class CommandDecision:
    """Result of evaluating a shell command against TerminalMode policy."""

    allowed: bool
    requires_approval: bool
    risk: Literal["safe", "mutating", "sensitive", "elevated", "harmful"]
    reason: str


def _refuse(reason: str, risk: Literal["sensitive", "harmful"] = "sensitive") -> CommandDecision:
    return CommandDecision(allowed=False, requires_approval=False, risk=risk, reason=reason)


_OWN_SECRETS = re.compile(
    r"local-harness['\"]?\s*[/\\,)]+\s*['\"]?(?:settings\.json|mcp\.json|permissions\.db|sessions\.db|\*)"
    r"|\bsecret-tool\b|freedesktop[./]secrets?|\blibsecret\b|(?:find|dump|export)-(?:generic-password|keychain)"
    r"|\bharnass(?:llm)?\S*\s+key-store\b|\bkey_store\b|\bCredRead|\bcmdkey\b",
    re.I,
)


class TerminalPolicyEngine:
    """Judges commands by the rules of the chosen mode."""

    @staticmethod
    def evaluate(
        command: str,
        cwd: Path,
        workspace_root: Path,
        mode: TerminalMode,
        *,
        allow_elevated: bool = False,
        relax_cwd: bool = False,
    ) -> CommandDecision:
        """Classify a shell command under the active TerminalMode."""
        cmd = command.strip()
        if not cmd:
            return _refuse("Empty command rejected.")
        if _WINDOWS:  # there a backslash belongs to a path and escapes nothing
            cmd = cmd.replace("\\", "/")
        try:
            commands = parse_shell(cmd)
        except ValueError as exc:
            # Bash runs the lines before a broken one, so this is refused in every mode
            return _refuse(f"Unparseable command syntax: {exc}")

        effective_root = cwd if relax_cwd else workspace_root

        # 1. Never allowed, not even in Bypass mode
        workspace = _plain(os.path.normpath(os.path.expanduser(effective_root)))
        here = _plain(os.path.normpath(os.path.expanduser(cwd)))
        if _FORK_BOMB_RE.search(cmd):
            return _refuse("Blocked fork bomb pattern.", "harmful")
        if harm := _find_harm(commands, here, workspace):
            return _refuse(harm, "harmful")

        # 1b. Explicit GUI-authenticated package installs when enabled in Chat Terminal mode
        if allow_elevated and mode != TerminalMode.BASIC and is_elevated_package_command(cmd) is not None:
            return CommandDecision(
                allowed=True,
                requires_approval=True,
                risk="elevated",
                reason="Installing or changing system packages requires your approval and system password.",
            )

        # The keys, rules and chats of the app are never for a model, whatever the mode
        if _OWN_SECRETS.search(command):
            return _refuse("This would read the app's own keys or rules, or the password store of the computer. That is off limits in every mode.")

        # 2. BYPASS mode allows everything else
        if mode == TerminalMode.BYPASS:
            return CommandDecision(
                allowed=True,
                requires_approval=False,
                risk="mutating",
                reason="Bypass mode active (passed harmful command guardrail).",
            )

        # Basic and Advanced both enforce workspace-scoped CWD
        if not is_within_workspace(cwd, effective_root):
            return _refuse(
                f"[{mode.value}] Working directory `{cwd}` is outside workspace `{effective_root}`."
            )
        single = commands[0] if len(commands) == 1 and not commands[0].nested else None

        # 3. BASIC mode: only commands that need no question, started without a shell
        if mode == TerminalMode.BASIC:
            if single is None or single.redirects or single.joined_by:
                return _refuse(
                    "[Basic mode] Shell chaining, pipes, redirections, and subshells are blocked."
                )
            problem = _check_auto_run(single, cwd, effective_root, in_shell=False)
            if problem is not None:
                return _refuse(f"[Basic mode] {problem.reason}")
            return CommandDecision(
                allowed=True,
                requires_approval=False,
                risk="safe",
                reason="Allowed by Basic read/test allowlist.",
            )

        # 4. ADVANCED and ACCEPT_EDITS: refuse privileged commands, ask unless it is harmless
        if reason := _advanced_block_reason(commands, effective_root):
            return _refuse(f"[Advanced mode] {reason}")
        problem = _check_in_shell(commands, cwd, effective_root)
        if problem is None:
            return CommandDecision(
                allowed=True,
                requires_approval=False,
                risk="safe",
                reason="Allowed by Basic read/test allowlist.",
            )
        return CommandDecision(
            allowed=True,
            requires_approval=True,
            risk="sensitive" if problem.protected else "mutating",
            reason=problem.reason,
        )
