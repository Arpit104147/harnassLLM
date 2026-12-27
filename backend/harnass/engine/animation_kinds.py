"""Pictures that a model fills: a timeline, a comparison, a calculation, a curve and others.

For each kind there is one small question with a fixed form, a reader that repairs or refuses the answer, and
a drawing. The model only gives words and numbers. Where everything stands, the app decides.
"""

from __future__ import annotations

import ast
import math
import operator
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from harnass.engine import animation as scenes
from harnass.engine import code_walk
from harnass.engine.animation import Animation, clip, headline, known_name, picture_for, read_object
from harnass.engine.animation_board import WIDTH, Board, Paper, Plot, number, tree_places, wide, wrap
from harnass.engine.animation_methods.scripts import draw_layers, talk, way
from harnass.engine.small_jobs import shape


Found = dict[str, Any]
PLACES = "places"
_TEXT, _NUMBER = {"type": "string"}, {"type": "number"}
_PICTURE = {"type": "string", "enum": list(scenes.PICTURES)}
_SAY = 230


def _many(fewest: int, most: int, **parts: Any) -> Found:
    item = {"type": "object", "properties": parts, "required": list(parts), "additionalProperties": False}
    return {"type": "array", "items": item, "minItems": fewest, "maxItems": most}


def _one(**parts: Any) -> Found:
    return {"type": "object", "properties": parts, "required": list(parts), "additionalProperties": False}


@dataclass(frozen=True)
class Kind:
    """One way to show something."""

    name: str
    # What a model reads when it chooses
    good_for: str
    ask: str
    form: Found
    read: Callable[[Found], Found | None]
    # Places and things are drawn in the interface
    draw: Callable[[Board, Found], None] | None
    tokens: int = 800


def _items(found: Found, name: str, most: int, *needed: str) -> list[Found]:
    """Return the entries of a list that have everything they need."""
    items = found.get(name)
    return [i for i in items if isinstance(i, dict) and all(str(i.get(n, "")).strip() for n in needed)][:most] if isinstance(items, list) else []


def _title(found: Found) -> str:
    return clip(found.get("title"), 60)


# ---- Places, and things that move between them


def _read_places(found: Found) -> Found | None:
    if not (made := scenes.read_moves(found)):
        return None
    animation, busy = made
    still = busy * 2 < len(animation.steps)
    hint = "In most steps, a thing has to go to another place or turn into something else"
    return {"animation": animation, "wrong": [hint] if still else []}


# ---- What happened when


_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def _year(when: str) -> float | None:
    """Return a date as a number, to put events in order, or nothing if it is no date."""
    said = when.lower()
    if century := re.search(r"(\d{1,2})(?:st|nd|rd|th) c", said):
        year = (int(century[1]) - 1) * 100.0
    elif number_ := re.search(r"\b(\d{3,4})s?\b|\b(\d{1,5})(?= ?(?:bc|bce|ad)\b)", said):
        year = float(number_[1] or number_[2])
    else:
        return None
    month = next((i / 12 for i, m in enumerate(_MONTHS, 1) if re.search(rf"\b{m}", said)), 0.0)
    return -year if re.search(r"\bbc", said) else year + month


def _unique(items: list[Found]) -> list[Found]:
    """Leave out what is there twice."""
    return list({i["title"].lower(): i for i in reversed(items)}.values())[::-1]


def _read_timeline(found: Found) -> Found | None:
    events = [
        {"when": clip(e["when"], 16), "title": headline(e["title"], e["say"], 40), "say": clip(e["say"], _SAY), "picture": picture_for(e.get("picture"), e["title"])}
        for e in _items(found, "events", 8, "when", "title", "say")
    ]
    # Small models remember an early event late
    years = [_year(e["when"]) for e in events]
    if None not in years:
        events = [e for _, _, e in sorted((y, i, e) for i, (y, e) in enumerate(zip(years, events, strict=True)))]
    return {"title": _title(found), "steps": events} if len(events) >= 3 else None


def _draw_timeline(b: Board, data: Found) -> None:
    events = data["steps"]
    n = len(events)
    apart = (WIDTH - 130) / (n - 1)
    y = 160
    b.line("line", 30, y, WIDTH - 24, y, tone="axis", arrow=True)
    for i, event in enumerate(events):
        x = 65 + i * apart
        up = i % 2 == 0
        side = -1 if up else 1
        room = min(apart * 2 - 10, 190)
        b.dot(f"d{i}", x, y, "", "soft", 9)
        b.line(f"l{i}", x, y + side * 10, x, y + side * 34, tone="soft")
        b.text(f"w{i}", _inside(x, event["when"], 14), y - side * 18 + 5, event["when"], "accent", 14, bold=True)
        b.icon(f"i{i}", x, y + side * 58, event["picture"], 38)
        said = wrap(event["title"], room, 13, 2)
        lines = said.count("\n") + 1
        w = min(room, max(wide(line, 13) for line in said.split("\n")) + 10)
        b.box(f"t{i}", min(max(x - w / 2, 2), WIDTH - w - 2), y + side * 94 - lines * 9, w, lines * 18, said, "flat", size=13)
        b.look(f"d{i}", f"i{i}")
        b.step(f"{event['when']}: {event['title']}", event["say"])


def _inside(x: float, text: str, size: float) -> float:
    """Move the middle of a text so that it stays in the picture."""
    half = wide(text, size) / 2 + 3
    return min(max(x, half), WIDTH - half)


