"""Finds code in a web page that is there but does nothing: functions nobody calls, values nobody reads.

A weak model writes `saveBest()` and never calls it. Its line is there, so every look at the code says
that the rule is done. The scripts of a page are complete, nothing else can use them, so the names tell.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Mapping
from typing import NamedTuple

from harnass.engine.js_names import KNOWN

_MOST_LETTERS = 1_500_000
_WORD_RE = re.compile(r"[A-Za-z_$][\w$]*")
_STRING_OR_COMMENT_RE = re.compile(
    r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|//[^\n]*|/\*.*?\*/""", re.DOTALL
)
_NOT_A_NAME = frozenset("if for while switch catch function return with constructor get set super typeof new async await do else".split())
_FUNCTION_RE = re.compile(
    r"\bfunction\s*\*?\s*([A-Za-z_$][\w$]*)\s*\("
    r"|\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function\b|\([^()]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)"
    r"|^[ \t]*(?:static\s+)?(?:async\s+)?([A-Za-z_$][\w$]*)\s*\([^()]*\)\s*\{"
    r"|(?:^|[{,])[ \t]*([A-Za-z_$][\w$]*)\s*:\s*(?:async\s*)?(?:function\b|\([^()]*\)\s*=>)",
    re.MULTILINE,
)
# Lines that only pass a name on, such as `globalThis.save = save;` or `export { save, load as read }`
_PASSED_ON_RE = re.compile(r"\b(?:globalThis|window|self|exports|module\.exports)\.([A-Za-z_$][\w$]*)\s*=\s*\1\b")
_LIST_OF_NAMES_RE = re.compile(r"(\bexport\s*\{|\bmodule\.exports\s*=\s*\{)([^{}]*)\}")
_FIELD_RE = re.compile(r"(?:^|[{,])[ \t]*([A-Za-z_$][\w$]*)\s*:(?!:)|\bthis\.([A-Za-z_$][\w$]*)\s*=(?!=)", re.MULTILINE)
# Calls that only keep an object, so it stays inside the page
_KEEPS_RE = re.compile(r"\b(?:push|unshift|splice|concat|add|set|freeze|seal|assign)\s*$")
_SENT_RE = re.compile(r"new\s+(?:Custom)?Event\(\s*[\"'`]([\w:.-]+)[\"'`]")
_CHANGE = r"\s*(?:=(?![=>])|[-+*/%&|^]=|\*\*=|\+\+|--)"


class Unused(NamedTuple):
    file: str
    line: int
    name: str
    what: str
    surely: bool  # not only a setting that nobody looks at

    def __str__(self) -> str:
        return f"{self.file} line {self.line}: {self.what}"


def without_comments(text: str) -> str:
    """The code with its comments blanked out, so that every line keeps its number."""
    return _STRING_OR_COMMENT_RE.sub(lambda m: m[1] or re.sub(r"[^\n]", " ", m[0]), text)


def unused_code(scripts: Mapping[str, str], pages: Mapping[str, str]) -> list[Unused]:
    """Find what is there and does nothing. `scripts` are all scripts of the pages, `pages` the HTML files."""
    if sum(map(len, scripts.values())) > _MOST_LETTERS:
        return []
    clean = {name: without_comments(text) for name, text in scripts.items()}
    passed = {name: _without_exports(text) for name, text in clean.items()}
    everything = "\n".join([*passed.values(), *pages.values()])
    places: dict[str, list[int]] = defaultdict(list)
    for word in _WORD_RE.finditer(everything):
        places[word[0]].append(word.start())
    functions = [(file, m.start(m.lastindex or 0), m[m.lastindex or 0]) for file, text in passed.items() for m in _FUNCTION_RE.finditer(text)]
    defined = Counter(name for _, _, name in functions)
    found: dict[str, tuple[str, int, str, bool]] = {}

    def usable(name: str) -> bool:
        return name not in found and name not in _NOT_A_NAME and name not in KNOWN

    for file, at, name in functions:
        if usable(name) and len(places[name]) <= defined[name]:
            found[name] = (file, at, f"nothing calls `{name}()`", True)
    for file, text in passed.items():
        for m in _FIELD_RE.finditer(text):
            name, at = m[m.lastindex or 0], m.start(m.lastindex or 0)
            if name in defined or not usable(name) or len(name) < 3 or _is_handed_over(text, at):
                continue
            changes = _only_changed(name, everything, places[name])
            if changes is not None:
                what = f"`{name}` {'changes' if changes else 'is set'}, but nothing ever reads it"
                found[name] = (file, at, what, bool(changes))
        for m in _SENT_RE.finditer(text):
            quoted = re.findall(rf"(new\s+(?:Custom)?Event\(\s*)?[\"'`]{re.escape(m[1])}[\"'`]", everything)
            if m[1] not in found and all(quoted):
                found[m[1]] = (file, m.start(1), f"nothing listens to the event `{m[1]}`", True)
    listed = [Unused(file, passed[file].count("\n", 0, at) + 1, name, what, surely) for name, (file, at, what, surely) in found.items()]
    return sorted(listed, key=lambda item: not item.surely)


def _without_exports(text: str) -> str:
    """Blank out where names are only passed on. With `load as read`, the function has another name outside, so it stays."""
    text = _PASSED_ON_RE.sub(lambda m: " " * len(m[0]), text)
    return _LIST_OF_NAMES_RE.sub(
        lambda m: m[1] + ",".join(" " * len(part) if _WORD_RE.fullmatch(part.strip()) else part for part in m[2].split(",")) + "}", text
    )


def _is_handed_over(text: str, at: int) -> bool:
    """Whether the object around this place goes straight into a call that can read it, such as `getContext("webgl2", {…})`."""
    depth = 0
    for i in range(at - 1, max(at - 1500, -1), -1):
        if text[i] in ")]}":
            depth += 1
        elif text[i] in "([{":
            if depth:
                depth -= 1
                continue
            before = text[max(0, i - 40) : i]
            if text[i] == "(":
                return bool(re.search(r"[\w$\])]\s*$", before)) and not _KEEPS_RE.search(before)
            if text[i] == "[" or not re.search(r"[(,:\[]\s*$", before):
                return False  # a list, `const x = {`, or the body of a function
    return False


def _only_changed(name: str, text: str, places: list[int]) -> int | None:
    """How often a value is changed, if every place with its name only sets or changes it, otherwise None."""
    changes = 0
    for at in places:
        before, after = text[max(0, at - 60) : at], text[at + len(name) : at + len(name) + 60]
        if re.match(r"\s*:(?!:)", after) and not re.search(r"\?[^,;{}]*$", before):
            continue  # the place in an object where it begins
        if not re.search(r"\.\s*$", before):
            quoted = re.search(r"[\"'`]$", before) and re.match(r"[\"'`]", after)
            taken_out = re.search(r"[{,]\s*$", before) and re.match(r"\s*(?:[,}]|=(?![=>]))", after)
            if quoted or taken_out:  # `x["mode"]` or `const { mode } = x`
                return None
            continue  # a variable of the same name
        if re.search(r"(?:\+\+|--)\s*[\w$.\]\[]*$", before) or re.match(_CHANGE, after):
            changes += 1
            continue
        # `x.mode = (x.mode + 1) % 3` reads it only for itself
        line = text[text.rfind("\n", 0, at) + 1 : at]
        if not re.search(rf"\.{re.escape(name)}{_CHANGE}[^;]*$", line):
            return None
    return changes
