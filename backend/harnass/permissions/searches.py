"""What a search with grep or ripgrep reads: which words are only text to look for, and whether it comes to protected files.

It reads the options as these programs do, also shortened ones and several letters behind one dash.
"""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass, field
from pathlib import Path

from harnass.permissions.protected import is_sensitive_path, is_within_workspace

_MOST_ENTRIES = 40_000

# Options that take a value, which may be the next word
_LETTERS_WITH_VALUE = {"grep": "ABCDdefm", "rg": "ABCEMTdefgjmrt"}
_NAMES_WITH_VALUE = {
    "grep": frozenset(
        "after-context before-context context binary-files devices directories exclude exclude-from exclude-dir file "
        "group-separator include label max-count regexp".split()
    ),
    "rg": frozenset(
        "after-context before-context context color colors context-separator dfa-size-limit encoding engine "
        "field-context-separator field-match-separator file generate glob hostname-bin hyperlink-format iglob ignore-file "
        "max-columns max-count max-depth max-filesize path-separator pre pre-glob regexp regex-size-limit replace sort "
        "sortr threads type type-add type-clear type-not".split()
    ),
}
# grep takes the beginning of a name for the whole one, if only one begins like this
_GREP_NAMES = (
    "after-context basic-regexp before-context binary binary-files byte-offset color colour context count "
    "dereference-recursive devices directories exclude exclude-dir exclude-from extended-regexp file files-with-matches "
    "files-without-match fixed-regexp fixed-strings group-separator help ignore-case include initial-tab invert-match "
    "label line-buffered line-number line-regexp max-count no-filename no-group-separator no-ignore-case no-messages null "
    "null-data only-matching perl-regexp quiet recursive regexp silent text unix-byte-offsets version with-filename word-regexp"
).split()
# ripgrep also opens hidden files that belong to a type. These types have none that are protected
_PLAIN_TYPES = frozenset(
    "c cpp cs csharp css csv dart docker elixir go h haskell html java js json julia kotlin less lua make markdown md php "
    "py python r ruby rust sass scala sql svelte swift tex toml ts txt typescript vue xml yaml zig".split()
)


@dataclass
class Search:
    """The words of one search, sorted by what they are for."""

    options: list[tuple[str, str]] = field(default_factory=list)  # a letter or a whole name, with its value
    text_at: set[int] = field(default_factory=set)  # which words are only text to look for
    places: list[str] = field(default_factory=list)

    def has(self, *names: str) -> bool:
        return any(name in names for name, _ in self.options)


def _whole_name(head: str, name: str) -> str:
    if head != "grep" or name in _GREP_NAMES:
        return name
    fitting = [n for n in _GREP_NAMES if n.startswith(name)]
    return fitting[0] if len(fitting) == 1 else name


def read_search(head: str, args: list[str]) -> Search:
    """Sort the words behind `grep` or `rg`."""
    search, plain, at, options_end = Search(), [], 0, False
    while at < len(args):
        arg = args[at]
        if options_end or arg == "-" or not arg.startswith("-"):
            plain.append(at)
        elif arg == "--":
            options_end = True
        elif arg.startswith("--"):
            name, equals, value = arg[2:].partition("=")
            name = _whole_name(head, name)
            if name in _NAMES_WITH_VALUE[head] and not equals:
                at += 1
                value = args[at] if at < len(args) else ""
            search.options.append((name, value))
            if name == "regexp":
                search.text_at.add(at)
        else:
            for n, letter in enumerate(arg[1:], 1):
                if letter not in _LETTERS_WITH_VALUE[head]:
                    search.options.append((letter, ""))
                    continue
                value = arg[n + 1 :]
                if not value:
                    at += 1
                    value = args[at] if at < len(args) else ""
                search.options.append((letter, value))
                if letter == "e":
                    search.text_at.add(at)
                break
        at += 1
    if plain and not search.has("e", "regexp", "f", "file", "files", "type-list"):
        search.text_at.add(plain.pop(0))
    search.places = [args[n] for n in plain]
    return search


def _surely(name: str, pattern: str) -> bool:
    """Whether a pattern certainly leaves out this file or folder, wherever it is."""
    return not set("/{}[]\\") & set(pattern.rstrip("/")) and fnmatch.fnmatchcase(name, pattern.rstrip("/"))


def _maybe(name: str, pattern: str) -> bool:
    """Whether a pattern could name this file. Its folders do not matter here."""
    last = pattern.rstrip("/").rpartition("/")[2]
    return not last or bool(set("{}[]\\") & set(last)) or fnmatch.fnmatchcase(name.lower(), last.lower())


def _patterns(head: str, search: Search) -> list[tuple[str, bool]]:
    """The patterns for names in their order, each with whether it lets files in or keeps them out."""
    if head == "grep":
        return [(value, name == "include") for name, value in search.options if name in ("include", "exclude")]
    globs = [value for name, value in search.options if name in ("g", "glob", "iglob")]
    return [(value.lstrip("!"), not value.startswith("!")) for value in globs]


def _is_read(name: str, patterns: list[tuple[str, bool]], otherwise: bool) -> bool:
    """Whether the search opens a file. Of all patterns that fit, the last one decides."""
    for pattern, lets_in in reversed(patterns):
        if lets_in and _maybe(name, pattern):
            return True
        if not lets_in and _surely(name, pattern):
            return False
    return otherwise


def _goes_into_folders(search: Search) -> bool:
    chosen = [value for name, value in search.options if name in ("d", "directories")]
    return search.has("r", "R", "recursive", "dereference-recursive") or any(v.startswith("rec") for v in chosen)


def protected_file_in(head: str, args: list[str], cwd: Path, workspace_root: Path) -> str | None:
    """Name a protected file that a search in folders would read, if there is one."""
    search = read_search(head, args)
    patterns = _patterns(head, search)
    only_some = any(lets_in for _, lets_in in patterns)
    if head == "grep":
        if not _goes_into_folders(search):
            return None
        follows, hidden = search.has("R", "dereference-recursive"), True
        # Without a fitting pattern, the first one says what happens to the other files
        others, hidden_others = not (patterns and patterns[0][1]), not (patterns and patterns[0][1])
        left_out = [value for name, value in search.options if name == "exclude-dir"]
    else:
        unrestricted = sum(name in ("u", "unrestricted") for name, _ in search.options)
        types = [value for name, value in search.options if name in ("t", "type")]
        follows = search.has("L", "follow") or unrestricted >= 3
        hidden = search.has("hidden", ".", "type-add") or unrestricted >= 2 or any(t not in _PLAIN_TYPES for t in types)
        others, hidden_others = not only_some, hidden and not only_some
        left_out = [pattern for pattern, lets_in in patterns if not lets_in]

    seen = 0
    for root in search.places or ["."]:
        for folder, dirs, files in os.walk(cwd / root):
            dirs[:] = [
                d for d in dirs
                if not any(_surely(d, p) for p in left_out) and (hidden or only_some or not d.startswith("."))
            ]  # fmt: skip
            seen += len(files) + len(dirs)
            if seen > _MOST_ENTRIES:
                return "a very large folder"
            for name in [*dirs, *files] if follows else ():
                if not is_within_workspace(Path(folder) / name, workspace_root):
                    return f"`{name}`, a link to a place outside the workspace"
            for name in files:
                read = _is_read(name, patterns, hidden_others if name.startswith(".") else others)
                if read and is_sensitive_path(Path(folder) / name):
                    return f"`{os.path.relpath(os.path.join(folder, name), cwd)}`"
    return None