# ---- Two or more things side by side


def _read_comparison(found: Found) -> Found | None:
    things = [{"name": clip(t["name"], 24), "picture": picture_for(t.get("picture"), t["name"])} for t in _items(found, "things", 4, "name")]
    points = []
    for p in _items(found, "points", 7, "title", "say"):
        cells = [clip(c, 46) for c in p.get("cells") or [] if isinstance(c, str | int | float)]
        if len(cells) == len(things) and any(cells):
            points.append({"title": clip(p["title"], 26), "cells": cells, "say": clip(p["say"], _SAY)})
    result = clip(found.get("result"), _SAY)
    return {"title": _title(found), "things": things, "steps": points, "result": result} if len(things) > 1 and len(points) > 1 else None


def _draw_comparison(b: Board, data: Found) -> None:
    things, points = data["things"], data["steps"]
    side = min(150.0, max(wide(p["title"], 13) for p in points) + 20)
    w = min(250.0, (WIDTH - 40 - side) / len(things))
    left = (WIDTH - side - w * len(things)) / 2 + side
    for i, thing in enumerate(things):
        b.icon(f"i{i}", left + (i + 0.5) * w, 34, thing["picture"], 46)
        b.text(f"n{i}", left + (i + 0.5) * w, 78, thing["name"], size=15, bold=True)
    said = " and ".join(t["name"] for t in things) if len(things) == 2 else ", ".join(t["name"] for t in things)
    b.step("Side by side", f"We compare {said}, one point after the other.")
    y = 92.0
    for r, point in enumerate(points):
        cells = [wrap(c, w - 14, 13, 3) for c in point["cells"]]
        name = wrap(point["title"], side - 10, 13, 2)
        h = max(c.count("\n") + 1 for c in (*cells, name)) * 17 + 14
        b.box(f"s{r}", left - side, y, side, h, name, "head", size=13)
        for c, cell in enumerate(cells):
            b.box(f"c{r},{c}", left + c * w, y, w, h, cell, size=13)
            b.look(f"c{r},{c}", tone="soft")
        y += h
        b.step(point["title"], point["say"])
    if data["result"]:
        b.look(*(f"i{i}" for i in range(len(things))))
        b.step("When to take which", data["result"])


# ---- A calculation


_SIGNS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.Pow: operator.pow}


def _calculated(text: str) -> float | None:
    """Return the value of a piece that has only numbers and signs."""
    text = text.replace("×", "*").replace("·", "*").replace("÷", "/").replace("−", "-").replace("^", "**").replace(",", "").strip()
    text = re.sub(r"(\d+(?:\.\d+)?) ?%$", r"(\1/100)", text)
    if len(text) > 60 or not re.fullmatch(r"[\d\s.+*/()-]+", text):
        return None

    def work(node: ast.AST) -> float:
        match node:
            case ast.Constant(value=int() | float() as value):
                return value
            case ast.UnaryOp(op=ast.USub(), operand=inner):
                return -work(inner)
            case ast.BinOp(left=left, op=op, right=right) if type(op) in _SIGNS:
                a, c = work(left), work(right)
                if isinstance(op, ast.Pow) and (abs(c) > 12 or abs(a) > 10**4):
                    raise ValueError("too big")
                return _SIGNS[type(op)](a, c)
        raise ValueError("no number")

    try:
        return float(work(ast.parse(text, mode="eval").body))
    except (ValueError, SyntaxError, ArithmeticError, TypeError):
        return None


def wrong_sums(line: str) -> list[tuple[str, str]]:
    """Return every wrong result in a line, with the right one. What is not a plain calculation is left alone."""
    parts = re.split(r"(?<![<>≈=])=(?!=)", line)
    found = []
    for left, right in zip(parts, parts[1:], strict=False):
        # Behind the last sign only the number counts, and its unit does not
        amount = re.match(r"\s*(-?[\d,]+(?:\.\d+)?)(?!\s*[*/+^×·÷−(-]|\d)", right.replace("−", "-"))
        value = _calculated(re.sub(r"^.*[:=]", "", left))
        if amount is None or value is None or not re.search(r"\d\s*[-+*/^×·÷−(]", left):
            continue
        said = float(amount[1].replace(",", ""))
        digits = len(amount[1].partition(".")[2])
        if abs(said - value) > max(0.51 * 10**-digits, abs(value) * 0.006 if digits else 0.0051):
            found.append((f"{left.strip()} = {amount[1]}", number(round(value, 4))))
    return found


def _read_calculation(found: Found) -> Found | None:
    steps = [{"title": headline(s["title"], s["say"], 44), "line": " ".join(str(s["line"]).split())[:72], "say": clip(s["say"], _SAY)} for s in _items(found, "steps", 8, "title", "line", "say")]
    return {"title": _title(found), "steps": steps, "wrong": [f"{said} is wrong, the result is {right}" for s in steps for said, right in wrong_sums(s["line"])]} if len(steps) > 1 else None


def _draw_calculation(b: Board, data: Found) -> None:
    paper = Paper(b, w=660, down=min(46, 330 / len(data["steps"])))
    for k, step in enumerate(data["steps"]):
        paper.write(step["line"], step["title"], step["say"], "done" if k == len(data["steps"]) - 1 else "soft")


# ---- Numbers as bars


