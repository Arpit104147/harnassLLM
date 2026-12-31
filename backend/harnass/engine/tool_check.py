"""One look at every call before it runs: a tool the model was told about, the arguments it needs, values of the right kind.

Harmless slips are fixed the same way every time: "5" for 5, "true" for true, `read_file` for `read`. Nothing that
changes a file or runs a command is ever guessed. Such a call is refused with a short reason instead, and the model
sends it again. It costs no tokens and asks no model.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harnass.config import TerminalMode
from harnass.engine.tool_schemas import (
    ARGUMENT_ALIASES,
    EDIT_TOOLS,
    MUTATING_TOOLS,
    NEEDED_ARGUMENTS,
    PARAMETERS,
    QUIET_ARGUMENTS,
    READ_ONLY_TOOLS,
    tool_name,
)
from harnass.models import SessionInfo, ToolCall
from harnass.permissions.policy import TerminalPolicyEngine

# A slip in the name of one of these is fixed, because a wrong guess only reads. Never one that spawns a model
_FIXABLE = ("read", "search", "map", "server_logs")
_OTHER_NAMES = {
    "read": ("read_file", "readfile", "view", "view_file", "cat", "open_file", "get_file", "file_read", "read_lines"),
    "search": (
        "grep", "rg", "ripgrep", "find", "find_files", "search_files", "file_search", "search_code", "code_search", "glob",
    ),
    "map": ("graph", "code_map"),
    "server_logs": ("logs", "read_logs", "server_log"),
}  # fmt: skip
_NAMESPACES = ("functions.", "function.", "tools.", "tool.", "default_api.")
# For tools that only read, the name of an argument that is plainly meant
_ARGUMENT_SLIPS = {"file": "path", "filename": "path", "file_name": "path", "filepath": "path", "regex": "pattern"}
_TRUE = frozenset({"true", "yes", "1", "on"})
_FALSE = frozenset({"false", "no", "0", "off"})
_NOTHING = frozenset({"", "null", "none"})  # written as text, for an argument that is no text
_WHOLE_NUMBER = re.compile(r"[+-]?\d{1,18}(?:\.0*)?")
_KIND_WORDS = {
    "integer": "a whole number",
    "number": "a number",
    "boolean": "true or false",
    "array": "a list",
    "object": "an object",
}
UNREADABLE = "The arguments could not be read. Send them as a JSON object."
_NOT_GUESSED = "Nothing was run: the app never guesses a path or a command."
_WRAPPERS = ("arguments", "parameters", "input", "args")
_WRONG = object()


@dataclass
class Checked:
    """A call as it runs, or why it does not run, and what was fixed in it."""

    call: ToolCall
    error: str = ""
    notes: list[str] = field(default_factory=list)


def told_tools(tools: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Return the parameters of each tool that the model was told about, by its name."""
    found: dict[str, dict[str, Any]] = {}
    for tool in tools:
        fn = tool.get("function") if isinstance(tool, dict) else None
        if isinstance(fn, dict) and isinstance(fn.get("name"), str):
            params = fn.get("parameters")
            found[fn["name"]] = params if isinstance(params, dict) else {}
    return found


def fit(value: Any, kind: str) -> Any:
    """Give a value the kind a tool wants, where that changes nothing of what it means. `_WRONG` where it cannot.

    None means that nothing was given.
    """
    if value is None or (kind in _KIND_WORDS and isinstance(value, str) and value.strip().lower() in _NOTHING):
        return None
    if kind == "string":  # text stays text, also an object, which a tool writes as JSON
        return str(value) if isinstance(value, int | float) and not isinstance(value, bool) else value
    if kind == "integer":
        if isinstance(value, bool):
            return _WRONG
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value) if value.is_integer() else _WRONG
        if isinstance(value, str) and _WHOLE_NUMBER.fullmatch(value.strip()):
            return int(value.strip().split(".")[0])
        return _WRONG
    if kind == "number":
        if isinstance(value, int | float) and not isinstance(value, bool):
            return value
        if isinstance(value, str):
            try:
                read = json.loads(value.strip())
            except ValueError:
                return _WRONG
            if isinstance(read, int | float) and not isinstance(read, bool) and math.isfinite(read):
                return read
        return _WRONG
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        word = value.strip().lower() if isinstance(value, str) else None
        return True if word in _TRUE else False if word in _FALSE else _WRONG
    if kind in ("array", "object"):
        wanted = list if kind == "array" else dict
        if isinstance(value, wanted):
            return value
        if isinstance(value, str):
            try:
                read = json.loads(value)
            except ValueError:
                return _WRONG
            return read if isinstance(read, wanted) else _WRONG
        return _WRONG
    return value  # a kind this check does not know


