"""Animations of known methods. The app calculates every step itself.

So they are right with every model, need none, and are there at once. The numbers and words come from the
message, or from an example. Two methods in one message are shown one after the other, and then side by side.
"""

from __future__ import annotations

import re
from typing import Any

from harnass.engine.animation import Animation
from harnass.engine.animation_board import WIDTH, Board, Table, listed, number, wide
from harnass.engine.animation_methods import arrays, codes, curves, graphs, learning, life, lists, maths, scripts, systems, tables, trees  # noqa: F401
from harnass.engine.animation_methods.base import METHODS, Ask, Method


MOST_METHODS = 3
_MOST_STEPS_OF_ONE = {1: 48, 2: 24, 3: 16}
# These say nothing about what is wanted, or only where the numbers are
_PLAIN = frozenset(
    """a an the this that these those it its of in on at to for from by with without and or vs versus between both each every all any
    into using use uses used via as is are was be been being i im me my we our us you your he she they their how does do did doing
    work works working worked happens happen what whats which why when where who explain explains explained explaining explanation
    show shows showing shown draw draws make makes create give gives tell teach help understand learn learning about please pls plz
    animate animated animates animation animations visual visually visualise visualize visualisation visualization picture pictures
    diagram video example examples sample samples simple simply easy easily basic basics short small big step steps stepwise wise
    algorithm algorithms algo method methods technique techniques approach process procedure logic program data structure structures
    array arrays list lists element elements item items number numbers digit digits value values key keys node nodes edge edges input
    inputs problem problems question find finds finding search searching sort sorts sorted sorting unsorted order ordered ascending
    descending insert inserts inserting insertion delete deletes deleting deletion remove removing add adds adding addition operation
    operations beginner beginners student students kid kids child children exam exams class college school university btech gate
    detail details detailed properly fully full whole complete completely correct correctly exactly clear clearly nice cool good best
    one two three four five some first last next given following concept concepts idea topic topics lesson tutorial demo live real
    computer science cs dsa os ds hi hey hello ok now then also very just only want need can could would will should let lets get
    string strings word words letter letters text character characters table tables row rows column columns size length capacity
    weight weights cost costs profit profits price prices target sum total quantum burst arrival arrivals time times frame frames
    page pages reference references process processes request requests head start end source k n x y m pivot middle median graph
    tree binary linked single double singly doubly stack queue memory result results output again behind inside under hood
    compare comparing comparison compared difference differences different better faster than versus""".split()
)


_COMPARES_RE = re.compile(r"\b(?:vs\.?|versus|difference|differences|compare|compared|comparison|better)\b", re.IGNORECASE)
_ABOUT_RE = re.compile(r"\b(?:types?|kinds?|classification|examples|applications?|uses?|history|advantages|disadvantages|importance|benefits|inventors?|causes|effects) of\b", re.IGNORECASE)
_PROOF_RE = re.compile(r"\b(?:deriv(?:e|ation of)|proof|prove|proving)\b", re.IGNORECASE)


def methods_in(text: str) -> list[Method]:
    """Return the known methods that a message names, in its order. The longest name counts."""
    found = [(m.start(), m.end(), method) for method in METHODS for m in method.said.finditer(text)]
    # "Infix to postfix using a stack" is not about the stack, and "Taylor series of sin x" not about the sine
    word = "using|via|through" if _COMPARES_RE.search(text) else "using|via|through|of"
    tools = [f for f in found if re.search(rf"\b(?:{word})(?: an?| the)? $", text[: f[0]], re.IGNORECASE)]
    if len(tools) < len(found):
        found = [f for f in found if f not in tools]
    kept: list[tuple[int, int, Method]] = []
    for start, end, method in sorted(found, key=lambda f: f[0] - f[1]):
        # "Bellman Ford shortest path" is one thing with two names, and the first one says more
        kept = [k for k in kept if k[0] not in (end, end + 1) or k[2].group == "line"]
        near = any(start in (e, e + 1) for _, e, m in kept if m.group != "line")
        if not near and all(end <= s or start >= e for s, e, _ in kept) and method not in (k[2] for k in kept):
            kept.append((start, end, method))
    return [method for _, _, method in sorted(kept, key=lambda k: k[0])][:MOST_METHODS]


def left_over(text: str, methods: list[Method]) -> list[str]:
    """Return the words that say more than the name of the methods and an example."""
    for method in methods:
        text = method.said.sub(" ", text)
    words = re.findall(r"[a-z]{3,}", re.sub(r"[\"'`][^\"'`]{1,14}[\"'`]", " ", text).lower())
    return [w for w in words if w not in _PLAIN]


def exact(text: str) -> Animation | None:
    """Draw the known methods that a message is about, or nothing if it is about something else, too."""
    methods = methods_in(text)
    if not methods or len(left_over(text, methods)) > 1 + len(methods) or _PROOF_RE.search(text):
        return None
    # The types, the history or the uses of something are another question, and so is what makes two things different
    if _ABOUT_RE.search(methods[0].said.sub("", text)) or _COMPARES_RE.search(text) and (len(methods) < 2 or len({m.group or m.name for m in methods}) > 1):
        return None
    ask = Ask(text)
    parts: list[tuple[Method, Board, Animation]] = []
    for method in methods:
        board = Board(method.name)
        method.draw(board, ask)
        animation = board.finish(_MOST_STEPS_OF_ONE[len(methods)])
        if ask.note:
            animation.steps[0].say += f" {ask.note}"
            ask.note = ""
        parts.append((method, board, animation))
    if len(parts) == 1:
        return parts[0][2]
    return _together(parts)


def _together(parts: list[tuple[Method, Board, Animation]]) -> Animation:
    """Put several methods one after the other, and compare them at the end."""
    names = [method.name for method, _, _ in parts]
    whole = Animation(title=" and ".join(names) if len(names) == 2 else listed(names))
    there: set[str] = set()
    for method, _, animation in parts:
        for idx, step in enumerate(animation.steps):
            if idx == 0:
                step.gone = sorted(there - set(step.put or {}))
            there = (there - set(step.gone)) | set(step.put or {})
            step.title = f"{method.name}: {step.title}"
            whole.steps.append(step)
        whole.height = max(whole.height, animation.height)
    if side := _side_by_side(parts):
        side.steps[0].gone = sorted(there - set(side.steps[0].put or {}))
        whole.steps += side.steps
        whole.height = max(whole.height, side.height)
    whole.ready = len(whole.steps)
    return whole


def _side_by_side(parts: list[tuple[Method, Board, Animation]]) -> Animation | None:
    """Compare what the methods found out about themselves."""
    rows = [name for name in parts[0][1].count if all(name in board.count for _, board, _ in parts)]
    if not rows:
        return None
    board = Board()
    names = [method.name for method, _, _ in parts]
    side = max(wide(r, 13) for r in rows) + 28
    table = Table(board, "vs", len(rows), len(parts), y=36, w=(WIDTH - 90 - side) / len(parts), h=42, head=names, side=rows, side_w=side)
    best = ""
    for r, name in enumerate(rows):
        values: list[Any] = [b.count[name] for _, b, _ in parts]
        for c, value in enumerate(values):
            table.set(r, c, value)
        if all(isinstance(v, int | float) for v in values) and len(set(values)) > 1:
            least = min(values)
            table.set(r, values.index(least), least, "done")
            best = best or f" {name}: {number(least)} with {names[values.index(least)]}, {listed([v for v in values if v != least])} with the other."
    board.step("Side by side", f"Both did the same job with the same numbers.{best}" if len(parts) == 2 else f"All did the same job.{best}")
    return board.finish()