def _read_bars(found: Found) -> Found | None:
    bars = []
    for item in _items(found, "bars", 8, "name", "say"):
        try:
            value = float(str(item.get("value")).replace(",", "").rstrip("% "))
        except ValueError:
            continue
        if math.isfinite(value):
            bars.append({"title": clip(item["name"], 30), "value": value, "say": clip(item["say"], _SAY)})
    return {"title": _title(found), "unit": clip(found.get("unit"), 14), "steps": bars} if len(bars) > 2 and any(b["value"] for b in bars) else None


def _draw_bars(b: Board, data: Found) -> None:
    bars, unit = data["steps"], data["unit"]
    n = len(bars)
    w = min(84.0, (WIDTH - 60) / n - 16)
    apart = w + 16
    left = (WIDTH - n * apart + 16) / 2
    most, least = max(0.0, *(x["value"] for x in bars)), min(0.0, *(x["value"] for x in bars))
    scale = 190 / (most - least)
    top = 58
    floor = top + most * scale
    b.line("floor", left - 14, floor, left + n * apart, floor, tone="axis")
    tight = unit if unit in ("%", "°C", "°F") or len(unit) < 3 else ""
    if unit and not tight:
        b.text("unit", left - 14, 18, f"in {unit}", "soft", 13, "left")
    for i, bar in enumerate(bars):
        x, high = left + i * apart, bar["value"] * scale
        name = wrap(bar["title"], apart - 4, 12, 3)
        b.box(f"n{i}", x - 7, top + 190 + 8, apart - 2, 17 * 3 - 3, name, "flat", size=12)
        b.box(f"b{i}", x, floor - max(high, 0), w, max(2.0, abs(high)), "", "soft", deep=high > 9)
        said = f"{number(bar['value'])} {tight}".strip()
        b.text(f"v{i}", x + w / 2, floor - max(high, 0) - 13 if high >= 0 else floor - high + 16, said, size=14, bold=True)
        b.look(f"b{i}")
        b.step(f"{bar['title']}: {number(bar['value'])} {unit}".strip(), bar["say"])


# ---- Who does what to whom


def _read_flow(found: Found) -> Found | None:
    parts = [{"name": clip(p["name"], 18), "picture": picture_for(p.get("picture"), p["name"])} for p in _items(found, "parts", 7, "name")]
    names = list(dict.fromkeys(p["name"] for p in parts))
    parts = [next(p for p in parts if p["name"] == name) for name in names]
    steps = []
    for item in _items(found, "steps", 9, "title", "say", "from"):
        ends = []
        for key in ("from", "to"):
            said = clip(item.get(key), 18)
            name = known_name(said, names) if said else ""
            if said and not name and len(names) < 7 and said.lower() not in ("none", "nobody", "-"):
                names.append(said)
                parts.append({"name": said, "picture": picture_for("", said)})
                name = said
            ends.append(name)
        if ends[0]:
            start, end = ends
            steps.append((start, end if end != start else "", clip(item.get("words") or item["title"], 34), headline(item["title"], item["say"], 44), clip(item["say"], _SAY), False))
    used = {n for s in steps for n in s[:2]}
    parts = [p for p in parts if p["name"] in used]
    return {"title": _title(found), "parts": parts, "steps": steps} if len(parts) > 1 and len(steps) > 2 else None


def _draw_flow(b: Board, data: Found) -> None:
    who, steps = [(p["name"], p["picture"]) for p in data["parts"]], data["steps"]
    pairs = [s[:2] for s in steps]
    goes_on = all(end for _, end in pairs) and len({frozenset(p) for p in pairs}) == len(pairs)
    # What goes around, or from one place on to the next, is a way. Everything else is a talk
    if len(who) > 5 or goes_on and (pairs[-1][1] == pairs[0][0] or all(a[1] == c[0] for a, c in zip(pairs, pairs[1:], strict=False))):
        way(b, who, [(a, c or next(n for n, _ in who if n != a), *rest) for a, c, *rest in steps])
    else:
        talk(b, who, steps)


# ---- The parts of something


def _read_parts(found: Found) -> Found | None:
    middle = found.get("middle") if isinstance(found.get("middle"), dict) else {}
    name = clip(middle.get("name") or found.get("title"), 22)
    parts = [{"title": clip(p["name"], 26), "say": clip(p["say"], _SAY), "picture": picture_for(p.get("picture"), p["name"])} for p in _items(found, "parts", 8, "name", "say")]
    parts = _unique(parts)
    return {"title": _title(found) or name, "middle": {"name": name, "picture": picture_for(middle.get("picture"), name)}, "steps": parts, "result": clip(found.get("intro"), _SAY)} if len(parts) > 2 else None


