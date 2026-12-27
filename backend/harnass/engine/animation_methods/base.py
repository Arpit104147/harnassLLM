"""What a message asks for: which known method, and with which numbers and words."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from harnass.engine.animation_board import Board


_NUMBER = r"-?\d+(?:\.\d+)?"
_RUN_RE = re.compile(rf"{_NUMBER}(?:(?:\s*[,;]\s*(?:and\s+)?|\s+and\s+|\s+){_NUMBER})+")


def _value(text: str) -> float | int:
    return float(text) if "." in text else int(text)


class Ask:
    """The numbers and words of a message. What is missing or does not fit is taken from an example."""

    def __init__(self, text: str) -> None:
        self.raw = " ".join(text.replace("“", '"').replace("”", '"').split())
        self.text = self.raw.lower()
        # What has to be said when the picture is not exactly about what was asked
        self.note = ""

    def has(self, pattern: str) -> bool:
        return re.search(rf"\b(?:{pattern})\b", self.text) is not None

    def number(self, names: str, default: float, low: float = -1e6, high: float = 1e6) -> float | int:
        """Return the number behind one of the words, such as `capacity 7` or `k = 3`."""
        found = re.search(
            rf"\b(?:{names})(?:\s+(?:of|is|be|to|value|number|size|=))*\s*[=:]?\s*({_NUMBER})(?!\d|\s*[,;]?\s*-?\d)", self.text
        )
        value = _value(found[1]) if found else default
        return value if low <= value <= high else default

    def numbers(self, default: Sequence[float], *, name: str = "", most: int = 10, least: int = 3, low: float = -999, high: float = 9999) -> list:
        """Return the longest row of numbers, or the one behind a word such as `burst`."""
        if name:
            found = re.search(rf"\b(?:{name})\b[^\d\-]{{0,24}}({_RUN_RE.pattern})", self.text)
            rows = [found[1]] if found else []
        else:
            rows = sorted(_RUN_RE.findall(self.text), key=lambda r: -len(re.findall(_NUMBER, r)))
        row = [_value(n) for n in re.findall(_NUMBER, rows[0])] if rows else []
        if len(row) > most:
            row, self.note = row[:most], f"Only the first {most} numbers are shown."
        if least <= len(row) and all(low <= n <= high for n in row):
            return row
        if len(row) >= least:
            self.note = "These are example numbers, because yours do not fit in here."
        return list(default)

    def word(self, default: str, *, after: str = "of|for|in|on|word|string|text|is", most: int = 12, least: int = 2) -> str:
        """Return a word in quotes, in capital letters, or behind one of some words and a colon."""
        for pattern in (r"[\"'`]([\w ]+)[\"'`]", r"\b([A-Z]{2,}[A-Z0-9]*)\b", rf"\b(?:{after})\s*[:=]\s*(\w+)"):
            for found in re.findall(pattern, self.raw):
                if least <= len(found) <= most and found not in _SHORTENINGS:
                    return found
        return default

    def pair(self, first: str, second: str, most: int = 8) -> tuple[str, str]:
        """Return two words, such as in `between KITTEN and SITTING`."""
        for pattern in (r"[\"'`](\w+)[\"'`][^\"'`\w]+(?:and|to|with|,)?\s*[\"'`](\w+)[\"'`]", r"\b(?:between|of|from|for)\s+([A-Za-z]+)\s+(?:and|to|with)\s+([A-Za-z]+)\b"):
            found = re.search(pattern, self.raw)
            if found and all(2 <= len(w) <= most for w in found.groups()) and not {w.lower() for w in found.groups()} & _NO_EXAMPLE:
                return found[1], found[2]
        return first, second


_SHORTENINGS = frozenset("BST BFS DFS LRU FIFO LIFO LCS LIS KMP DP CPU OS AI ML SQL TCP IP UDP DNS HTTP HTTPS OSI AVL MST FCFS SJF SRTF RR DNA RNA GCD HCF LCM SHM RC AM FM PWM CRC RSA XOR AND OR NOT NAND NOR XNOR CSS HTML API URL".split())
_NO_EXAMPLE = frozenset("two the strings string words word sequences left right top bottom start end start both one another".split())

Draw = Callable[[Board, Ask], None]


@dataclass(frozen=True)
class Method:
    """A method the app can carry out itself. Those of one `group` can be compared with the same numbers."""

    name: str
    said: re.Pattern[str]
    draw: Draw
    group: str


METHODS: list[Method] = []


def method(name: str, said: str, group: str = "") -> Callable[[Draw], Draw]:
    """Register the function that draws a method, with the words that people use for it."""

    def keep(draw: Draw) -> Draw:
        METHODS.append(Method(name, re.compile(rf"\b(?:{said})\b", re.IGNORECASE), draw, group))
        return draw

    return keep
