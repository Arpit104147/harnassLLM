"""The drawing board of an animation: boxes, dots, lines and curves that the app places itself.

Everything on the board has a name. A step keeps only what became different, and the interface moves a
thing from its old place to its new one, because its name stays the same. The helpers at the end know how
to draw a row of cells, a table, a net of dots, a curve with axes, and messages between several parties.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from harnass.engine.animation import Animation, Step


WIDTH = 760
MOST_BOARD_STEPS = 48
Item = dict[str, Any]
Point = tuple[float, float]

_NARROW, _BROAD = frozenset("iljtfrI.,:;'|!()[] -/"), frozenset("mwMW@%→←∞")


def wide(text: str, size: float = 14) -> float:
    """Guess how wide a line of text gets, rather too wide than too narrow."""
    units = sum(4.4 if c in _NARROW else 12.2 if c in _BROAD else 9.4 if c.isupper() or ord(c) > 0x2000 else 8 for c in text)
    return units * size / 14


def cut(text: str, width: float, size: float = 14) -> str:
    """Shorten a line until it fits."""
    if not text or wide(text, size) <= width:
        return text
    while text and wide(text + "…", size) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def wrap(text: str, width: float, size: float = 14, most: int = 3) -> str:
    """Break a text into at most so many lines."""
    lines: list[str] = []
    for word in text.split():
        if lines and wide(f"{lines[-1]} {word}", size) <= width:
            lines[-1] += f" {word}"
        else:
            lines.append(word)
    if len(lines) > most:
        lines = [*lines[: most - 1], " ".join(lines[most - 1 :])]
    return "\n".join(cut(line, width, size) for line in lines)


def number(value: float) -> str:
    """Write a number without needless digits."""
    if isinstance(value, float) and math.isinf(value):
        return "∞"
    return str(int(value)) if value == int(value) else f"{value:.3g}" if abs(value) < 1 else f"{value:.2f}".rstrip("0").rstrip(".")


def listed(items: Iterable[Any]) -> str:
    """Write a list as in a sentence: a, b and c."""
    names = [number(i) if isinstance(i, int | float) else str(i) for i in items]
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]])) if names else "nothing"


class Board:
    """What is drawn right now, and the pictures of all steps so far."""

    def __init__(self, title: str = "") -> None:
        self.title = title
        self.now: dict[str, Item] = {}
        # What a comparison of two methods can be about, such as the number of steps
        self.count: dict[str, Any] = {}
        self._once: set[str] = set()
        self._looked: dict[str, str] = {}
        self._shots: list[tuple[str, str, bool, dict[str, Item]]] = []

    # What can be drawn. `once` means only in the next step

    def put(self, name: str, kind: str, once: bool = False, **values: Any) -> str:
        kept = {k: round(v, 1) if isinstance(v, float) else v for k, v in values.items() if v or v == 0 and k == "text"}
        self.now[name] = {"kind": kind, **kept}
        self._looked.pop(name, None)
        if once:
            self._once.add(name)
        else:
            self._once.discard(name)
        return name

    def box(self, name: str, x: float, y: float, w: float, h: float, text: Any = "", tone: str = "", **more: Any) -> str:
        """Draw a box. Its text gets smaller, and then shorter, until it fits."""
        size, said = more.pop("size", 14), str(text)
        while size > 11 and any(wide(line, size) > w - 6 for line in said.split("\n")):
            size -= 1
        said = "\n".join(cut(line, w - 4, size) for line in said.split("\n"))
        return self.put(name, "box", x=x, y=y, w=w, h=h, text=said, tone=tone, size=0 if size == 14 else size, **more)

    def dot(self, name: str, x: float, y: float, text: Any = "", tone: str = "", r: float = 21, **more: Any) -> str:
        return self.put(name, "dot", x=x, y=y, r=r, text=cut(str(text), r * 2 + 6, 13), tone=tone, **more)

    def text(self, name: str, x: float, y: float, text: Any, tone: str = "", size: float = 14, align: str = "", **more: Any) -> str:
        """Write a line. `x` is its middle, or its beginning with `align="left"`."""
        return self.put(name, "text", x=x, y=y, text=str(text), tone=tone, size=0 if size == 14 else size, align=align, **more)

    def line(self, name: str, x: float, y: float, x2: float, y2: float, text: Any = "", tone: str = "", **more: Any) -> str:
        """Draw a line, with `arrow=True` and `dash=True` if wanted."""
        return self.put(name, "line", x=x, y=y, x2=x2, y2=y2, text=str(text), tone=tone, **more)

    def path(self, name: str, points: Iterable[Point], tone: str = "", **more: Any) -> str:
        """Draw a curve through points, or with `area=True` what is inside of them."""
        return self.put(name, "path", points=[[round(x, 1), round(y, 1)] for x, y in points], tone=tone, **more)

    def icon(self, name: str, x: float, y: float, picture: str, size: float = 48, tone: str = "", **more: Any) -> str:
        return self.put(name, "icon", x=x, y=y, picture=picture, size=size, tone=tone, **more)

    def pointer(self, name: str, x: float, y: float, text: str, tone: str = "", **more: Any) -> str:
        """Point at a spot from above, or with `up=True` from below."""
        return self.put(name, "pointer", x=x, y=y, text=text, tone=tone, **more)

    def mover(self, name: str, points: Iterable[Point], seconds: float = 1.6, picture: str = "", text: str = "", **more: Any) -> str:
        """Let something travel along points as long as the step is shown, in equal times from point to point."""
        way = [[round(x, 1), round(y, 1)] for x, y in points]
        return self.put(name, "mover", once=True, points=way, seconds=seconds, picture=picture, text=text, **more)

    def big(self, text: str, y: float = 110) -> None:
        """Write something large in the middle, only for the next step."""
        size = 34
        while size > 16 and wide(text, size) > WIDTH - 80:
            size -= 2
        self.text("big", WIDTH / 2, y, text, "accent", size, once=True)

    # Changes

    def change(self, name: str, **values: Any) -> None:
        if name in self.now:
            item = dict(self.now[name])
            for key, value in values.items():
                item.pop(key, None)
                if key == "text":
                    item[key] = str(value)
                elif value:
                    item[key] = round(value, 1) if isinstance(value, float) else value
            self.now[name] = item

    def tone(self, tone: str, *names: str) -> None:
        """Colour something for good: done, bad, soft, faint, or nothing."""
        for name in names:
            self._looked.pop(name, None)
            self.change(name, tone=tone)

    def look(self, *names: str, tone: str = "active") -> None:
        """Colour something in the next step only."""
        for name in names:
            if name in self.now:
                before = self._looked.get(name, self.now[name].get("tone", ""))
                self.change(name, tone=tone)
                self._looked[name] = before

    def remove(self, *names: str) -> None:
        """Take something away. A star at the end means everything that begins like this."""
        for name in names:
            for found in [n for n in self.now if n.startswith(name[:-1])] if name.endswith("*") else [name]:
                self.now.pop(found, None)
                self._looked.pop(found, None)

    def step(self, title: str, say: str, *, minor: bool = False) -> None:
        """Keep the picture as it is now. A `minor` step may be left out when there are too many."""
        self._shots.append((title, say, minor, dict(self.now)))
        for name in self._once:
            self.now.pop(name, None)
        for name, tone in self._looked.items():
            self.change(name, tone=tone)
        self._once, self._looked = set(), {}

    def result(self, facts: dict[str, Any]) -> None:
        """Write short facts below everything, for the last step. A comparison of two methods reads them too."""
        self.count = facts
        said = [f"{name}: {number(v) if isinstance(v, int | float) else v}" for name, v in facts.items()]
        top = max((bottom(item) for item in self.now.values()), default=200) + 16
        long = [wide(f, 13) + 26 for f in said]
        x = (WIDTH - sum(long) - 10 * (len(long) - 1)) / 2
        for idx, (fact, w) in enumerate(zip(said, long, strict=True)):
            self.box(f"fact{idx}", x, top, w, 28, fact, "soft", size=13, round=14)
            x += w + 10

    def finish(self, most: int = MOST_BOARD_STEPS) -> Animation:
        """Return the animation: only what is different in every step."""
        shots = list(self._shots)
        while len(shots) > most and any(minor for _, _, minor, _ in shots):
            # The first rounds stay as they are, and later ones get shorter
            last = max(i for i, shot in enumerate(shots) if shot[2])
            shots.pop(last)
        if len(shots) > most:
            shots = [*shots[: most - 1], shots[-1]]
        steps, before = [], {}
        for title, say, _, picture in shots:
            new = {name: item for name, item in picture.items() if before.get(name) != item}
            steps.append(Step(title=title, say=say, put=new, gone=[n for n in before if n not in picture]))
            before = picture
        height = max((bottom(i) for _, _, _, p in shots for i in p.values()), default=0) + 14
        return Animation(title=self.title, steps=steps, ready=len(steps), height=max(150, math.ceil(height)))


def edges_of(item: Item) -> tuple[float, float, float, float]:
    """Return left, top, right and bottom of something on the board."""
    x, y, kind = item.get("x", 0), item.get("y", 0), item["kind"]
    if kind == "box":
        lift = 7 if item.get("deep") else 0
        return x, y - lift, x + item.get("w", 0) + lift, y + item.get("h", 0)
    if kind == "dot":
        r = item["r"]
        return x - r, y - r, x + r, y + r + (16 if item.get("below") else 0)
    if kind == "icon":
        half = item["size"] / 2
        return x - half, y - half, x + half, y + half
    if kind in ("path", "mover"):
        xs, ys = [p[0] for p in item["points"]], [p[1] for p in item["points"]]
        return min(xs), min(ys), max(xs), max(ys)
    if kind == "line":
        return min(x, item.get("x2", 0)), min(y, item.get("y2", 0)), max(x, item.get("x2", 0)), max(y, item.get("y2", 0))
    size = item.get("size", 14)
    w = wide(item.get("text", ""), size)
    if kind == "pointer":
        top = y + 8 if item.get("up") else y - 26
        return x - w / 2, top, x + w / 2, top + 18
    left = x if item.get("align") == "left" else x - w if item.get("align") == "right" else x - w / 2
    return left, y - size, left + w, y + size * 0.3


def bottom(item: Item) -> float:
    return edges_of(item)[3]


class Row:
    """Cells side by side, such as an array. A cell keeps its name when it moves, so everybody sees it move."""

    def __init__(
        self, b: Board, key: str, values: Sequence[Any], y: float = 120, *, size: float = 0, left: float | None = None,
        places: int = 0, numbers: bool = True, bars: bool = False, gap: float = 9, first: int = 0, tone: str = "",
    ) -> None:  # fmt: skip
        self.b, self.key, self.y, self.values, self.bars, self.gap = b, key, y, list(values), bars, gap
        places = max(places, len(values), 1)
        self.size = size or min(62, (WIDTH - 90 + gap) / places - gap)
        self.high = 170 if bars else min(48, self.size)
        self.left = left if left is not None else (WIDTH - places * (self.size + gap) + gap) / 2
        self.most = max((abs(v) for v in values if isinstance(v, int | float)), default=1) or 1
        self.least = min((v for v in values if isinstance(v, int | float)), default=0) if bars else 0
        self.cells = [f"{key}{i}" for i in range(len(values))]
        self.made = len(values)
        for i in range(len(values)):
            self._draw(i, tone)
        if numbers:
            for i in range(places):
                b.text(f"{key}#{i}", self.middle(i), self.floor + 17, i + first, "faint", 12)

    @property
    def floor(self) -> float:
        return self.y + self.high

    def x(self, i: float) -> float:
        return self.left + i * (self.size + self.gap)

    def middle(self, i: float) -> float:
        return self.x(i) + self.size / 2

    def _draw(self, i: int, tone: str = "") -> None:
        value = self.values[i]
        low = min(0, self.least)
        high = 30 + (self.high - 30) * (value - low) / ((self.most - low) or 1) if self.bars else self.high
        said = number(value) if isinstance(value, int | float) else value
        self.b.box(self.cells[i], self.x(i), self.floor - high, self.size, high, said, tone, deep=True, foot=self.bars)

    def _place(self, i: int) -> None:
        self.b.change(self.cells[i], x=self.x(i))

    def set(self, i: int, value: Any, tone: str = "") -> None:
        self.values[i] = value
        self._draw(i, tone)

    def add(self, value: Any, tone: str = "") -> int:
        """Put one more cell at the end."""
        self.values.append(value)
        self.cells.append(f"{self.key}{self.made}")
        self.made += 1
        self._draw(len(self.values) - 1, tone)
        return len(self.values) - 1

    def take(self, i: int) -> None:
        """Take a cell out. The others move up."""
        self.b.remove(self.cells.pop(i))
        self.values.pop(i)
        for k in range(i, len(self.values)):
            self._place(k)

    def swap(self, i: int, j: int) -> None:
        for kept in (self.values, self.cells):
            kept[i], kept[j] = kept[j], kept[i]
        self._place(i)
        self._place(j)

    def shift(self, start: int, to: int) -> None:
        """Take a cell out and put it in at another place."""
        for kept in (self.values, self.cells):
            kept.insert(to, kept.pop(start))
        for k in range(min(start, to), max(start, to) + 1):
            self._place(k)

    def tone(self, tone: str, *places: int) -> None:
        self.b.tone(tone, *(self.cells[i] for i in places if 0 <= i < len(self.cells)))

    def look(self, *places: int, tone: str = "active") -> None:
        self.b.look(*(self.cells[i] for i in places if 0 <= i < len(self.cells)), tone=tone)

    def point(self, name: str, i: float, text: str, *, up: bool = False, once: bool = True, tone: str = "") -> None:
        """Put a small arrow with a word above a cell, or below its number."""
        top = self.floor - self.high - 9
        self.b.pointer(f"{self.key}^{name}", self.middle(i), self.floor + 24 if up else top, text, tone, up=up, once=once)

    def frame(self, name: str, start: int, end: int, *, once: bool = True, text: str = "") -> None:
        """Draw a frame around cells."""
        x, w = self.x(start) - 5, (end - start + 1) * (self.size + self.gap) - self.gap + 16
        self.b.box(f"{self.key}[{name}", x, self.y - 13, w, self.high + 19, "", "frame", once=once, round=8)
        if text:
            self.b.text(f"{self.key}[{name}t", x + w / 2, self.y - 20, text, "accent", 13, once=once)


class Table:
    """A table whose cells fill up. Cells are named by row and column."""

    def __init__(
        self, b: Board, key: str, rows: int, columns: int, *, y: float = 20, x: float | None = None, w: float = 0, h: float = 32,
        head: Sequence[Any] = (), side: Sequence[Any] = (), side_w: float = 0, corner: str = "", most: float = WIDTH - 60,
    ) -> None:  # fmt: skip
        self.b, self.key, self.rows, self.columns = b, key, rows, columns
        self.side_w = side_w or (max((wide(str(s), 13) for s in side), default=0) + 18 if side else 0)
        self.w = w or min(86, (most - self.side_w) / columns)
        self.h = h
        self.left = (x if x is not None else (WIDTH - self.side_w - self.w * columns) / 2) + self.side_w
        self.top = y + (h if head else 0)
        for c, name in enumerate(head):
            b.box(f"{key}h{c}", self.left + c * self.w, y, self.w, h, name, "head", size=13)
        for r, name in enumerate(side):
            b.box(f"{key}s{r}", self.left - self.side_w, self.top + r * h, self.side_w, h, name, "head", size=13)
        if corner and head and side:
            b.box(f"{key}c", self.left - self.side_w, y, self.side_w, h, corner, "head", size=12)
        for r in range(rows):
            for c in range(columns):
                self.set(r, c, "")

    def name(self, r: int, c: int) -> str:
        return f"{self.key}{r},{c}"

    def set(self, r: int, c: int, text: Any, tone: str = "") -> None:
        said = number(text) if isinstance(text, int | float) else text
        self.b.box(self.name(r, c), self.left + c * self.w, self.top + r * self.h, self.w, self.h, said, tone)

    def tone(self, tone: str, *cells: tuple[int, int]) -> None:
        self.b.tone(tone, *(self.name(*cell) for cell in cells))

    def look(self, *cells: tuple[int, int], tone: str = "active") -> None:
        self.b.look(*(self.name(*cell) for cell in cells), tone=tone)

    def middle(self, r: int, c: int) -> Point:
        return self.left + (c + 0.5) * self.w, self.top + (r + 0.5) * self.h

    @property
    def bottom(self) -> float:
        return self.top + self.rows * self.h

    @property
    def right(self) -> float:
        return self.left + self.columns * self.w


class Net:
    """Dots with lines between them, such as a tree, a graph or the states of something."""

    def __init__(self, b: Board, key: str = "", r: float = 21, arrows: bool = False) -> None:
        self.b, self.key, self.r, self.arrows = b, key, r, arrows
        self.at: dict[Any, Point] = {}
        self.lines: dict[tuple[Any, Any], str] = {}

    def dot(self, node: Any, x: float, y: float, text: Any = None, tone: str = "") -> str:
        self.at[node] = (x, y)
        said = node if text is None else text
        return self.b.dot(self.name(node), x, y, number(said) if isinstance(said, int | float) else said, tone, self.r)

    def name(self, node: Any) -> str:
        return f"{self.key}n:{node}"

    def edge(self, a: Any, b: Any) -> str:
        """Return the name of the line between two dots, whichever way it was drawn."""
        return self.lines.get((a, b)) or self.lines.get((b, a)) or f"{self.key}e:{a}-{b}"

    def link(self, a: Any, b: Any, text: Any = "", tone: str = "", arrow: bool | None = None, aside: float = 0, **more: Any) -> str:
        """Draw a line from the rim of one dot to the rim of the other, or a little beside the middle."""
        (x, y), (x2, y2) = self.at[a], self.at[b]
        long = math.hypot(x2 - x, y2 - y) or 1
        dx, dy = -(y2 - y) / long * aside, (x2 - x) / long * aside
        x, y, x2, y2 = x + dx, y + dy, x2 + dx, y2 + dy
        ux, uy = (x2 - x) / long * (self.r + 1), (y2 - y) / long * (self.r + 1)
        self.lines[a, b] = name = f"{self.key}e:{a}-{b}"
        said = number(text) if isinstance(text, int | float) else text
        arrow = self.arrows if arrow is None else arrow
        return self.b.line(name, x + ux, y + uy, x2 - ux, y2 - uy, said, tone, arrow=arrow, **more)

    def move(self, node: Any, x: float, y: float) -> None:
        self.at[node] = (x, y)
        self.b.change(self.name(node), x=x, y=y)

    def tone(self, tone: str, *nodes: Any) -> None:
        self.b.tone(tone, *(self.name(n) for n in nodes))

    def look(self, *nodes: Any, tone: str = "active") -> None:
        self.b.look(*(self.name(n) for n in nodes), tone=tone)

    def note(self, node: Any, text: str, *, once: bool = False, dy: float = 0) -> None:
        """Write something small below a dot, such as its distance."""
        x, y = self.at[node]
        self.b.text(f"{self.key}d:{node}", x, y + self.r + 15 + dy, text, "accent", 12, once=once)


def tree_places(children: dict[Any, list[Any]], root: Any) -> dict[Any, tuple[float, int]]:
    """Return a column and a depth for every node. Leaves stand side by side, and parents in the middle above."""
    places: dict[Any, tuple[float, int]] = {}
    leaves = 0.0

    def place(node: Any, depth: int) -> float:
        nonlocal leaves
        below = [place(child, depth + 1) for child in children.get(node, [])]
        if below:
            x = (below[0] + below[-1]) / 2
        else:
            x, leaves = leaves, leaves + 1
        places[node] = (x, depth)
        return x

    place(root, 0)
    return places


def spread(places: dict[Any, tuple[float, int]], *, top: float = 40, down: float = 66, left: float = 40, right: float = WIDTH - 40) -> dict[Any, Point]:
    """Turn columns and depths into points of the board."""
    columns = [x for x, _ in places.values()]
    first, last = min(columns), max(columns)
    step = min(86.0, (right - left) / (last - first)) if last > first else 0
    middle = (left + right) / 2 - (last + first) / 2 * step
    return {node: (middle + x * step, top + depth * down) for node, (x, depth) in places.items()}


def ring(names: Sequence[Any], x: float, y: float, rx: float, ry: float, start: float = -90) -> dict[Any, Point]:
    """Return points around a middle, the first one at the top."""
    turn = [math.radians(start + 360 * i / len(names)) for i in range(len(names))]
    return {name: (x + rx * math.cos(a), y + ry * math.sin(a)) for name, a in zip(names, turn, strict=True)}


def marks(low: float, high: float, count: int = 5) -> list[float]:
    """Return round numbers for the marks of an axis."""
    rough = (high - low) / count or 1
    power = 10 ** math.floor(math.log10(rough))
    step = next(m * power for m in (1, 2, 5, 10) if m * power >= rough * 0.999)
    first = math.ceil(low / step - 1e-9)
    return [round(i * step, 10) for i in range(first, int(math.floor(high / step + 1e-9)) + 1)]


class Plot:
    """Two axes with curves, dots and lines, given in their own numbers."""

    def __init__(
        self, b: Board, xs: Point, ys: Point, *, key: str = "", x: float = 66, y: float = 26, w: float = 630, h: float = 240,
        names: tuple[str, str] = ("", ""), ticks: tuple[bool, bool] = (True, True), unit: tuple[str, str] = ("", ""),
    ) -> None:  # fmt: skip
        self.b, self.key, self.xs, self.ys = b, key, xs, ys
        self.x0, self.y0, self.w, self.h = x, y, w, h
        zero_y = min(max(0.0, ys[0]), ys[1])
        zero_x = min(max(0.0, xs[0]), xs[1])
        left, floor = self.at(xs[0], zero_y)
        middle, top = self.at(zero_x, ys[1])
        b.line(f"{key}ax", left, floor, x + w + 10, floor, tone="axis", arrow=True)
        b.line(f"{key}ay", middle, y + h, middle, top - 10, tone="axis", arrow=True)
        if ticks[0]:
            for n in marks(*xs, 6):
                if n or ys[0] >= 0:
                    b.text(f"{key}tx{n}", self.at(n, 0)[0], min(floor, y + h) + 17, number(n) + unit[0], "faint", 12)
        if ticks[1]:
            for n in marks(*ys, 4):
                if n or xs[0] >= 0:
                    b.text(f"{key}ty{n}", middle - 8, self.at(0, n)[1] + 4, number(n) + unit[1], "faint", 12, "right")
        if names[0]:
            b.text(f"{key}nx", x + w, y + h + (34 if ticks[0] else 20), names[0], "soft", 13, "right")
        if names[1]:
            b.text(f"{key}ny", middle + 8, y - 8, names[1], "soft", 13, "left")

    def at(self, x: float, y: float) -> Point:
        (x1, x2), (y1, y2) = self.xs, self.ys
        return self.x0 + (x - x1) / (x2 - x1) * self.w, self.y0 + self.h - (y - y1) / (y2 - y1) * self.h

    def line_of(self, f: Callable[[float], float], low: float | None = None, high: float | None = None, count: int = 90) -> list[Point]:
        """Return the points of a function that lie in the picture."""
        low, high = self.xs[0] if low is None else low, self.xs[1] if high is None else high
        found = []
        for i in range(count + 1):
            x = low + (high - low) * i / count
            try:
                y = f(x)
            except (ValueError, ZeroDivisionError, OverflowError):
                continue
            room = (self.ys[1] - self.ys[0]) * 0.03
            if isinstance(y, float | int) and self.ys[0] - room <= y <= self.ys[1] + room:
                found.append(self.at(x, y))
        return found

    def curve(self, name: str, f: Callable[[float], float], tone: str = "active", low: float | None = None, high: float | None = None, **more: Any) -> None:
        points = self.line_of(f, low, high)
        if len(points) > 1:
            self.b.path(f"{self.key}{name}", points, tone, **more)

    def area(self, name: str, f: Callable[[float], float], low: float, high: float, tone: str = "soft") -> None:
        """Fill what lies between a curve and the axis."""
        points = [self.at(low, 0), *self.line_of(f, low, high, 40), self.at(high, 0)]
        self.b.path(f"{self.key}{name}", points, tone, area=True)

    def dot(self, name: str, x: float, y: float, text: str = "", tone: str = "active", dy: float = -14, dx: float = 0, r: float = 6) -> None:
        px, py = self.at(x, y)
        self.b.dot(f"{self.key}{name}", px, py, "", tone, r)
        self.b.remove(f"{self.key}{name}~")
        if text:
            half = wide(text, 13) / 2 + 4
            self.b.text(f"{self.key}{name}~", min(max(px + dx, half), WIDTH - half), max(14, py + dy), text, "", 13)

    def line(self, name: str, x: float, y: float, x2: float, y2: float, tone: str = "", **more: Any) -> None:
        (a, b), (c, d) = self.at(x, y), self.at(x2, y2)
        self.b.line(f"{self.key}{name}", a, b, c, d, tone=tone, **more)


class Lanes:
    """Messages between two or more parties, one below the other, as time goes down."""

    def __init__(self, b: Board, who: Sequence[tuple[str, str]], key: str = "", down: float = 42) -> None:
        self.b, self.key, self.who, self.down = b, key, [name for name, _ in who], down
        apart = min(300.0, (WIDTH - 130) / max(1, len(who) - 1))
        left = WIDTH / 2 - apart * (len(who) - 1) / 2
        self.x = {name: left + apart * i for i, (name, _) in enumerate(who)}
        self.y = 100.0
        for name, picture in who:
            b.icon(f"{key}i:{name}", self.x[name], 32, picture, 42)
            b.text(f"{key}w:{name}", self.x[name], 72, cut(name, min(apart, 180) - 8), bold=True)
        self._grow()

    def _grow(self) -> None:
        for name in self.who:
            self.b.line(f"{self.key}l:{name}", self.x[name], 82, self.x[name], self.y + 4, tone="lane")

    def send(self, a: str, b: str, words: str, *, lost: bool = False, tone: str = "") -> None:
        """Draw one more message. A lost one ends in the middle."""
        self.y += self.down
        self._grow()
        x, x2 = self.x[a], self.x[b]
        side = 1 if x2 > x else -1
        end = (x + x2) / 2 if lost else x2 - 3 * side
        row = f"{self.key}m{self.y:.0f}"
        self.b.line(row, x + 3 * side, self.y - 8, end, self.y, tone="bad" if lost else tone or "accent", arrow=not lost, dash=lost)
        self.b.text(f"{row}t", (x + x2) / 2, self.y - 13, cut(words, abs(x2 - x) - 12, 13), "bad" if lost else "", 13)
        if lost:
            self.b.text(f"{row}x", end + 9 * side, self.y + 5, "✕", "bad", 15)
        self.b.mover(f"{self.key}go", [(x + 3 * side, self.y - 8), (end, self.y)], 1.3)

    def note(self, who: str, words: str, tone: str = "soft") -> None:
        """Write what one of them does now, on its own line."""
        self.y += self.down
        self._grow()
        w = min(wide(words, 13) + 22, 230)
        x = min(max(self.x[who] - w / 2, 6), WIDTH - w - 6)
        self.b.box(f"{self.key}m{self.y:.0f}", x, self.y - 22, w, 26, words, tone, size=13, round=13)


class Paper:
    """Lines of a calculation, one below the other. The newest one stands out."""

    def __init__(self, b: Board, x: float = WIDTH / 2, y: float = 36, w: float = 520, down: float = 46, size: float = 18) -> None:
        self.b, self.x, self.y, self.w, self.down, self.size, self.n = b, x, y, w, down, size, 0

    def write(self, line: str, title: str, say: str, tone: str = "soft") -> None:
        self.b.box(f"line{self.n}", self.x - self.w / 2, self.y + self.n * self.down - 18, self.w, 36, line, "flat", size=self.size)
        self.b.look(f"line{self.n}", tone=tone)
        self.n += 1
        self.b.step(title, say)