def _given(value: Any) -> bool:
    return value is not None and not (isinstance(value, str) and not value.strip())


def _one_slip(a: str, b: str) -> bool:
    """Whether two names differ by one letter: one more, one less, another one, or two swapped."""
    if abs(len(a) - len(b)) > 1 or a == b:
        return False
    if len(a) == len(b):
        wrong = [i for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y]
        return len(wrong) == 1 or (len(wrong) == 2 and wrong[1] == wrong[0] + 1 and a[wrong[0]] == b[wrong[1]] and a[wrong[1]] == b[wrong[0]])
    short, long = sorted((a, b), key=len)
    return any(long[:i] + long[i + 1 :] == short for i in range(len(long)))


def fixed_name(name: str, told: Collection[str]) -> str | None:
    """Return the tool that only reads which a wrong name plainly means, or None."""
    plain = name.strip().lower()
    for space in _NAMESPACES:
        plain = plain.removeprefix(space)
    plain = re.sub(r"[\s.\-]+", "_", plain).strip("_")
    choices = [n for n in _FIXABLE if n in told]
    if tool_name(plain) in choices:
        return tool_name(plain)
    if found := next((n for n in choices if plain in _OTHER_NAMES[n]), None):
        return found
    close = [n for n in choices if len(plain) >= 4 and _one_slip(plain, n)]
    return close[0] if len(close) == 1 else None


def _kinds(canon: str, schema: dict[str, Any]) -> dict[str, str]:
    """The kind of every argument a tool takes, also under its other names."""
    props = schema.get("properties")
    kinds = {key: str(v.get("type")) for key, v in (props if isinstance(props, dict) else {}).items() if isinstance(v, dict)}
    for own, others in ARGUMENT_ALIASES.get(canon, {}).items():
        if own in kinds:
            kinds |= dict.fromkeys(others, kinds[own])
    return kinds | QUIET_ARGUMENTS.get(canon, {})


def _unwrapped(arguments: dict[str, Any], kinds: Collection[str]) -> dict[str, Any]:
    """Take the arguments out of a second wrapping: `{"arguments": {...}}`, or a JSON object written as text."""
    key = next(iter(arguments), "")
    if len(arguments) != 1 or key in kinds or key not in (*_WRAPPERS, "_raw"):
        return arguments
    inside = arguments[key]
    try:
        for _ in range(2):
            inside = json.loads(inside) if isinstance(inside, str) else inside
    except ValueError:
        return arguments
    return dict(inside) if isinstance(inside, dict) else arguments