def _draw_parts(b: Board, data: Found) -> None:
    parts, n = data["steps"], len(data["steps"])
    cx, cy = WIDTH / 2, 172
    b.icon("middle", cx, cy - 6, data["middle"]["picture"], 74)
    b.text("name", cx, cy + 50, data["middle"]["name"], size=15, bold=True)
    spots = []
    for i, part in enumerate(parts):
        angle = 2 * math.pi * (i + (0.5 if n in (4, 6, 8) else 0)) / n - math.pi / 2
        x, y = cx + 286 * math.cos(angle), cy + 128 * math.sin(angle)
        x = min(max(x, 78), WIDTH - 78)
        spots.append((x, y))
        b.box(f"b{i}", x - 74, y - 34, 148, 70, "", round=12)
        b.icon(f"i{i}", x, y - 13, part["picture"], 30)
        b.box(f"t{i}", x - 72, y + 4, 144, 30, wrap(part["title"], 138, 12, 2), "flat", size=12)
    b.step(data["middle"]["name"], data["result"] or f"These {n} parts belong to it. We look at one after the other.")
    for i, part in enumerate(parts):
        (x, y) = spots[i]
        long = math.hypot(x - cx, y - cy) or 1
        ux, uy = (x - cx) / long, (y - cy) / long
        near = min(80 / abs(ux) if ux else 9e9, 38 / abs(uy) if uy else 9e9)
        if long - near > 66:
            b.line(f"l{i}", cx + ux * 62, cy + uy * 58, x - ux * near, y - uy * near, tone="accent")
        b.look(f"b{i}")
        b.look(f"i{i}", tone="onactive")
        b.look(f"t{i}", tone="flat onactive")
        b.step(part["title"], part["say"])
        b.tone("soft", f"b{i}")


# ---- One above the other


def _read_layers(found: Found) -> Found | None:
    layers = [{"title": clip(p["name"], 30), "say": clip(p["say"], _SAY), "note": clip(p.get("note"), 26), "picture": picture_for(p.get("picture"), p["name"])} for p in _items(found, "layers", 9, "name", "say")]
    layers = _unique(layers)
    return {"title": _title(found), "steps": layers, "up": found.get("begin") == "bottom"} if len(layers) > 2 else None


# ---- Kinds of something, or who stands above whom


def _read_tree(found: Found) -> Found | None:
    nodes = [{"title": clip(n["name"], 26), "under": clip(n.get("under"), 26), "say": clip(n["say"], _SAY)} for n in _items(found, "nodes", 12, "name", "say")]
    if len(nodes) < 4:
        return None
    kept: list[Found] = [{**nodes[0], "under": ""}]
    for node in nodes[1:]:
        names = [k["title"] for k in kept]
        if node["title"] not in names:
            kept.append({**node, "under": known_name(node["under"], names) or names[0]})
    return {"title": _title(found), "steps": kept} if len(kept) > 3 else None


def _draw_tree(b: Board, data: Found) -> None:
    nodes = data["steps"]
    children = {n["title"]: [c["title"] for c in nodes if c["under"] == n["title"]] for n in nodes}
    places = tree_places(children, nodes[0]["title"])
    leaves = max(x for x, _ in places.values()) + 1
    w = min(148.0, (WIDTH - 20) / leaves - 8)
    deep = max(d for _, d in places.values())
    at = {name: (WIDTH / 2 + (x - (leaves - 1) / 2) * (w + 8), 24 + d * min(92, 280 / max(1, deep))) for name, (x, d) in places.items()}
    for node in nodes:
        name = node["title"]
        x, y = at[name]
        said = wrap(name, w - 8, 13, 3)
        b.box(f"b:{name}", x - w / 2, y, w, 52, said, size=13, round=9)
        if node["under"]:
            px, py = at[node["under"]]
            b.line(f"l:{name}", px, py + 53, x, y - 1)
            b.look(f"b:{node['under']}", tone="soft")
        b.look(f"b:{name}")
        b.step(name, node["say"])


# ---- Something that rises and falls


def _read_curve(found: Found) -> Found | None:
    points = []
    for item in _items(found, "points", 9, "at", "say"):
        try:
            points.append({"title": headline(item.get("title") or item["at"], item["say"], 40), "at": clip(item["at"], 14), "value": min(100.0, max(0.0, float(item.get("value")))), "say": clip(item["say"], _SAY)})
        except (TypeError, ValueError):
            continue
    good = len(points) > 3 and max(p["value"] for p in points) - min(p["value"] for p in points) > 5
    return {"title": _title(found), "x": clip(found.get("x"), 26), "y": clip(found.get("y"), 26), "steps": points} if good else None


def _smooth(values: list[float]) -> Callable[[float], float]:
    """Return a curve through points at 0, 1, 2 and so on that never swings beyond them."""
    n = len(values)
    rise = [values[i + 1] - values[i] for i in range(n - 1)]
    lean = [rise[0], *((0.0 if a * c <= 0 else 2 * a * c / (a + c)) for a, c in zip(rise, rise[1:], strict=False)), rise[-1]]

    def run(x: float) -> float:
        i = min(max(int(x), 0), n - 2)
        t = x - i
        return (2 * t**3 - 3 * t**2 + 1) * values[i] + (t**3 - 2 * t**2 + t) * lean[i] + (3 * t**2 - 2 * t**3) * values[i + 1] + (t**3 - t**2) * lean[i + 1]

    return run


def _draw_curve(b: Board, data: Found) -> None:
    points, n = data["steps"], len(data["steps"])
    plot = Plot(b, (0, n - 1), (0, 112), ticks=(False, False), names=("", data["y"]), h=230)
    if data["x"]:
        b.text("nx", WIDTH - 30, 298, data["x"], "soft", 13, "right")
    f = _smooth([p["value"] for p in points])
    for i, point in enumerate(points):
        px, py = plot.at(i, 0)
        b.text(f"x{i}", _inside(px, point["at"], 12), py + 18, point["at"], "faint", 12)
    for i, point in enumerate(points):
        if i:
            plot.curve("c", f, "active", 0, i)
        plot.dot("p", i, point["value"], "")
        b.look(f"x{i}", tone="accent")
        b.step(point["title"], point["say"])


