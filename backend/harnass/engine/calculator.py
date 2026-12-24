"""Arithmetic for the steps of a problem, so that no model has to do it. Never `eval`.

Numbers, + - * / ^, brackets, pi, e, the earlier results `s1`, `s2` and a few functions.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping

MAX_LENGTH = 200
MAX_DEPTH = 30

_FUNCTIONS = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "deg": math.radians,  # sin(deg(30)) takes the angle in degrees
    "ln": math.log,
    "log": math.log10,
    "exp": math.exp,
}
_TOKEN = re.compile(r"\s*(?:((?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)|([a-z]+\d*)|(\*\*|[-+*/^()]))")
_SIGNS = str.maketrans({"×": "*", "·": "*", "÷": "/", "−": "-", "π": " pi "})


class CalcError(ValueError):
    """The calculation cannot be done. The message says why, for the model."""


def calculate(text: str, earlier: Mapping[str, float] | None = None) -> float:
    """Return the value of a calculation such as `3.5*12` or `sqrt(s1^2 + 4)`."""
    if len(text) > MAX_LENGTH:
        raise CalcError("the calculation is too long")
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text.translate(_SIGNS)).strip()
    tokens: list[tuple[str, str]] = []
    at = 0
    while at < len(text):
        found = _TOKEN.match(text, at)
        if not found:
            raise CalcError(f"“{text[at:].strip()[:20]}” is not a number, a sign or a function")
        number, name, sign = found.groups()
        tokens.append(("number", number) if number else ("name", name) if name else ("sign", sign))
        at = found.end()
    reader = _Reader(tokens, earlier or {})
    try:
        value = reader.sum()
    except ZeroDivisionError:
        raise CalcError("it divides by zero") from None
    except OverflowError:
        raise CalcError("the result is too large") from None
    except CalcError:
        raise
    except ValueError:
        raise CalcError("a function or power got a value it does not take") from None
    if reader.at < len(tokens):
        raise CalcError(f"“{tokens[reader.at][1]}” is not expected there")
    if not math.isfinite(value):
        raise CalcError("the result is too large")
    return value


class _Reader:
    def __init__(self, tokens: list[tuple[str, str]], earlier: Mapping[str, float]) -> None:
        self.tokens = tokens
        self.earlier = earlier
        self.at = 0
        self.depth = 0

    def take(self, *signs: str) -> str:
        """Take the next token if it is one of these signs."""
        if self.at < len(self.tokens):
            kind, text = self.tokens[self.at]
            if kind == "sign" and text in signs:
                self.at += 1
                return text
        return ""

    def sum(self) -> float:
        value = self.product()
        while sign := self.take("+", "-"):
            value = value + self.product() if sign == "+" else value - self.product()
        return value

    def product(self) -> float:
        value = self.signed()
        while sign := self.take("*", "/"):
            value = value * self.signed() if sign == "*" else value / self.signed()
        return value

    def signed(self) -> float:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise CalcError("it has too many brackets or signs")
        if sign := self.take("-", "+"):
            value = -self.signed() if sign == "-" else self.signed()
        else:
            value = self.atom()
            if self.take("^", "**"):
                value = math.pow(value, self.signed())
        self.depth -= 1
        return value

    def bracket(self) -> float:
        value = self.sum()
        if not self.take(")"):
            raise CalcError("a bracket is not closed")
        return value

    def atom(self) -> float:
        if self.take("("):
            return self.bracket()
        if self.at >= len(self.tokens):
            raise CalcError("it ends too early")
        kind, text = self.tokens[self.at]
        self.at += 1
        if kind == "number":
            return float(text)
        if text in _FUNCTIONS:
            if not self.take("("):
                raise CalcError(f"{text} needs brackets")
            return _FUNCTIONS[text](self.bracket())
        if text in ("pi", "e"):
            return math.pi if text == "pi" else math.e
        if text in self.earlier:
            return self.earlier[text]
        raise CalcError(f"“{text[:20]}” is not known")