def check_call(tc: ToolCall, told: dict[str, dict[str, Any]], extra: Collection[str] = ()) -> Checked:
    """Check one call against the tool it names. Return it as it runs, or the reason it does not run."""
    if tc.name in extra:
        return Checked(tc)  # the tools of other programs are checked against their whole schema when they run
    name, notes = tc.name, []
    if tool_name(name) not in told:
        fixed = fixed_name(name, told)
        if fixed is None:
            return Checked(tc)  # the loop says that there is no such tool, or that it is switched off
        notes.append(f"There is no tool `{name}`, so this ran as `{fixed}`.")
        name = fixed
    canon = tool_name(name)
    schema = told[canon] if canon in told else told.get(name, {})
    changes = canon not in READ_ONLY_TOOLS
    kinds = _kinds(canon, schema)
    arguments = _unwrapped(dict(tc.arguments), kinds)
    if "_raw" in arguments:
        return Checked(tc, UNREADABLE)
    if "_positional" in arguments:
        order, given = PARAMETERS.get(canon, ()), arguments.pop("_positional")
        if changes or not order or not isinstance(given, list) or len(given) > len(order):
            return Checked(tc, f"Give each argument of `{canon}` its name, as a JSON object. {_NOT_GUESSED}")
        arguments = dict(zip(order, given, strict=False)) | arguments
    needed = NEEDED_ARGUMENTS.get(canon, tuple(n for n in schema.get("required") or () if isinstance(n, str)))
    aliases = ARGUMENT_ALIASES.get(canon, {})
    if not changes:
        for slip, meant in _ARGUMENT_SLIPS.items():
            if slip in arguments and meant in kinds and not any(k in arguments for k in (meant, *aliases.get(meant, ()))):
                arguments[meant] = arguments.pop(slip)
                notes.append(f"`{slip}` was taken as `{meant}`.")
    clean, left_out = {}, []
    for key, value in arguments.items():
        kind = kinds.get(key)
        if kind is None:
            if canon in PARAMETERS:  # only the app's own tools are known well enough to leave something out
                left_out.append(key)
            else:
                clean[key] = value
            continue
        fitted = fit(value, kind)
        if fitted is _WRONG:
            if changes and not (kind == "boolean" and canon in MUTATING_TOOLS):
                clean[key] = value  # the tool rounds it, or says itself what is wrong with it
                continue
            if changes or key in needed:  # to take "maybe" for a yes would change every place in a file
                return Checked(tc, f"`{key}` must be {_KIND_WORDS[kind]}, not {json.dumps(value, default=str)[:60]}. Nothing was run.")
            notes.append(f"`{key}` was not {_KIND_WORDS[kind]}, so it was left out.")
            continue
        clean[key] = fitted
    unknown = f" `{canon}` takes no {', '.join(f'`{k}`' for k in left_out)}." if left_out else ""
    if missing := [n for n in needed if not any(_given(clean.get(k)) for k in (n, *aliases.get(n, ())))]:
        guess = f" {_NOT_GUESSED}" if changes else ""
        return Checked(tc, f"Missing required `{missing[0]}` argument.{unknown}{guess}")
    if left_out:
        notes.append(f"{unknown.strip()} It was left out.")
    if name == tc.name and clean == tc.arguments:
        return Checked(tc, notes=notes)
    return Checked(tc.model_copy(update={"name": name, "arguments": clean}), notes=notes)


def only_looks(tc: ToolCall, session: SessionInfo) -> bool:
    """Whether a command only reads or checks: one that Basic mode runs without asking. In doubt it does not."""
    if tool_name(tc.name) != "run" or session.chat_only or tc.argument("cwd") is not None:
        return False
    command = str(tc.argument("command") or "").strip()
    try:
        root = Path(session.workspace_root).resolve()
        decision = TerminalPolicyEngine.evaluate(command, root, root, TerminalMode.BASIC)
    except Exception:  # also what the policy cannot read, such as a thousand nested brackets
        return False
    return decision.allowed and not decision.requires_approval


def _key(tc: ToolCall) -> str:
    try:
        arguments = json.dumps(tc.arguments, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError, RecursionError):  # such as numbers beside words as the names in a dictionary
        arguments = str(tc.arguments)
    return f"{tool_name(tc.name)}:{arguments}"


def same_calls(calls: Sequence[ToolCall], skip: Collection[str], harmless: Callable[[ToolCall], bool]) -> dict[str, str]:
    """Find calls sent twice in one step. Return the ID of each later one, with the ID of the first.

    A read is the same as an earlier one, as long as nothing was changed between the two. An edit or a command
    that only looks is the same only right behind its twin. Anything else, such as a key pressed in the
    browser, may be meant twice.
    """
    reads: dict[str, str] = {}
    last: tuple[str, str] | None = None  # the call before that changes something
    found: dict[str, str] = {}
    for tc in calls:
        if tc.id in skip:
            last = None if tool_name(tc.name) not in READ_ONLY_TOOLS else last
            continue
        key, canon = _key(tc), tool_name(tc.name)
        if canon in READ_ONLY_TOOLS:
            if key in reads:
                found[tc.id] = reads[key]
            else:
                reads[key] = tc.id
            continue
        if last is not None and last[0] == key and (canon in EDIT_TOOLS or harmless(tc)):
            found[tc.id] = last[1]
            continue
        if not harmless(tc):
            reads.clear()  # the next read sees what this call did
        last = (key, tc.id)
    return found