# ---- A program


def _read_code(found: Found) -> Found | None:
    lines = [str(line).rstrip().replace("\t", "    ")[:74] for line in found.get("lines") or [] if isinstance(line, str)][:16]
    steps = []
    for item in _items(found, "steps", 14, "line", "say"):
        try:
            at = int(item["line"])
        except (TypeError, ValueError):
            continue
        if 1 <= at <= len(lines):
            steps.append({"line": at, "say": clip(item["say"], _SAY), "values": clip(item.get("values"), 90)})
    return {"title": _title(found), "lines": lines, "steps": steps} if len(lines) > 1 and len(steps) > 1 else None


def _page(b: Board, lines: list[str]) -> float:
    """Write the lines of a program on the left side, and return how high one is."""
    h = min(28.0, 330 / len(lines))
    w = 440
    size = min(14.0, h * 0.56, w / max(1, max(len(x) for x in lines)) / 0.62)
    for i, line in enumerate(lines):
        b.text(f"n{i}", 34, 22 + i * h + h * 0.66, i + 1, "faint", 11, "right")
        b.put(f"l{i}", "box", x=42, y=22 + i * h, w=w, h=h, text=line, tone="flat", size=round(size, 1), align="left")
    return h


def _draw_code(b: Board, data: Found) -> None:
    _page(b, data["lines"])
    b.text("vt", 510, 34, "values", "soft", 13, "left")
    for step in data["steps"]:
        for i, part in enumerate(re.split(r"[;,](?![^\[({]*[\])}])\s*", step["values"])[:7] if step["values"] else []):
            b.box(f"v{i}", 510, 46 + i * 36, 226, 30, part, "soft", once=True)
        b.look(f"l{step['line'] - 1}")
        b.step(f"Line {step['line']}", step["say"])


def code_in(text: str) -> str:
    """Return the program that a message contains, or an empty string."""
    fenced = re.search(r"```\w*\n(.*?)```", text, re.DOTALL)
    if fenced:
        return fenced[1].strip("\n")
    lines = text.split("\n")
    begin = next((i for i, line in enumerate(lines) if re.match(r"\s*(?:def \w+\(|for \w+.* in |while .+:|if .+:|print\(|\w+(?:, ?\w+)* ?[-+*]?= ?[^=]|int main|#include|public )", line)), None)
    return "\n".join(lines[begin:]).strip("\n") if begin is not None and len(lines) - begin > 1 else ""


def walked(source: str, title: str = "Line by line") -> Animation | None:
    """Animate a small Python program by really going through it, or nothing if that is not possible."""
    lines = source.replace("\t", "    ").split("\n")
    if not 2 <= len(lines) <= 20 or max(map(len, lines)) > 90:
        return None
    try:
        moments = code_walk.walk(source.replace("\t", "    "))
    except code_walk.CannotRun:
        return None
    b = Board(title)
    _page(b, lines)
    b.text("vt", 510, 34, "values", "soft", 13, "left")
    before: dict[str, str] = {}
    for k, moment in enumerate(moments):
        now = {name: code_walk.shown(value) for name, value in moment.values.items()}
        b.remove("v:*", "in")
        if moment.inside:
            b.text("in", 736, 34, f"in {moment.inside}", "accent", 13, "right")
        for i, (name, value) in enumerate(list(now.items())[-6:]):
            b.box(f"v:{name}", 510, 46 + i * 34, 226, 29, f"{name} = {value}", "" if before.get(name) == value else "active")
        if moment.output:
            top = max(46 + min(6, len(now)) * 34, 46) + 26
            b.text("ot", 510, top, "printed", "soft", 13, "left")
            for i, line in enumerate(moment.output[-4:]):
                b.box(f"v:out{i}", 510, top + 8 + i * 28, 226, 26, line, "done")
        b.look(f"l{moment.line - 1}")
        b.step(f"Line {moment.line}", moment.say, minor=0 < k < len(moments) - 1 and k > 8)
        before = now
    return b.finish()


# ---- Whatever fits nowhere else


def _read_cards(found: Found) -> Found | None:
    steps = [{"title": clip(s.get("title"), 48) or f"Step {i}", "say": clip(s["say"], 220), "picture": picture_for(s.get("picture"), f"{s.get('title', '')} {s['say']}")} for i, s in enumerate(_items(found, "steps", 8, "say"), 1)]
    return {"title": _title(found) or "Step by step", "steps": steps} if len(steps) > 1 else None


def _draw_cards(b: Board, data: Found) -> None:
    steps, n = data["steps"], len(data["steps"])
    w = min(150.0, (WIDTH - 40) / n - 14)
    left = (WIDTH - n * (w + 14) + 14) / 2
    for i, step in enumerate(steps):
        x = left + i * (w + 14)
        if i:
            b.line(f"a{i}", x - 13, 120, x - 1, 120, tone="accent", arrow=True)
        b.box(f"b{i}", x, 50, w, 140, "", round=12)
        b.icon(f"i{i}", x + w / 2, 94, step["picture"], min(52, w - 24))
        b.box(f"t{i}", x + 3, 128, w - 6, 56, wrap(step["title"], w - 12, 12, 3), "flat", size=12)
        b.look(f"b{i}")
        b.look(f"i{i}", tone="onactive")
        b.look(f"t{i}", tone="flat onactive")
        b.step(step["title"], step["say"])
        b.tone("soft", f"b{i}")


