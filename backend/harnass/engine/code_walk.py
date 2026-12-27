"""Run a small Python program line by line, to show what happens in it.

The program is not given to Python. This module goes through its parts itself and only knows harmless
ones: numbers, text, lists, loops, conditions and functions. There are no files, no imports and no names
from outside, and it stops after a few hundred lines. So the values it shows are right, whatever a model says.
"""

from __future__ import annotations

import ast
import operator
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


class CannotRun(Exception):
    """The program uses something that is not known here, or never ends."""


@dataclass
class Moment:
    """What has happened at one line, and what is remembered after it."""

    line: int
    say: str
    values: dict[str, Any]
    output: list[str]
    inside: str = ""


_MOST_LINES, _MOST_DEPTH, _MOST_ITEMS = 400, 14, 200
_DOES: dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.BitAnd: operator.and_, ast.BitOr: operator.or_,
    ast.BitXor: operator.xor, ast.LShift: operator.lshift, ast.RShift: operator.rshift,
}  # fmt: skip
_COMPARES: dict[type, Callable[[Any, Any], bool]] = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
    ast.GtE: operator.ge, ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
    ast.Is: operator.is_, ast.IsNot: operator.is_not,
}  # fmt: skip
_KNOWN: dict[str, Callable[..., Any]] = {
    "len": len, "int": int, "float": float, "str": str, "bool": bool, "abs": abs, "min": min, "max": max, "sum": sum,
    "sorted": sorted, "round": round, "list": list, "tuple": tuple, "set": set, "dict": dict, "ord": ord, "chr": chr,
    "range": range, "enumerate": lambda *a: list(enumerate(*a)), "zip": lambda *a: list(zip(*a, strict=False)),
    "reversed": lambda a: list(reversed(a)), "divmod": divmod, "bin": bin, "any": any, "all": all,
}  # fmt: skip
_METHODS = {
    list: frozenset("append pop insert remove reverse sort index count extend copy clear".split()),
    str: frozenset("upper lower split join strip replace find count startswith endswith isdigit isalpha title index".split()),
    dict: frozenset("get keys values items pop copy setdefault update".split()),
    set: frozenset("add remove discard union copy".split()),
}


class _Leave(Exception):
    pass


class _Break(_Leave):
    pass


class _Continue(_Leave):
    pass


class _Return(_Leave):
    def __init__(self, value: Any) -> None:
        self.value = value


def shown(value: Any) -> str:
    """Write a value as in a program, but short."""
    said = f"{value:.6g}" if isinstance(value, float) else repr(value)
    return said if len(said) <= 40 else said[:39] + "…"


def _small(value: Any) -> Any:
    """Stop before something gets too big to be shown, or to be calculated."""
    if isinstance(value, int) and abs(value) > 10**15 or isinstance(value, str | list | tuple | dict | set) and len(value) > _MOST_ITEMS:
        raise CannotRun("a value gets too big")
    return value


