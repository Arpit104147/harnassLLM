"""Reads one JavaScript file: which names it declares, imports, exports and uses.

Nothing is run. The names are followed through functions and blocks the way a browser does it, so a
parameter that is used outside of its function counts as unknown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, NamedTuple

_MAX_CHARS = 400_000
_FUNCTIONS = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "generator_function",
        "arrow_function",
        "method_definition",
        "function",
    }
)
_BLOCKS = frozenset({"statement_block", "for_statement", "switch_body", "class_static_block"})
_COMMENT_GLOBALS_RE = re.compile(r"/\*\s*(?:globals?|exported)\s+(.*?)\*/", re.DOTALL)
_SELF_NAMES = frozenset({"window", "globalThis", "self", "global"})


class Use(NamedTuple):
    """One place where a name is used."""

    name: str
    line: int


class Import(NamedTuple):
    source: str
    names: list[Use]  # what the other file has to export
    line: int


@dataclass
class ScriptNames:
    """What `read_names` found in one file."""

    module: bool = False
    top: set[str] = field(default_factory=set)  # known in the whole file
    inner: set[str] = field(default_factory=set)  # only known inside a function or block
    fixed: set[str] = field(default_factory=set)  # of `top`: made with let, const or class, so only once in a page
    shared: set[str] = field(default_factory=set)  # put on `window`, or made without a declaration
    exports: set[str] | None = field(default_factory=set)  # None if that cannot be said
    export_all: list[str] = field(default_factory=list)  # `export * from "./x.js"`
    imports: list[Import] = field(default_factory=list)
    unknown: list[Use] = field(default_factory=list)


class _Scope:
    __slots__ = ("function", "names", "parent")

    def __init__(self, parent: _Scope | None, *, function: bool) -> None:
        self.parent = parent
        self.function = function
        self.names: set[str] = set()

    def declare(self, name: str, *, hoist: bool = False) -> None:
        scope = self
        while hoist and not scope.function and scope.parent:
            scope = scope.parent
        scope.names.add(name)

    def knows(self, name: str) -> bool:
        scope: _Scope | None = self
        while scope:
            if name in scope.names:
                return True
            scope = scope.parent
        return False


@lru_cache(maxsize=1)
def _parser() -> Any:
    import tree_sitter_javascript
    from tree_sitter import Language, Parser

    return Parser(Language(tree_sitter_javascript.language()))


def read_names(text: str, *, module: bool | None = None) -> ScriptNames | None:
    """Read a file, or return nothing if it is broken, too long, or decides about names while it runs."""
    if len(text) > _MAX_CHARS or "\0" in text or re.search(r"\beval\s*\(|\bwith\s*\(", text):
        return None
    root = _parser().parse(text.encode("utf-8", "replace")).root_node
    if root.has_error:
        return None
    reader = _Reader()
    reader.script(root)
    found = reader.found
    found.module = module if module is not None else reader.is_module
    if re.search(r"\bmodule\.exports\b|\bexports\.\w|\bexports\[", text):
        found.exports = None
    named = {n for m in _COMMENT_GLOBALS_RE.finditer(text) for n in re.findall(r"[\w$]+", m[1])}
    seen: set[str] = set()
    for use, scope, assigned in reader.uses:
        if scope.knows(use.name) or use.name in named or use.name in reader.asked_for:
            continue
        if assigned and not found.module:
            found.shared.add(use.name)
        elif use.name not in seen:
            seen.add(use.name)
            found.unknown.append(use)
    found.unknown = [use for use in found.unknown if use.name not in found.shared]
    found.inner -= found.top
    return found


class _Reader:
    def __init__(self) -> None:
        self.found = ScriptNames()
        self.uses: list[tuple[Use, _Scope, bool]] = []
        self.asked_for: set[str] = set()  # `typeof x` works with a name that does not exist
        self.is_module = False

    def script(self, root: Any) -> None:
        top = _Scope(None, function=True)
        work = [(child, top) for child in reversed(root.children)]
        while work:  # a list and not calls, because generated files are nested deeper than Python likes
            node, scope = work.pop()
            work.extend(reversed(self._look(node, scope)))
        self.found.top = top.names

    def _use(self, node: Any, scope: _Scope, *, assigned: bool = False) -> None:
        self.uses.append((Use(_text(node), node.start_point[0] + 1), scope, assigned))

    def _look(self, node: Any, scope: _Scope) -> list[tuple[Any, _Scope]]:
        """Note what this node says, and return what has to be looked at next."""
        kind = node.type
        if kind in ("identifier", "shorthand_property_identifier", "shorthand_property_identifier_pattern"):
            self._use(node, scope)
            return []
        if kind in _FUNCTIONS:
            return self._function(node, scope)
        if kind in ("class_declaration", "class"):
            return self._class(node, scope)
        if kind in _BLOCKS:
            inner = _Scope(scope, function=kind == "class_static_block")
            return [(child, inner) for child in node.children]
        if kind in ("variable_declaration", "lexical_declaration"):
            return self._declaration(node, scope, hoist=kind == "variable_declaration")
        if kind == "for_in_statement":
            return self._for_in(node, scope)
        if kind == "catch_clause":
            inner = _Scope(scope, function=False)
            more = self._pattern(node.child_by_field_name("parameter"), inner)
            return [*more, (node.child_by_field_name("body"), inner)]
        if kind == "import_statement":
            self._import(node, scope)
            return []
        if kind == "export_statement":
            return self._export(node, scope)
        if kind == "unary_expression":
            asked = node.child_by_field_name("argument")
            if _text(node.child_by_field_name("operator")) == "typeof" and asked.type == "identifier":
                self.asked_for.add(_text(asked))
                return []
        if kind == "assignment_expression":
            return self._assignment(node, scope)
        if kind == "binary_expression" and _text(node.child_by_field_name("left")) == "0":
            return []  # `0 && (module.exports = { a, b })`, a hint of build tools that never runs
        if kind in ("jsx_opening_element", "jsx_self_closing_element", "jsx_closing_element"):
            name = node.child_by_field_name("name")
            plain = name is not None and name.type == "identifier" and _text(name)[:1].islower()
            return [(c, scope) for c in node.children if not (plain and c == name)]
        if kind == "call_expression" and node.child_by_field_name("function").type == "import":
            self._dynamic_import(node)
        return [(child, scope) for child in node.children if child.is_named]

    def _declare(self, name: str, scope: _Scope, *, hoist: bool = False) -> None:
        scope.declare(name, hoist=hoist)
        if scope.parent:
            self.found.inner.add(name)

    def _function(self, node: Any, scope: _Scope) -> list[tuple[Any, _Scope]]:
        inner = _Scope(scope, function=True)
        inner.names.add("arguments")
        more: list[tuple[Any, _Scope]] = []
        name = node.child_by_field_name("name")
        if name is not None and name.type == "identifier":
            if node.type.endswith("_declaration"):
                self._declare(_text(name), scope)
                self._declare(_text(name), scope, hoist=True)
            else:
                inner.names.add(_text(name))
        elif name is not None:
            more.append((name, scope))
        for part in ("parameters", "parameter"):
            more += self._pattern(node.child_by_field_name(part), inner)
        if (body := node.child_by_field_name("body")) is not None:
            children = body.children if body.type == "statement_block" else [body]
            more += [(child, inner) for child in children]
        return more

    def _class(self, node: Any, scope: _Scope) -> list[tuple[Any, _Scope]]:
        inner = _Scope(scope, function=False)
        if (name := node.child_by_field_name("name")) is not None:
            if node.type == "class_declaration":
                self._declare(_text(name), scope)
                if scope.parent is None:
                    self.found.fixed.add(_text(name))
            inner.names.add(_text(name))
        more = []
        for child in node.children:
            if child == name or not child.is_named:
                continue
            if child.type == "class_body":
                for part in child.children:
                    if part.type == "field_definition":  # its value may use `arguments` of nobody, but `this`
                        value = part.child_by_field_name("value")
                        more += [(value, inner)] if value is not None else []
                    elif part.is_named:
                        more.append((part, inner))
            else:
                more.append((child, inner))
        return more

    def _declaration(self, node: Any, scope: _Scope, *, hoist: bool) -> list[tuple[Any, _Scope]]:
        more: list[tuple[Any, _Scope]] = []
        for child in node.children:
            if child.type != "variable_declarator":
                continue
            known = set(scope.names)
            more += self._pattern(child.child_by_field_name("name"), scope, hoist=hoist)
            if not hoist and scope.parent is None:
                self.found.fixed |= scope.names - known
            if (value := child.child_by_field_name("value")) is not None:
                more.append((value, scope))
        return more

    def _for_in(self, node: Any, scope: _Scope) -> list[tuple[Any, _Scope]]:
        inner = _Scope(scope, function=False)
        left, kind = node.child_by_field_name("left"), node.child_by_field_name("kind")
        more = self._pattern(left, inner, hoist=_text(kind) == "var") if kind is not None else [(left, inner)]
        rest = [node.child_by_field_name(part) for part in ("right", "body")]
        return [*more, *((part, inner) for part in rest if part is not None)]

    def _pattern(self, node: Any, scope: _Scope, *, hoist: bool = False) -> list[tuple[Any, _Scope]]:
        """Declare all names of a pattern such as `{ a, b: [c = d] }`, and return its expressions."""
        more: list[tuple[Any, _Scope]] = []
        work = [node] if node is not None else []
        while work:
            part = work.pop()
            if part.type in ("identifier", "shorthand_property_identifier_pattern"):
                self._declare(_text(part), scope, hoist=hoist)
            elif part.type in ("assignment_pattern", "object_assignment_pattern"):
                work.append(part.child_by_field_name("left"))
                more.append((part.child_by_field_name("right"), scope))
            elif part.type == "pair_pattern":
                work.append(part.child_by_field_name("value"))
                if (key := part.child_by_field_name("key")).type == "computed_property_name":
                    more.append((key, scope))
            elif part.type in ("member_expression", "subscript_expression"):
                more.append((part, scope))
            else:
                work += [child for child in part.children if child.is_named]
        return more

    def _assignment(self, node: Any, scope: _Scope) -> list[tuple[Any, _Scope]]:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        if left.type == "identifier":
            self._use(left, scope, assigned=True)
            return [(right, scope)]
        if left.type == "member_expression":
            owner, name = left.child_by_field_name("object"), left.child_by_field_name("property")
            if _text(owner) in _SELF_NAMES:
                self.found.shared.add(_text(name))
        return [(left, scope), (right, scope)]

    def _import(self, node: Any, scope: _Scope) -> None:
        self.is_module = True
        source = node.child_by_field_name("source")
        wanted: list[Use] = []
        work = [child for child in node.children if child.type == "import_clause"]
        while work:
            part = work.pop()
            for child in part.children:
                line = child.start_point[0] + 1
                if child.type == "identifier":
                    scope.declare(_text(child))
                    if part.type == "import_clause":
                        wanted.append(Use("default", line))
                elif child.type == "import_specifier":
                    name, alias = child.child_by_field_name("name"), child.child_by_field_name("alias")
                    scope.declare(_text(alias if alias is not None else name))
                    wanted.append(Use(_text(name).strip("\"'"), line))
                elif child.is_named:
                    work.append(child)
        if source is not None:
            self.found.imports.append(Import(_text(source)[1:-1], wanted, node.start_point[0] + 1))

    def _dynamic_import(self, node: Any) -> None:
        given = [c for c in node.child_by_field_name("arguments").children if c.is_named]
        if len(given) == 1 and given[0].type == "string":
            self.found.imports.append(Import(_text(given[0])[1:-1], [], node.start_point[0] + 1))

    def _export(self, node: Any, scope: _Scope) -> list[tuple[Any, _Scope]]:
        self.is_module = True
        exports = self.found.exports
        assert exports is not None
        source = node.child_by_field_name("source")
        if any(child.type == "default" for child in node.children):
            exports.add("default")
        clause = next((child for child in node.children if child.type == "export_clause"), None)
        if clause is not None:
            names = [c for c in clause.children if c.type == "export_specifier"]
            for spec in names:
                name, alias = spec.child_by_field_name("name"), spec.child_by_field_name("alias")
                exports.add(_text(alias if alias is not None else name).strip("\"'"))
                if source is None:
                    self._use(name, scope)
            if source is not None:
                wanted = [Use(_text(s.child_by_field_name("name")), s.start_point[0] + 1) for s in names]
                self.found.imports.append(Import(_text(source)[1:-1], wanted, node.start_point[0] + 1))
            return []
        if source is not None:  # `export * from` or `export * as x from`
            whole = next((child for child in node.children if child.type == "namespace_export"), None)
            if whole is not None:
                exports.update(_text(c) for c in whole.children if c.is_named)
            else:
                self.found.export_all.append(_text(source)[1:-1])
            self.found.imports.append(Import(_text(source)[1:-1], [], node.start_point[0] + 1))
            return []
        declared = node.child_by_field_name("declaration")
        if declared is not None:
            exports |= _declared_names(declared)
        return [(child, scope) for child in node.children if child.is_named]


def _declared_names(node: Any) -> set[str]:
    if (name := node.child_by_field_name("name")) is not None:
        return {_text(name)}
    helper, scope = _Reader(), _Scope(None, function=True)
    for child in node.children:
        if child.type == "variable_declarator":
            helper._pattern(child.child_by_field_name("name"), scope)
    return scope.names


def _text(node: Any) -> str:
    return node.text.decode("utf-8", "replace") if node is not None else ""