_BEGIN = "Somebody wants to understand this: {question}\n{facts}\n"
_RULES = "say: what happens here and why, for a beginner, in one or two short sentences with at most 28 simple words. Say only what is true.\n"

KINDS: dict[str, Kind] = {
    kind.name: kind
    for kind in (
        Kind(
            PLACES, "things that are in a place, move, or turn into something else: memory, body, nature, chemistry, machines",
            _BEGIN + "Show it with places, and with things that move between them.\nplaces: the 3 to 5 places that belong to this topic and stay where they are. Then 5 to 7 steps, in the order in which they happen.\n"
            "In every step, one thing goes from one place to another, or turns into something else.\nwhat: the thing that moves, at most 2 words, never the name of a place. from: the place it comes from, or \"\" if it comes from outside. to: the place it goes to. becomes: what it turns into there, or \"\". "
            "note: at most 3 words next to it, or \"\". level: how full or how warm the place is after it, such as \"90 %\", or \"\". title: at most 5 words.\n" + _RULES
            + "shape: \"row\", or \"circle\" if it goes around, or \"tower\" if one place lies above the other.\n"
            'Answer as JSON: {{"title": "...", "shape": "row", "places": [{{"name": "...", "picture": "..."}}], "steps": [{{"title": "...", "what": "...", "from": "...", "to": "...", "becomes": "", "note": "", "level": "", "say": "..."}}]}}',
            shape("places", {"title": _TEXT, "shape": {"type": "string", "enum": ["row", "circle", "tower"]}, "places": _many(3, 5, name=_TEXT, picture=_PICTURE), "steps": _many(5, 7, **{k: _TEXT for k in ("title", "what", "from", "to", "becomes", "note", "level", "say")})}),
            _read_places, None, 1100,
        ),
        Kind(
            "timeline", "what happened when: history, lives of people, wars, inventions",
            _BEGIN + "Show it as a timeline with 6 to 8 events, the earliest one first.\nwhen: the year or the date, at most 12 letters. title: at most 5 words. picture: the word that fits best.\n" + _RULES
            + 'Answer as JSON: {{"title": "...", "events": [{{"when": "...", "title": "...", "say": "...", "picture": "..."}}]}}',
            shape("timeline", {"title": _TEXT, "events": _many(5, 8, when=_TEXT, title=_TEXT, say=_TEXT, picture=_PICTURE)}), _read_timeline, _draw_timeline, 900,
        ),
        Kind(
            "comparison", "two or more things side by side: differences, advantages, which one is better",
            _BEGIN + "Compare the things side by side.\nthings: the 2 to 4 things. points: the 5 or 6 points in which they differ most. cells: at most 5 words for each thing, in the same order.\n" + _RULES
            + 'result: one sentence that says when to take which.\nAnswer as JSON: {{"title": "...", "things": [{{"name": "...", "picture": "..."}}], "points": [{{"title": "...", "cells": ["...", "..."], "say": "..."}}], "result": "..."}}',
            shape("comparison", {"title": _TEXT, "things": _many(2, 4, name=_TEXT, picture=_PICTURE), "points": _many(4, 6, title=_TEXT, cells={"type": "array", "items": _TEXT, "minItems": 2, "maxItems": 4}, say=_TEXT), "result": _TEXT}), _read_comparison, _draw_comparison, 900,
        ),
        Kind(
            "calculation", "formulas, equations, proofs and everything that is calculated",
            _BEGIN + "Show the calculation line by line, in 3 to 8 steps. Calculate with real numbers. If none are given, take easy ones.\nline: the formula or the calculation of this step, with its numbers and its result, at most 50 letters. title: at most 5 words that name what is calculated.\n" + _RULES
            + 'Answer as JSON: {{"title": "...", "steps": [{{"title": "...", "line": "...", "say": "..."}}]}}',
            shape("calculation", {"title": _TEXT, "steps": _many(3, 8, title=_TEXT, line=_TEXT, say=_TEXT)}), _read_calculation, _draw_calculation, 800,
        ),
        Kind(
            "bars", "amounts that are compared: sizes, shares, prices, populations",
            _BEGIN + "Show it with 3 to 8 numbers as bars.\nname: at most 3 words. value: only the number, all in the same unit. unit: such as \"%\" or \"km\". Take only numbers that you are sure of.\n" + _RULES
            + 'Answer as JSON: {{"title": "...", "unit": "...", "bars": [{{"name": "...", "value": 0, "say": "..."}}]}}',
            shape("bars", {"title": _TEXT, "unit": _TEXT, "bars": _many(3, 8, name=_TEXT, value=_NUMBER, say=_TEXT)}), _read_bars, _draw_bars, 700,
        ),
        Kind(
            "flow", "steps in which one part gives something to another: processes, machines, orders, laws, supply chains",
            _BEGIN + "Show it in 6 to 8 steps, from the beginning to the end. In every step, one part gives or tells something to another part.\nparts: the 2 to 6 people, places or machines that take part. from, to: names of the parts. words: what goes over, at most 3 words. title: at most 5 words.\n" + _RULES
            + 'Answer as JSON: {{"title": "...", "parts": [{{"name": "...", "picture": "..."}}], "steps": [{{"from": "...", "to": "...", "words": "...", "title": "...", "say": "..."}}]}}',
            shape("flow", {"title": _TEXT, "parts": _many(2, 6, name=_TEXT, picture=_PICTURE), "steps": _many(5, 8, **{"from": _TEXT, "to": _TEXT, "words": _TEXT, "title": _TEXT, "say": _TEXT})}), _read_flow, _draw_flow, 1000,
        ),
        Kind(
            "parts", "the parts of one thing, or the reasons, rules and ideas that belong to it",
            _BEGIN + "Show its 5 to 8 most important parts or points around it.\nmiddle: the thing itself. intro: one sentence about the whole. name: at most 3 words. say: what this part does or means.\n" + _RULES
            + 'Answer as JSON: {{"title": "...", "middle": {{"name": "...", "picture": "..."}}, "intro": "...", "parts": [{{"name": "...", "picture": "...", "say": "..."}}]}}',
            shape("parts", {"title": _TEXT, "middle": _one(name=_TEXT, picture=_PICTURE), "intro": _TEXT, "parts": _many(5, 8, name=_TEXT, picture=_PICTURE, say=_TEXT)}), _read_parts, _draw_parts, 800,
        ),
        Kind(
            "layers", "things that lie one above the other: layers, levels, pyramids",
            _BEGIN + "Show the 3 to 8 layers, from the top one to the bottom one.\nname: at most 3 words. note: a number or a few words, such as \"12 to 50 km\". begin: \"top\" or \"bottom\", where the explanation begins.\n" + _RULES
            + 'Answer as JSON: {{"title": "...", "begin": "top", "layers": [{{"name": "...", "picture": "...", "note": "...", "say": "..."}}]}}',
            shape("layers", {"title": _TEXT, "begin": {"type": "string", "enum": ["top", "bottom"]}, "layers": _many(3, 8, name=_TEXT, picture=_PICTURE, note=_TEXT, say=_TEXT)}), _read_layers, draw_layers, 800,
        ),
        Kind(
            "tree", "kinds and groups of something, a family, or who stands above whom",
            _BEGIN + "Show it as a tree of 5 to 11 boxes. The first box is the whole. Every other one says under which box it stands.\nname: at most 3 words. under: the name of the box above it.\n" + _RULES
            + 'Answer as JSON: {{"title": "...", "nodes": [{{"name": "...", "under": "", "say": "..."}}, {{"name": "...", "under": "...", "say": "..."}}]}}',
            shape("tree", {"title": _TEXT, "nodes": _many(5, 11, name=_TEXT, under=_TEXT, say=_TEXT)}), _read_tree, _draw_tree, 900,
        ),
        Kind(
            "curve", "something that rises and falls over time or with an amount",
            _BEGIN + "Show it as a curve with 6 to 8 points, from left to right.\nx: what goes to the right, y: what goes up. at: the time or the amount at this point, such as \"10 pm\" or \"5 kg\", at most 10 letters. value: how high the curve is there, from 0 to 100. title: at most 5 words.\n" + _RULES
            + 'Answer as JSON: {{"title": "...", "x": "...", "y": "...", "points": [{{"at": "...", "value": 0, "title": "...", "say": "..."}}]}}',
            shape("curve", {"title": _TEXT, "x": _TEXT, "y": _TEXT, "points": _many(6, 8, at=_TEXT, value=_NUMBER, title=_TEXT, say=_TEXT)}), _read_curve, _draw_curve, 800,
        ),
        Kind(
            "code", "how a program runs, line by line",
            _BEGIN + "Go through a short program of at most 12 lines. If one is given, copy it exactly. Then show 5 to 12 steps in the order in which the lines are carried out.\nline: the number of the line, the first one is 1. values: what the variables hold after it, each as name = value.\n" + _RULES
            + 'Answer as JSON: {{"title": "...", "lines": ["...", "..."], "steps": [{{"line": 1, "say": "...", "values": "..."}}]}}',
            shape("code", {"title": _TEXT, "lines": {"type": "array", "items": _TEXT, "minItems": 2, "maxItems": 14}, "steps": _many(4, 12, line={"type": "integer"}, say=_TEXT, values=_TEXT)}), _read_code, _draw_code, 1100,
        ),
    )
}  # fmt: skip
CHOICE = "Somebody wants to understand this: {question}\n\nWhich picture shows it best?\n" + "\n".join(
    f"{k.name}: {k.good_for}" for k in KINDS.values()
) + '\nAnswer as JSON: {{"kind": "..."}}'
CHOICE_FORM = shape("choice", {"kind": {"type": "string", "enum": list(KINDS)}})