@dataclass
class _Walk:
    source: str
    moments: list[Moment] = field(default_factory=list)
    output: list[str] = field(default_factory=list)
    functions: dict[str, ast.FunctionDef] = field(default_factory=dict)
    where: list[str] = field(default_factory=list)
    world: dict[str, Any] = field(default_factory=dict)

    def note(self, node: ast.AST, say: str, names: dict[str, Any]) -> None:
        if len(self.moments) >= _MOST_LINES:
            raise CannotRun("it takes too long")
        values = {k: list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v for k, v in names.items()}
        self.moments.append(Moment(node.lineno, say, values, list(self.output), self.where[-1] if self.where else ""))

    def text(self, node: ast.AST) -> str:
        said = ast.get_source_segment(self.source, node) or ""
        return " ".join(said.split())

    # Statements

    def run(self, body: list[ast.stmt], names: dict[str, Any]) -> None:
        for node in body:
            self.one(node, names)

    def one(self, node: ast.stmt, names: dict[str, Any]) -> None:
        match node:
            case ast.Assign(targets=targets, value=value):
                result = self.value(value, names)
                for target in targets:
                    self.put(target, result, names)
                self.note(node, self.changed(targets[0], names), names)
            case ast.AnnAssign(target=target, value=value) if value:
                self.put(target, self.value(value, names), names)
                self.note(node, self.changed(target, names), names)
            case ast.AugAssign(target=target, op=op, value=value):
                old = self.value(target, names)
                new = self.does(op, old, self.value(value, names))
                self.put(target, new, names)
                self.note(node, f"{self.text(target)} was {shown(old)} and is now {shown(new)}.", names)
            case ast.Expr(value=ast.Constant()):
                pass
            case ast.Expr(value=ast.Call(func=ast.Name(id="print"), args=args, keywords=more)):
                parts = [str(self.value(a, names)) for a in args]
                ends = {k.arg: self.value(k.value, names) for k in more}
                if not set(ends) <= {"sep", "end"}:
                    raise CannotRun(f"line {node.lineno}")
                said = str(ends.get("sep", " ")).join(parts)
                if self.output and self.output[-1].endswith("\0"):
                    self.output[-1] = self.output[-1][:-1] + said
                else:
                    self.output.append(said)
                self.output[-1] += str(ends["end"]) + "\0" if "end" in ends and ends["end"] != "\n" else ""
                self.note(node, f"It prints {said or 'an empty line'}.", names)
            case ast.Expr(value=ast.Call(func=ast.Attribute(value=owner)) as call):
                self.value(call, names)
                self.note(node, f"{self.text(owner)} is now {shown(self.value(owner, names))}.", names)
            case ast.Expr(value=value):
                result = self.value(value, names)
                self.note(node, f"{self.text(value)} gives {shown(result)}." if result is not None else f"{self.text(value)} is done.", names)
            case ast.If(test=test, body=body, orelse=other):
                yes = bool(self.value(test, names))
                self.note(node, f"{self.filled(test, names)} is {'true, so we go in' if yes else 'false, so we go on ' + ('with else' if other else 'below')}.", names)
                self.run(body if yes else other, names)
            case ast.While(test=test, body=body, orelse=[]):
                while True:
                    yes = bool(self.value(test, names))
                    self.note(node, f"{self.filled(test, names)} is {'true: one more round' if yes else 'false: the loop ends'}.", names)
                    if not yes or not self.round(body, names):
                        break
            case ast.For(target=target, iter=items, body=body, orelse=[]):
                for item in list(self.value(items, names))[:_MOST_ITEMS]:
                    self.put(target, item, names)
                    self.note(node, f"{self.text(target)} takes the next value: {shown(item)}.", names)
                    if not self.round(body, names):
                        return
                self.note(node, "Nothing is left, so the loop ends.", names)
            case ast.FunctionDef(name=name, decorator_list=[], args=ast.arguments(vararg=None, kwarg=None, kwonlyargs=[])):
                self.functions[name] = node
                self.note(node, f"The function {name} is remembered. It does not run yet.", names)
            case ast.Return(value=value):
                result = self.value(value, names) if value else None
                self.note(node, f"{self.where[-1] if self.where else 'It'} gives back {shown(result)}.", names)
                raise _Return(result)
            case ast.Break():
                self.note(node, "break: we leave the loop at once.", names)
                raise _Break
            case ast.Continue():
                self.note(node, "continue: we skip the rest of this round.", names)
                raise _Continue
            case ast.Pass():
                self.note(node, "pass does nothing.", names)
            case _:
                raise CannotRun(f"line {node.lineno}")

    def round(self, body: list[ast.stmt], names: dict[str, Any]) -> bool:
        """Run a loop once. It says whether the loop goes on."""
        try:
            self.run(body, names)
        except _Break:
            return False
        except _Continue:
            pass
        return True

    def changed(self, target: ast.expr, names: dict[str, Any]) -> str:
        if isinstance(target, ast.Tuple):
            return ", ".join(f"{self.text(t)} is now {shown(self.value(t, names))}" for t in target.elts) + "."
        whole = target.value if isinstance(target, ast.Subscript) else target
        return f"{self.text(whole)} is now {shown(self.value(whole, names))}."

    def filled(self, test: ast.expr, names: dict[str, Any]) -> str:
        """Write a condition with its values, such as `3 < 5`."""
        calls = [n.func for n in ast.walk(test) if isinstance(n, ast.Call)]
        # What changes something must not be calculated twice
        if isinstance(test, ast.Compare) and len(test.ops) == 1 and all(isinstance(c, ast.Name) and c.id in _KNOWN for c in calls):
            left, right = shown(self.value(test.left, names)), shown(self.value(test.comparators[0], names))
            said = self.text(test)
            sign = said[len(self.text(test.left)) : len(said) - len(self.text(test.comparators[0]))].strip()
            return said if said == f"{left} {sign} {right}" else f"{said}: {left} {sign} {right}"
        return self.text(test)

    def put(self, target: ast.expr, value: Any, names: dict[str, Any]) -> None:
        match target:
            case ast.Name(id=name):
                names[name] = _small(value)
            case ast.Tuple(elts=parts) | ast.List(elts=parts):
                items = list(value)
                if len(items) != len(parts):
                    raise CannotRun("the numbers of values differ")
                for part, item in zip(parts, items, strict=True):
                    self.put(part, item, names)
            case ast.Subscript(value=owner, slice=at):
                self.value(owner, names)[self.value(at, names)] = _small(value)
            case _:
                raise CannotRun("this kind of name")

    # Expressions

    def does(self, op: ast.operator, left: Any, right: Any) -> Any:
        if isinstance(op, ast.Pow):
            if abs(right) > 64 or abs(left) > 10**6:
                raise CannotRun("a value gets too big")
            return _small(left**right)
        if type(op) not in _DOES or isinstance(op, ast.LShift) and right > 40:
            raise CannotRun("this sign")
        if isinstance(op, ast.Mult) and any(isinstance(v, int) and v > _MOST_ITEMS for v in (left, right)) and any(isinstance(v, str | list) for v in (left, right)):
            raise CannotRun("a value gets too big")
        return _small(_DOES[type(op)](left, right))

    def value(self, node: ast.expr, names: dict[str, Any]) -> Any:
        match node:
            case ast.Constant(value=value):
                return value
            case ast.Name(id=name):
                if name not in names and name not in self.world:
                    raise CannotRun(f"the name {name}")
                return names[name] if name in names else self.world[name]
            case ast.BinOp(left=left, op=op, right=right):
                return self.does(op, self.value(left, names), self.value(right, names))
            case ast.UnaryOp(op=op, operand=inner):
                value = self.value(inner, names)
                return not value if isinstance(op, ast.Not) else -value if isinstance(op, ast.USub) else +value
            case ast.BoolOp(op=op, values=parts):
                value = None
                for part in parts:
                    value = self.value(part, names)
                    if bool(value) is isinstance(op, ast.Or):
                        break
                return value
            case ast.Compare(left=left, ops=ops, comparators=others):
                value = self.value(left, names)
                for op, other in zip(ops, others, strict=True):
                    right = self.value(other, names)
                    if not _COMPARES[type(op)](value, right):
                        return False
                    value = right
                return True
            case ast.IfExp(test=test, body=body, orelse=other):
                return self.value(body if self.value(test, names) else other, names)
            case ast.List(elts=parts):
                return [self.value(p, names) for p in parts]
            case ast.Tuple(elts=parts):
                return tuple(self.value(p, names) for p in parts)
            case ast.Set(elts=parts):
                return {self.value(p, names) for p in parts}
            case ast.Dict(keys=keys, values=values) if all(keys):
                return {self.value(k, names): self.value(v, names) for k, v in zip(keys, values, strict=True)}
            case ast.ListComp(elt=wanted, generators=[ast.comprehension(target=target, iter=items, ifs=tests)]):
                inner: dict[str, Any]
                found: list[Any]
                inner, found = dict(names), []
                for item in list(self.value(items, names))[:_MOST_ITEMS]:
                    self.put(target, item, inner)
                    if all(self.value(t, inner) for t in tests):
                        found.append(self.value(wanted, inner))
                return found
            case ast.Subscript(value=owner, slice=ast.Slice(lower=low, upper=high, step=step)):
                return self.value(owner, names)[slice(*(self.value(p, names) if p else None for p in (low, high, step)))]
            case ast.Subscript(value=owner, slice=at):
                return self.value(owner, names)[self.value(at, names)]
            case ast.JoinedStr(values=parts):
                return "".join(str(p.value) if isinstance(p, ast.Constant) else self.formatted(p, names) for p in parts)
            case ast.Call(func=ast.Name(id=name), args=args, keywords=[]) if name in self.functions:
                return self.call(name, [self.value(a, names) for a in args])
            case ast.Call(func=ast.Name(id=name), args=args, keywords=more) if name in _KNOWN and all(k.arg == "reverse" for k in more):
                values = [self.value(a, names) for a in args]
                if name == "range" and len(range(*values)) > _MOST_ITEMS:
                    raise CannotRun("the loop is too long")
                return _small(_KNOWN[name](*values, **{k.arg: self.value(k.value, names) for k in more}))
            case ast.Call(func=ast.Attribute(value=owner, attr=method), args=args, keywords=[]):
                thing = self.value(owner, names)
                if method not in _METHODS.get(type(thing), ()):
                    raise CannotRun(f"the method {method}")
                result = getattr(thing, method)(*(self.value(a, names) for a in args))
                _small(thing)
                return list(result) if type(result).__name__.startswith("dict_") else _small(result)
        raise CannotRun(f"line {getattr(node, 'lineno', 1)}")

    def formatted(self, part: ast.expr, names: dict[str, Any]) -> str:
        if not isinstance(part, ast.FormattedValue):
            raise CannotRun("this text")
        parts = part.format_spec.values if isinstance(part.format_spec, ast.JoinedStr) else []
        form = "".join(str(p.value) for p in parts if isinstance(p, ast.Constant))
        if len(form) > 6 or not all(isinstance(p, ast.Constant) for p in parts):
            raise CannotRun("this text")
        value = self.value(part.value, names)
        return format(repr(value) if part.conversion == ord("r") else value, form)

    def call(self, name: str, values: list[Any]) -> Any:
        node = self.functions[name]
        asked = [a.arg for a in node.args.args]
        spare = [self.value(d, {}) for d in node.args.defaults]
        values = values + spare[len(spare) - (len(asked) - len(values)) :] if len(values) < len(asked) else values
        if len(values) != len(asked) or len(self.where) >= _MOST_DEPTH:
            raise CannotRun(f"the call of {name}")
        said = f"{name}({', '.join(shown(v) for v in values)})"
        self.where.append(said)
        inner = dict(zip(asked, values, strict=True))
        self.note(node, f"{said} is called.", inner)
        try:
            self.run(node.body, inner)
        except _Return as result:
            return result.value
        finally:
            self.where.pop()
        return None


def walk(source: str) -> list[Moment]:
    """Return every line as it is carried out, or raise `CannotRun`."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError) as exc:
        raise CannotRun("this is not Python") from exc
    if not tree.body or len(source) > 3_000:
        raise CannotRun("the size")
    done = _Walk(source)
    try:
        done.run(tree.body, done.world)
    except CannotRun:
        raise
    except (_Leave, ArithmeticError, TypeError, ValueError, LookupError, AttributeError, RecursionError) as exc:
        raise CannotRun(type(exc).__name__) from exc
    for moment in done.moments:
        moment.output = [line.rstrip("\0") for line in moment.output]
    return done.moments