def read_choice(answer: str) -> str:
    """Return the kind that a model has chosen, or an empty string."""
    said = str(read_object(answer).get("kind") or answer).lower()
    return next((name for name in KINDS if re.search(rf"\b{name}\b", said)), "")


_KIND_SIGNS: tuple[tuple[str, str], ...] = (
    ("code", r"\b(?:this|my|following) (?:code|program|function|script|loop)\b|\b(?:code|program) (?:line by line|works?|runs?|flow)\b|\bdry run\b|\btrace (?:this|the) (?:code|program|loop)\b|\bfor loops?\b|\bwhile loops?\b|\bnested loops?\b|\bpointers? in c\b"),
    ("comparison", r"\b(?:vs\.?|versus|differences?|compare|comparison|compared (?:to|with)|better than|pros and cons|advantages and disadvantages|which is better)\b|\bor\b.{2,30}\bwhich\b"),
    ("timeline", r"\b(?:history of|timeline|time line|evolution of (?!species|traits)|story of|life of|biography|world war|(?:french|russian|american|industrial|green|indian) revolution|independence (?:movement|struggle)|freedom (?:struggle|movement)|empire|dynasty|civili[sz]ation|cold war|moon landing|major events|chronolog\w+|generations of)\b|\bhow .{2,40} (?:was|were) (?:invented|discovered|founded|born)\b"),
    ("layers", r"\b(?:layers?|levels?|pyramid|hierarchy of needs|osi|tcp[/ ]ip model|strata|floors)\b"),
    ("tree", r"\b(?:types|kinds|classification|categories|family tree|hierarchy|taxonomy|branches|organi[sz]ation chart|org chart) (?:of|in|and)?|\bclassif(?:y|ied)\b"),
    ("calculation", r"\bhow (?:to|do (?:you|i|we)) (?:find|calculate|compute|convert)\b|\bhow (?:much|many) .{3,60}\b(?:need|cost|pay|take|save|get)\b|\b(?:solve|derive|derivation|proof|prove|proven|calculate|calculation|how much is|formula|theorem|equations?|convert \d+|factori[sz]e|simplify|find the (?:value|roots?|area|volume)|area of|volume of|numerical)\b|\d\s*[-+*/^=]\s*\d"),
    ("curve", r"\b(?:curve|graph of|rate over|over time|throughout the (?:day|year)|rises? and falls?|heart ?beat|ecg|ekg|business cycle|product life cycle|stress[- ]strain|(?:during|over|through|in) (?:a|the) (?:day|night|year|week)|growth chart|circadian|sleep cycle|demand curve|learning curve|trend)\b"),
    ("bars", r"\b(?:largest|biggest|highest|tallest|longest|fastest|most populated|richest|top \d+|percent(?:age)? of|share of|composition of|made of|distribution of|statistics|budget|calories|speeds? of|population of|size of planets|how many .* (?:in|per) each)\b"),
    ("parts", r"\b(?:parts? of|components? of|anatomy|structure of|features of|elements of|principles of|pillars of|causes? of|reasons? (?:for|of)|effects? of|benefits of|rights|rules of|characteristics|importance of|symptoms|organs?|overview|swot|what is inside|4 ?ps|key (?:points|ideas))\b"),
    ("flow", r"^\W*(?:\w+ ){0,3}how to\b|\bhow .{2,40} (?:is|are|gets?) \w+(?:ed|en|ten)\b|\bvoting\b|\b(?:process of|procedure|steps? (?:to|of|in)|supply chain|how (?:a|an|the) (?:law|bill|order|parcel|packet|letter|loan|vaccine|election)s?|works? together|workflow|flow ?chart|flow of|election|court|parliament|manufactur\w+|production of|how (?:is|are) .{2,40} (?:made|produced|built)|how .{2,40} (?:is|are) (?:made|produced|built)|recipe|cook\w*|bak(?:e|ing)|order (?:to|from)|payment|ci/cd|deployment|onboarding|hiring|journey of|life ?cycle|online orders?|food delivery)\b"),
)  # fmt: skip


_WORKS_RE = re.compile(r"^\W*(?:(?:please|pls|can you|animate|explain|show|me|tell|us|to|/animate) )*(?:how\b(?! (?:much|many|often|long|old|tall|high|far|fast|big|heavy|awake))|why\b|what (?:happens|causes)\b)|\bworks?\b|\b(?:virtual|swap) memory\b|\bmemory and swap\b")


def kind_for(text: str) -> str:
    """Return the kind of picture that the words of a message name, or an empty string if they do not say."""
    if code_in(text):
        return "code"
    said = " ".join(text.lower().split())
    for name, signs in _KIND_SIGNS:
        if re.search(signs, said):
            return name
    # "How does it work" is shown best with places, and things that move between them
    return PLACES if _WORKS_RE.search(said) and not re.search(r"\baffects?\b", said) else ""


def cards_from(text: str) -> Animation | None:
    """Make simple cards out of any text, so that there is always something to watch."""
    lines = [re.sub(r"^[\s>*#\-\d.)]+", "", line).replace("**", "").strip() for line in text.splitlines()]
    lines = [line for line in lines if len(line) > 12 and not line.startswith(("{", "}", "[", "]", '"', "```"))]
    if len(lines) < 3:
        lines = [s.strip() for s in re.split(r"(?<=[.!?])\s+", " ".join(lines)) if len(s) > 12]
    steps = []
    for line in lines[:8]:
        head, _, rest = line.partition(": ")
        titled = bool(rest) and len(head) < 44
        steps.append({"title": head if titled else " ".join(line.split()[:4]).rstrip(",.;:"), "say": rest if titled else line})
    data = _read_cards({"title": "", "steps": steps})
    return drawn(data, _draw_cards) if data else None


def drawn(data: Found, draw: Callable[[Board, Found], None]) -> Animation:
    """Draw what was read."""
    board = Board(data["title"] or "Step by step")
    draw(board, data)
    return board.finish()


def read(kind: str, answer: str) -> Found | None:
    """Read the answer of a model for this kind of picture."""
    return KINDS[kind].read(read_object(answer))


def picture(kind: str, data: Found) -> Animation:
    """Draw what was read for this kind of picture."""
    draw = KINDS[kind].draw
    return drawn(data, draw) if draw else data["animation"]
