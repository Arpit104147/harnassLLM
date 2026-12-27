"""Curves and motion: functions, physics, growth and money."""

from __future__ import annotations

import ast
import math
import operator
import random
import re
from collections.abc import Callable

from harnass.engine.animation_board import WIDTH, Board, Plot, listed, number, wide
from harnass.engine.animation_methods.base import Ask, method


Function = Callable[[float], float]
_CAN = {"sin": math.sin, "cos": math.cos, "tan": math.tan, "exp": math.exp, "ln": math.log, "log": math.log10, "sqrt": math.sqrt, "abs": abs}
_DOES = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.Pow: operator.pow}


def read_formula(text: str) -> Function | None:
    """Read a formula of x, such as `x^2 - 4` or `2sin(x)`, without running any code."""
    text = text.lower().replace(" ", "").replace("−", "-").replace("·", "*").replace("²", "^2").replace("³", "^3").replace("π", "pi")
    text = re.sub(r"(\d|x|\)|pi)(?=(?:x|\(|sin|cos|tan|exp|ln|log|sqrt|abs|pi))", r"\1*", text).replace("^", "**")
    if len(text) > 60 or not re.fullmatch(r"(?:sin|cos|tan|exp|ln|log|sqrt|abs|pi|x|e|\d+(?:\.\d+)?|[-+*/().])+", text) or "x" not in text.replace("exp", ""):
        return None
    try:
        tree = ast.parse(text, mode="eval").body
    except SyntaxError:
        return None

    def work(node: ast.AST, x: float) -> float:
        match node:
            case ast.Constant(value=int() | float() as value):
                return value
            case ast.Name(id="x"):
                return x
            case ast.Name(id="pi" | "e" as name):
                return getattr(math, name)
            case ast.UnaryOp(op=ast.USub(), operand=inner):
                return -work(inner, x)
            case ast.BinOp(left=left, op=op, right=right) if type(op) in _DOES:
                power = work(right, x)
                if isinstance(op, ast.Pow) and abs(power) > 20:
                    raise ValueError("too big")
                return _DOES[type(op)](work(left, x), power)
            case ast.Call(func=ast.Name(id=name), args=[inner]) if name in _CAN:
                return _CAN[name](work(inner, x))
        raise ValueError("unknown part")

    try:
        for x in (0.7, 1.3):
            work(tree, x)
    except (ValueError, ZeroDivisionError, OverflowError, TypeError):
        return None

    def run(x: float) -> float:
        value = work(tree, x)
        if isinstance(value, complex):
            raise ValueError("no real number")
        return float(value)

    return run


def formula_in(ask: Ask) -> tuple[str, Function] | None:
    """Return the formula that a message names, such as in `y = x^2 - 4`."""
    for pattern in (r"(?:y|f\(x\))\s*=\s*([^,;?]+)", r"(?:of|plot|graph|draw|function|curve)\s+(?:the\s+)?((?:-?\d*\.?\d*\s*)?(?:x|sin|cos|tan|exp|sqrt|ln|log|\().*)"):
        for found in re.findall(pattern, ask.text):
            words = found.strip().split(" ")
            for end in range(len(words), 0, -1):
                said = " ".join(words[:end]).rstrip(".")
                if run := read_formula(said):
                    return said.replace("^2", "²").replace("^3", "³").replace("*", "·"), run
    return None


def _tries(f: Function, x: float) -> float | None:
    try:
        return f(x)
    except (ValueError, ZeroDivisionError, OverflowError):
        return None


def _frame(f: Function, low: float = -5, high: float = 5) -> tuple[float, float]:
    """Return a height of the picture in which the curve can be seen well."""
    values = sorted(v for i in range(101) if (v := _tries(f, low + (high - low) * i / 100)) is not None and abs(v) < 1e6)
    if not values:
        return -5, 5
    # A few huge values at the edge must not flatten the rest
    top, floor = values[int(len(values) * 0.88)], values[int(len(values) * 0.06)]
    room = (top - floor) * 0.15 or 1
    return min(floor - room, 0), max(top + room, 0)


def _slope(f: Function, x: float) -> float:
    return (f(x + 1e-5) - f(x - 1e-5)) / 2e-5


def _round(value: float) -> str:
    return number(round(value, 2) + 0.0)


@method("Graph of a function", r"(?:plot|draw|graph|sketch)(?: (?:the|a|me))?(?: graph| curve| function)?(?: of)?(?: the function)? (?:y ?=|f\(x\) ?=|(?=-?\d*\.?\d* ?(?:x|sin|cos|tan|exp|sqrt|ln|log)\b))[^,;?]*|(?:y|f\(x\)) ?= ?[^,;?]*x[^,;?]*|graph of (?:a |the )?(?:function|parabola|line)|parabolas?")
def function(b: Board, ask: Ask) -> None:
    said, f = formula_in(ask) or ("x² − 2x − 3", lambda x: x * x - 2 * x - 3)
    low, high = _frame(f)
    plot = Plot(b, (-5, 5), (low, high), y=48, h=232)
    b.text("f", WIDTH - 20, 18, f"y = {said}", "accent", 17, "right")
    b.step("A rule", f"For every x, the rule y = {said} gives one y. We try some.")
    for x in (-4, -2, 0, 2, 4):
        y = _tries(f, x)
        if y is not None and low <= y <= high:
            plot.dot(f"p{x}", x, y, f"({x}, {_round(y)})", dx=-42 if x < 0 else 42, dy=-8)
            b.step(f"x = {x}", f"For x = {x}, the rule gives y = {_round(y)}. That is one point.")
            b.tone("soft", f"p{x}")
            b.remove(f"p{x}~")
    plot.curve("c", f)
    b.step("Join the points", "With all x in between, the points become a curve.")
    b.tone("accent", "c")
    grid = [-5 + i / 50 for i in range(501)]
    pairs = [(x, y) for x in grid if (y := _tries(f, x)) is not None]
    roots = [round(x2 - y2 * (x2 - x1) / (y2 - y1), 2) + 0.0 for (x1, y1), (x2, y2) in zip(pairs, pairs[1:], strict=False) if (y1 < 0 <= y2 or y1 > 0 >= y2) and abs(y2 - y1) < (high - low)]
    roots = sorted(dict.fromkeys(roots))[:4]
    if roots:
        for i, x in enumerate(roots):
            plot.dot(f"r{i}", x, 0, number(x), "done")
        b.step("Where it is zero", f"The curve crosses the x-axis at {listed(roots)}. There, y is 0.")
    turns = [(x, y) for (_, a), (x, y), (_, c) in zip(pairs, pairs[1:], pairs[2:], strict=False) if (y < a and y < c or y > a and y > c) and low <= y <= high][:3]
    for i, (x, y) in enumerate(turns):
        plot.dot(f"t{i}", x, y, f"({_round(x)}, {_round(y)})", "warn", dy=22 if y < 0 else -14)
    if turns:
        b.step("Where it turns", f"At {listed(f'({_round(x)}, {_round(y)})' for x, y in turns)} it changes its direction. There it is flat for a moment.")


@method("Derivative", r"derivatives?(?: of [^,;?]+)?|differentiation|slope of (?:a )?(?:curve|tangent)|tangent (?:line|to a curve)|rate of change")
def derivative(b: Board, ask: Ask) -> None:
    said, f = formula_in(ask) or ("x²", lambda x: x * x)
    low, high = _frame(f, -3, 3)
    plot = Plot(b, (-3, 3), (low, high), y=48, h=232)
    plot.curve("c", f, "accent")
    b.text("f", WIDTH - 20, 18, f"y = {said}", "accent", 17, "right")
    b.step("How steep is it?", "The derivative says how steep a curve is at every point. A straight line is easy, but this one bends.")
    x0 = 1.0
    for far in (1.5, 0.7, 0.2):
        y0, y1 = _tries(f, x0), _tries(f, x0 + far)
        if y0 is None or y1 is None:
            continue
        slope = (y1 - y0) / far
        plot.dot("a", x0, y0)
        plot.dot("z", x0 + far, y1, tone="warn")
        plot.curve("l", lambda x, s=slope, y=y0: y + s * (x - x0), "warn")
        b.step(f"{far} apart", f"A line through two points: it rises by {_round(y1 - y0)} on a way of {far}. So the slope is {_round(slope)}.")
    b.remove("z", "z~")
    for x in (1, 2, 0, -1, -2):
        y = _tries(f, x)
        if y is None or not low <= y <= high:
            continue
        slope = _slope(f, x)
        plot.curve("l", lambda v, s=slope, h=y, at=x: h + s * (v - at), "done")
        plot.dot("a", x, y, f"slope {_round(slope)}", dx=60 if slope > 0 else -60 if slope < 0 else 0, dy=16 if slope else -14)
        b.step(f"At x = {x}", "Both points melt into one. The line only touches the curve, and its slope is the derivative." if x == 1 else f"Here the slope is {_round(slope)}: " + ("it goes up." if slope > 0.005 else "it goes down." if slope < -0.005 else "it is flat, a lowest or highest point."))
    b.step("What it is good for", "Speed is the derivative of the way. And where the derivative is 0, we find the best or the worst value.")


@method("Integral", r"integra(?:ls?|tion)(?: of [^,;?]+)?|area under (?:a |the )?curve|riemann sums?")
def integral(b: Board, ask: Ask) -> None:
    said, f = formula_in(ask) or ("x²", lambda x: x * x)
    low, high = 0.0, 3.0
    if any(_tries(f, low + i * 0.1) is None for i in range(31)):
        said, f = "x²", lambda x: x * x
    values = [f(low + i * 0.05) for i in range(61)]
    plot = Plot(b, (0, 3.4), (min(0, min(values) * 1.1), max(0.5, max(values) * 1.12)), h=250)
    plot.curve("c", f, "accent", 0, 3.3)
    b.text("f", WIDTH / 2, 20, f"y = {said}, from 0 to 3", "accent", 16)
    b.step("How big is the area?", "The area under a curve has no straight edge. So we fill it with something that is easy: thin boxes.")
    sums = []
    for count in (3, 6, 12, 40):
        b.remove("r*")
        step = (high - low) / count
        total = 0.0
        for i in range(count):
            x = low + (i + 0.5) * step
            y = f(x)
            total += y * step
            (px, py), (px2, zero) = plot.at(x - step / 2, max(y, 0)), plot.at(x + step / 2, min(y, 0))
            b.box(f"r{i}", px, py, px2 - px - 0.6, max(zero - py, 0.5), "", "soft", round=0)
        sums.append(total)
        b.text("s", 200, 60, f"{count} boxes: {_round(total)}", "", 17)
        b.step(f"{count} boxes", f"Together they have the area {_round(total)}. " + ("There are big gaps and corners." if count == 3 else "More and thinner boxes fit better." if count < 40 else "Now one hardly sees a difference."))
    exact = sum(f(low + (i + 0.5) * 0.001) * 0.001 for i in range(3000))
    b.remove("r*")
    plot.area("a", f, 0, 3, "done")
    b.text("s", 200, 60, f"area = {_round(exact)}", "done", 18)
    b.step("Endlessly many", f"With endlessly thin boxes, the area is exactly {_round(exact)}. That is the integral.")


@method("Newton's method", r"newton(?:'s|s)?[- ](?:raphson )?method|newton[- ]raphson(?: method)?")
def newton(b: Board, ask: Ask) -> None:
    f = formula_in(ask)
    said, f = f or ("x² − 2", lambda x: x * x - 2)
    plot = Plot(b, (0, 3.2), (-3, 7), h=250)
    plot.curve("c", f, "accent")
    b.step("Where is it zero?", f"We look for the place where y = {said} crosses the axis. We start with a bad guess: 3.")
    x = 3.0
    tries = [x]
    for k in range(4):
        y = _tries(f, x)
        slope = _slope(f, x) if y is not None else 0
        if y is None or abs(slope) < 1e-6 or not 0 <= x - y / slope <= 3.2:
            break
        new = x - y / slope
        plot.dot("a", x, y)
        plot.line("t", x, y, new, 0, "warn")
        plot.dot("n", new, 0, number(round(new, 5)), "done")
        b.step(f"Try {k + 1}", f"At {number(round(x, 4))}, follow the straight line down to the axis. It hits at {round(new, 5)}. That is the next guess.")
        x = new
        tries.append(x)
    b.result({"Found": round(x, 6), "Tries": len(tries) - 1})
    b.step("Very fast", f"After {len(tries) - 1} tries we have {round(x, 6)}. The number of right digits about doubles every time.")


@method("Bisection method", r"bisection(?: method)?|root finding|interval halving")
def bisection(b: Board, ask: Ask) -> None:
    said, f = "x³ − x − 2", lambda x: x**3 - x - 2
    low, high = 1.0, 2.0
    plot = Plot(b, (0.8, 2.2), (-3, 6), h=250)
    plot.curve("c", f, "accent")
    b.step("Somewhere in between", f"y = {said} is below zero at 1, and above zero at 2. So it must cross the axis somewhere in between.")
    for k in range(6):
        middle = (low + high) / 2
        plot.dot("l", low, 0, "", "soft")
        plot.dot("h", high, 0, "", "soft")
        plot.dot("m", middle, 0, number(round(middle, 4)))
        plot.line("v", middle, 0, middle, f(middle), "accent", dash=True)
        left = f(middle) > 0
        b.step(f"Half {k + 1}", f"In the middle, at {round(middle, 4)}, it is {'above' if left else 'below'} zero. So we go on in the {'left' if left else 'right'} half.")
        low, high = (low, middle) if left else (middle, high)
    b.result({"Found": round((low + high) / 2, 3), "Error at most": round((high - low) / 2, 4)})
    b.step("Slow, but sure", "Every step halves the uncertainty. It always works if the signs on both sides are different.")


@method("Sine and the unit circle", r"sine? (?:waves?|curves?) (?:and|from) (?:the )?unit circle|unit circle|sin(?:e)?(?: and cos(?:ine)?)?(?: waves?| functions?| curve)?|trigonometr(?:y|ic functions?)|cosine")
def sine(b: Board, ask: Ask) -> None:
    cx, cy, r, x0, long = 150, 150, 100, 320, 400
    b.path("circle", [(cx + r * math.cos(math.radians(t)), cy + r * math.sin(math.radians(t))) for t in range(0, 361, 5)])
    b.line("ax", x0, cy, x0 + long, cy, tone="axis", arrow=True)
    b.line("ay", x0, cy + r + 14, x0, cy - r - 14, tone="axis", arrow=True)
    for angle in (90, 180, 270, 360):
        b.text(f"t{angle}", x0 + angle / 360 * (long - 20), cy + 20, f"{angle}°", "faint", 12)
    b.step("A point on a circle", "A point goes around a circle with the radius 1. How high is it?")
    for angle in (30, 90, 180, 270, 360):
        a = math.radians(angle)
        x, y = cx + r * math.cos(a), cy - r * math.sin(a)
        b.line("arm", cx, cy, x, y, tone="accent")
        b.dot("p", x, y, "", "active", 7)
        wx = x0 + angle / 360 * (long - 20)
        b.path("w", [(x0 + t / 360 * (long - 20), cy - r * math.sin(math.radians(t))) for t in range(0, angle + 1, 5)], "active")
        b.dot("q", wx, y, "", "active", 7)
        if abs(math.sin(a)) > 0.01:
            b.line("high", x, cy, x, y, tone="done")
        else:
            b.remove("high")
        b.line("same", x, y, wx, y, tone="soft", dash=True)
        say = {30: "At 30° it is 0.5 high. We write that height next to it.", 90: "At 90° it is at the top: 1.", 180: "At 180° it is back on the line: 0.", 270: "Now it goes below: −1 at 270°.", 360: "After 360° it is back at the start, and everything begins again."}[angle]
        b.step(f"{angle}°", say)
    b.step("That is the sine", "The height of the point, drawn over the angle, is the sine wave. The way to the right is the cosine.")


@method("Fourier series", r"fourier(?: series| transforms?| analysis)?|harmonics|square wave from sine\w*|fft|frequency spectrum")
def fourier(b: Board, ask: Ask) -> None:
    plot = Plot(b, (0, 4 * math.pi), (-1.5, 1.5), ticks=(False, True), h=240)

    def wave(count: int) -> Function:
        return lambda x: sum(4 / math.pi * math.sin((2 * k - 1) * x) / (2 * k - 1) for k in range(1, count + 1))

    plot.b.path("goal", [plot.at(x, 1 if i % 2 == 0 else -1) for i in range(4) for x in (i * math.pi, (i + 1) * math.pi)], "soft")
    b.step("A corner out of waves", "Can we build this square signal only out of round waves? Fourier says yes.")
    for count in (1, 2, 3, 5, 15):
        plot.curve("s", wave(count))
        if count > 1 and count < 6:
            plot.curve("n", lambda x, k=2 * count - 1: 4 / math.pi * math.sin(k * x) / k, "warn")
        else:
            b.remove("n")
        b.step(f"{count} wave{'s' if count > 1 else ''}", "The first one is slow and big. It already goes up and down at the right places." if count == 1 else f"We add a wave that is {2 * count - 1} times as fast and only 1/{2 * count - 1} as high." if count < 6 else "With 15 waves, it is almost square.")
    b.step("What it is good for", "Every sound and every picture can be cut into waves. MP3 and JPEG leave out the waves nobody notices.")


@method("Taylor series", r"(?:taylor|maclaurin)(?: series| expansion| polynomials?)*")
def taylor(b: Board, ask: Ask) -> None:
    plot = Plot(b, (-6.5, 6.5), (-2.4, 2.4), h=250)
    plot.curve("s", math.sin, "soft")
    b.step("A curve out of powers", "A computer can only add and multiply. How can it calculate the sine of x?")
    words = ["x", "− x³/3!", "+ x⁵/5!", "− x⁷/7!", "+ x⁹/9!"]
    for n in range(1, 6):
        def part(x: float, n: int = n) -> float:
            return sum((-1) ** k * x ** (2 * k + 1) / math.factorial(2 * k + 1) for k in range(n))

        plot.curve("t", part)
        b.text("f", WIDTH / 2, 20, f"sin x ≈ {' '.join(words[:n])}", "accent", 17)
        good = next(x / 10 for x in range(1, 66) if abs(part(x / 10) - math.sin(x / 10)) > 0.05)
        b.step(f"{n} part{'s' if n > 1 else ''}", f"It fits up to about x = {good}." if n > 1 else "Near 0, the sine is almost the same as x itself.")
    b.step("The more, the better", "Each part makes the curve fit a little further away from the middle. Calculators work with such sums.")


@method("Normal distribution", r"normal distribution|bell curve|gaussian (?:distribution|curve)|68[- ]95[- ]99(?:\.7)?(?: rule)?")
def normal(b: Board, ask: Ask) -> None:
    middle, spread = ask.number("mean|average|mu", 170), ask.number("deviation|sd|sigma|std", 8, 0.01)

    def f(x: float) -> float:
        return math.exp(-(((x - middle) / spread) ** 2) / 2)

    plot = Plot(b, (middle - 4 * spread, middle + 4 * spread), (0, 1.12), ticks=(True, False), h=230)
    plot.curve("c", f, "accent")
    b.step("Most are in the middle", f"Many things look like this, such as the height of people. The average here is {number(middle)}, and few are far away from it.")
    for k, share, tone in ((1, "68 %", "done"), (2, "95 %", "soft"), (3, "99.7 %", "warn")):
        plot.area("a", f, middle - k * spread, middle + k * spread, tone)
        plot.curve("c", f, "accent")
        b.text("s", *plot.at(middle, 0.42), share, "", 24)
        b.step(share, f"{share} are between {number(middle - k * spread)} and {number(middle + k * spread)}. That is {k} standard deviation{'s' if k > 1 else ''} to each side.")
    b.step("The rule", "68, 95, 99.7: whoever is outside of the last area is very rare, only 3 of 1,000.")


def _money(value: float) -> str:
    return f"{value:,.0f}"


@method("Compound interest", r"(?:compound|simple)(?: and simple| and compound| vs\.? simple| vs\.? compound)?(?: interest)|interest on interest|investment growth|sip returns?")
def interest(b: Board, ask: Ask) -> None:
    found = re.search(r"(\d+(?:\.\d+)?) ?(?:%|percent)", ask.text)
    rate = float(found[1]) if found and 0 < float(found[1]) <= 40 else 10.0
    years = int(ask.number("for|over|after|years?", 10, 3, 30)) if not (y := re.search(r"(\d{1,2}) years?", ask.text)) else min(30, max(3, int(y[1])))
    start = next((float(n.replace(",", "")) for n in re.findall(r"\d[\d,]{2,}", ask.text)), 1000.0)

    def compound(t: float) -> float:
        return start * (1 + rate / 100) ** t

    plot = Plot(b, (0, years * 1.02), (0, compound(years) * 1.1), names=("years", ""), h=240, x=86, w=610)
    b.step("Money at work", f"{_money(start)} are saved at {number(rate)} percent a year. What will it be after {years} years?")
    plot.curve("s", lambda t: start * (1 + rate / 100 * t), "warn", 0, years)
    simple = start * (1 + rate / 100 * years)
    plot.dot("se", years, simple, _money(simple), "warn", dx=-26, dy=22)
    b.step("Simple interest", f"If you take out the interest every year, it is always {_money(start * rate / 100)}. In the end you have {_money(simple)} together.")
    for t in (1, 2, 3):
        plot.curve("c", compound, "active", 0, t)
        plot.dot("ce", t, compound(t), _money(compound(t)))
        b.step(f"Year {t}", f"{_money(compound(t - 1))} · {1 + rate / 100:g} = {_money(compound(t))}." + (" The interest of the first year now earns interest, too." if t == 2 else ""))
    plot.curve("c", compound, "active", 0, years)
    plot.dot("ce", years, compound(years), _money(compound(years)), dx=-26)
    double = math.log(2) / math.log(1 + rate / 100)
    b.result({"Simple": _money(simple), "Compound": _money(compound(years)), "Doubled after": f"{double:.1f} years"})
    b.step("Interest on interest", f"With compound interest it is {_money(compound(years))}. The curve bends up: time matters more than anything else.")


@method("Exponential growth", r"exponential (?:growth|functions?|curve)|population growth|bacteria(?:l)? growth|doubling|logistic (?:growth|curve|function)|carrying capacity")
def growth(b: Board, ask: Ask) -> None:
    plot = Plot(b, (0, 12), (0, 1100), names=("hours", "bacteria"), h=240, x=76)
    b.step("They double", "One bacterium becomes two, two become four. Let us say this takes one hour.")
    for t in (1, 3, 5, 7):
        plot.curve("e", lambda x: 2**x, "active", 0, t)
        plot.dot("p", t, 2**t, number(2**t))
        b.step(f"After {t} hour{'s' if t > 1 else ''}", f"There are {2**t} now." + (" It still looks harmless." if t == 5 else " In every hour, as many are added as were there before." if t == 7 else ""))
    plot.curve("e", lambda x: 2**x, "active", 0, 10)
    plot.dot("p", 10, 1024, "1,024", dx=34)
    b.step("After 10 hours", "1,024. And after 20 hours it would be more than a million. This is exponential growth.")
    plot.curve("l", lambda x: 800 / (1 + 799 * math.exp(-0.95 * x)), "done")
    plot.line("m", 0, 800, 12, 800, "bad", dash=True)
    b.tone("faint", "e", "p", "p~")
    b.step("But food runs out", "In nature there is a limit. Growth gets slower and stops: this S-shaped curve is called logistic growth.")


@method("Half-life", r"half[- ]?li(?:fe|ves)|radioactive decay|exponential decay|carbon dating")
def half_life(b: Board, ask: Ask) -> None:
    life = float(ask.number("half[- ]?life|period", 5730 if ask.has("carbon") else 8, 0.01))
    start, unit = 160, "years" if ask.has("carbon|years?") else "days"
    plot = Plot(b, (0, 5 * life), (0, 108), x=430, w=280, h=220, names=(unit, "% left"))
    size = 22
    order = random.Random(7).sample(range(start), start)
    for i in range(start):
        b.box(f"a{i}", 40 + i % 16 * size, 34 + i // 16 * size, size - 3, size - 3, "", "active", round=9)
    b.step("Which one is next?", f"These are {start} atoms. Nobody can say when a single one will break. But we know it for many.")
    left = start
    for k in range(1, 6):
        b.tone("faint", *(f"a{i}" for i in order[start - left : start - left // 2]))
        left -= left // 2
        plot.curve("c", lambda t: 100 * 0.5 ** (t / life), "active", 0, k * life)
        plot.dot("p", k * life, 100 * 0.5**k, f"{number(100 * 0.5**k)} %", dx=12)
        b.step(f"After {number(k * life)} {unit}", f"Half of what was left is gone. {left} atoms are still there.")
    b.result({"Half-life": f"{number(life)} {unit}", "Left after 5": "3.1 %"})
    b.step("A clock", "In every such time, half of the rest breaks, never all of it. With carbon, one can tell how old bones are.")


@method("Supply and demand", r"supply and demand|demand and supply|demand curve|supply curve|market equilibrium|law of (?:demand|supply)|price elasticity")
def supply_demand(b: Board, ask: Ask) -> None:
    plot = Plot(b, (0, 10), (0, 10), names=("amount", "price"), ticks=(False, False), h=250)

    def label(name: str, x: float, y: float, text: str, tone: str) -> None:
        px, py = plot.at(x, y)
        b.text(name, px, py, text, tone, 14, "left")

    plot.curve("d", lambda x: 9 - 0.8 * x, "active", 0.4, 9.4)
    label("dt", 8.3, 2.9, "demand", "accent")
    b.step("What buyers want", "The cheaper something is, the more people buy. So the demand goes down to the right.")
    plot.curve("s", lambda x: 1 + 0.8 * x, "done", 0.4, 9.4)
    label("st", 8.3, 7.0, "supply", "done")
    b.step("What sellers want", "The higher the price, the more is offered. So the supply goes up.")
    plot.line("p", 0, 8, 1.25, 8, "bad", dash=True)
    plot.dot("x", 1.25, 8, "too expensive", "bad", dx=60)
    b.step("Too expensive", "At a high price, few want to buy and many want to sell. Goods lie around, so the price falls.")
    plot.line("p", 0, 5, 5, 5, "accent", dash=True)
    plot.dot("x", 5, 5, "balance", "active")
    b.step("The balance", "Here, exactly as much is sold as people want. Both sides are happy with this price.")
    b.tone("faint", "d")
    plot.curve("d2", lambda x: 11.4 - 0.8 * x, "active", 1.9, 9.8)
    plot.line("p", 0, 6.2, 6.5, 6.2, "accent", dash=True)
    plot.dot("x", 6.5, 6.2, "new balance", "active")
    b.step("More people want it", "If something is in fashion, the whole demand moves to the right. The price rises, and more is made.")


@method("Break-even point", r"break[- ]?even(?: point| analysis)*|fixed and variable costs?|cost volume profit")
def break_even(b: Board, ask: Ask) -> None:
    fixed, each, price = float(ask.number("fixed(?: costs?)?", 2000, 1)), float(ask.number("variable(?: costs?)?|cost each", 20, 0)), float(ask.number("price|sell\\w*", 60, 0.01))
    if price <= each:
        fixed, each, price = 2000.0, 20.0, 60.0
    point = fixed / (price - each)
    top = point * 2
    plot = Plot(b, (0, top), (0, price * top * 1.08), names=("pieces sold", ""), h=240, x=86, w=610)
    plot.line("f", 0, fixed, top, fixed, "soft")
    b.step("Costs that are always there", f"Rent and machines cost {_money(fixed)}, even if nothing is sold.")
    plot.curve("c", lambda x: fixed + each * x, "bad")
    b.step("Every piece costs", f"Each piece costs {number(each)} more. So the red line shows all costs.")
    plot.curve("r", lambda x: price * x, "done")
    b.step("What comes in", f"Each piece is sold for {number(price)}. The green line starts at 0, but it is steeper.")
    plot.dot("p", point, price * point, f"{number(math.ceil(point))} pieces", dx=-54)
    b.step("They meet", f"{_money(fixed)} : ({number(price)} − {number(each)}) = {number(round(point, 1))}. From here on, more comes in than goes out.")
    b.result({"Break-even": f"{math.ceil(point)} pieces", "Money needed": _money(price * point)})
    b.step("Loss and profit", "On the left of this point, the company loses money. On the right, it earns some.")


def _ball(b: Board, x: float, y: float, text: str = "", tone: str = "active", r: float = 13) -> None:
    b.dot("ball", x, y, "", tone, r)
    if text:
        half = wide(text, 14) / 2 + 4
        b.text("said", min(max(x, half), WIDTH - half), max(16, y - r - 10), text, "accent", 14, once=True)


@method("Projectile motion", r"projectile(?: motion)?(?: launched)?|(?:throw(?:n|ing)?|kick(?:ed|ing)?) (?:a )?ball|ballistic trajectory|parabolic motion")
def projectile(b: Board, ask: Ask) -> None:
    speed, angle = float(ask.number("speed|velocity|at|v", 20, 1, 500)), float(ask.number("angle|degrees?", 45, 5, 85))
    if found := re.search(r"(\d+(?:\.\d+)?) ?(?:°|deg)", ask.text):
        angle = min(85.0, max(5.0, float(found[1])))
    g, a = 9.81, math.radians(angle)
    vx, vy = speed * math.cos(a), speed * math.sin(a)
    time, far, high = 2 * vy / g, 2 * vy / g * vx, vy * vy / 2 / g
    unit = min(600 / far, 200 / high)
    x0, floor = (WIDTH - far * unit) / 2, 246

    def at(t: float) -> tuple[float, float]:
        return x0 + vx * t * unit, floor - (vy * t - g * t * t / 2) * unit

    b.line("ground", 30, floor + 13, 730, floor + 13)
    _ball(b, *at(0))
    b.line("v", x0, floor, x0 + math.cos(a) * 90, floor - math.sin(a) * 90, tone="active", arrow=True)
    b.step("The throw", f"A ball is thrown with {number(speed)} m/s, at an angle of {number(angle)}°.")
    b.line("vx", x0, floor, x0 + math.cos(a) * 90, floor, tone="done", arrow=True)
    b.line("vy", x0 + math.cos(a) * 90, floor, x0 + math.cos(a) * 90, floor - math.sin(a) * 90, tone="bad", arrow=True)
    b.step("Two motions in one", f"Forward it always moves with {_round(vx)} m/s. Upwards it starts with {_round(vy)} m/s, but gravity slows it down.")
    b.remove("v", "vx", "vy")
    for share, title in ((0.25, "Going up"), (0.5, "The highest point"), (0.75, "Coming down"), (1, "Landing")):
        t = time * share
        b.path("way", [at(time * share * i / 40) for i in range(41)], "accent")
        _ball(b, *at(t), f"{_round(t)} s")
        now = vy - g * t
        say = {0.25: f"After {_round(t)} seconds it still rises, but slower: {_round(now)} m/s.", 0.5: f"For a moment it does not rise any more. It is {_round(high)} m high.", 0.75: f"Now gravity pulls it down, faster and faster: {_round(-now)} m/s.", 1: f"After {_round(time)} seconds it lands, {_round(far)} m away."}[share]
        b.step(title, say)
    b.mover("fly", [at(time * i / 24) for i in range(25)], max(1.2, min(time, 5)))
    b.remove("ball")
    b.result({"Distance": f"{_round(far)} m", "Height": f"{_round(high)} m", "Time": f"{_round(time)} s"})
    b.step("The whole flight", "The path is a parabola. Without air, a throw at 45° goes the furthest.")


@method("Free fall", r"free[- ]?fall(?:ing)?(?: bod(?:y|ies))?|falling (?:objects?|bod(?:y|ies))|acceleration due to gravity|gravity on earth|drop(?:ped|ping)? (?:a|from)[^,;?]{0,30}")
def free_fall(b: Board, ask: Ask) -> None:
    high = float(ask.number("height|from|of", 80, 5, 500))
    if found := re.search(r"(\d+(?:\.\d+)?) ?m(?:eters?|etres?)?\b", ask.text):
        high = min(500.0, max(5.0, float(found[1])))
    g = 9.81
    time, unit = math.sqrt(2 * high / g), 230 / high
    b.line("wall", 250, 26, 250, 262)
    b.line("ground", 200, 262, 560, 262)
    for share in (0, 0.25, 0.5, 0.75, 1):
        b.text(f"m{share}", 240, 30 + 230 * share, f"{number(round(high * (1 - share), 1))} m", "faint", 12, "right")
    b.dot("ball", 330, 26, "", "active", 11)
    b.step("Let it go", f"A stone is dropped from {number(high)} m. At first it does not move at all.")
    seconds = [t for t in range(1, int(time) + 1)][:6] if time >= 2 else [round(time * k / 3, 2) for k in (1, 2)]
    if len(seconds) > 5:
        seconds = [1, 2, 4, 6]
    for t in seconds:
        way = g * t * t / 2
        y = 26 + way * unit
        b.dot(f"s{t}", 330, y - 0, "", "soft", 6)
        b.dot("ball", 330, y, "", "active", 11)
        b.text(f"w{t}", 360, y + 5, f"{t} s: {_round(way)} m, {_round(g * t)} m/s", "accent", 13, "left")
        b.step(f"After {t} s", f"It has fallen {_round(way)} m and is {_round(g * t)} m/s fast. Every second adds 9.81 m/s.")
    b.dot("ball", 330, 258, "", "bad", 11)
    b.result({"Time": f"{_round(time)} s", "Speed at the ground": f"{_round(g * time)} m/s = {_round(g * time * 3.6)} km/h"})
    b.step("The ground", "The distances get bigger and bigger. Without air, a feather would fall just as fast as a stone.")


@method("Pendulum", r"(?:simple )?pendulums?(?: swing\w*| motion| period)?")
def pendulum(b: Board, ask: Ask) -> None:
    long = float(ask.number("length|long|l", 1, 0.05, 50))
    period = 2 * math.pi * math.sqrt(long / 9.81)
    px, py, r, wide_angle = 380, 24, 190, math.radians(34)

    def at(phase: float) -> tuple[float, float]:
        angle = wide_angle * math.cos(phase)
        return px - r * math.sin(angle), py + r * math.cos(angle)

    def show(phase: float) -> None:
        b.line("rope", px, py, *at(phase))
        b.dot("bob", *at(phase), "", "active", 16)

    b.line("top", 320, py, 440, py)
    b.path("way", [at(math.pi * i / 30) for i in range(31)], "soft", dash=True)

    def bars(up: float) -> None:
        for i, (name, share, tone) in enumerate((("height", up, "warn"), ("motion", 1 - up, "done"))):
            b.box(f"e{i}", 610 + i * 66, 236 - 170 * share, 46, max(170 * share, 2), "", tone)
            b.text(f"et{i}", 633 + i * 66, 256, name, "soft", 13)

    show(0)
    bars(1)
    b.step("Pulled to the side", f"A weight hangs on a rope of {number(long)} m. We lift it, and give it energy of height.")
    for phase, title, up, say in ((math.pi / 2, "At the lowest point", 0, "It is fastest here. All its energy is now motion."), (math.pi, "On the other side", 1, "It rises almost as high as before. For a moment it stands still."), (math.pi / 2, "And back", 0, "Again through the middle. The energy only changes its form.")):
        show(phase)
        bars(up)
        b.step(title, say)
    b.remove("rope", "bob")
    b.mover("swing", [at(2 * math.pi * i / 40) for i in range(41)], max(0.8, min(period, 6)), anchor=[px, py])
    b.result({"One swing": f"{period:.2f} s", "Formula": "T = 2π · √(l : g)"})
    b.step("The same time", f"There and back takes {period:.2f} seconds. It does not matter how heavy it is, only how long the rope is.")


@method("Spring and simple harmonic motion", r"simple harmonic motion|shm|(?:mass[- ])?spring(?: oscillat\w*| motion| mass system| constant)?|oscillations?|hooke'?s law")
def spring(b: Board, ask: Ask) -> None:
    plot = Plot(b, (0, 4 * math.pi), (-1.3, 1.3), x=300, w=410, h=210, y=40, names=("time", ""), ticks=(False, False))
    top, rest = 20, 145

    def show(phase: float, to: float) -> None:
        y = rest + 62 * math.cos(phase)
        turns = 9
        points = [(150, top)] + [(150 + (16 if i % 2 else -16), top + 12 + (y - 24 - top - 12) * i / turns) for i in range(1, turns)] + [(150, y - 22)]
        b.path("spring", points)
        b.box("weight", 122, y - 22, 56, 44, "", "active", deep=True)
        plot.curve("c", lambda x: -math.cos(x), "active", 0, max(to, 0.02))
        plot.dot("p", to, -math.cos(to))

    b.line("top", 90, top, 210, top)
    show(0, 0.05)
    b.step("Pull and let go", "A weight hangs on a spring. We pull it down. The further we pull, the stronger the spring pulls back.")
    for phase, to, title, say in ((math.pi / 2, math.pi / 2, "Through the middle", "The spring pulls it up. In the middle it is fastest, so it does not stop there."), (math.pi, math.pi, "At the top", "Now the spring is pressed together, and pushes it down again."), (math.pi * 1.5, math.pi * 1.5, "Down again", "Through the middle once more, in the other direction."), (0, 2 * math.pi, "One full turn", "It is back where it began. The time for this is always the same.")):
        show(phase, to)
        b.step(title, say)
    plot.curve("c", lambda x: -math.cos(x), "active")
    b.remove("p", "p~")
    b.result({"Force": "F = −k · x", "Time": "T = 2π · √(m : k)"})
    b.step("A wave in time", "Drawn over time, it is a cosine wave. Strings, clocks and atoms swing in the same way.")


@method("Waves", r"(?:transverse |longitudinal |sound |light |water )?waves?(?: motion| properties)?|wavelength(?: and frequency)?|amplitude(?: and frequency)?|(?:wave )?interference|superposition(?: of waves)?|standing waves?|beats")
def waves(b: Board, ask: Ask) -> None:
    plot = Plot(b, (0, 4 * math.pi), (-2.3, 2.3), ticks=(False, False), h=240, w=640)
    plot.curve("a", math.sin, "active")
    b.step("Up and down", "A wave moves energy, but not the water itself. Each point only goes up and down.")
    top = plot.at(math.pi / 2, 1)
    plot.line("h", math.pi / 2, 0, math.pi / 2, 1, "done")
    b.text("ht", top[0], top[1] - 12, "amplitude", "done", 14)
    b.step("How strong", "The amplitude is the height. For sound it means loud, and for light it means bright.")
    plot.line("w", math.pi / 2, 1.35, math.pi * 2.5, 1.35, "warn")
    b.text("wt", *plot.at(math.pi * 1.5, 1.55), "wavelength", "accent", 14)
    b.step("How long", "The wavelength is the way from one top to the next. Short waves are high tones, or blue light.")
    b.remove("h", "ht", "w", "wt")
    plot.curve("b", lambda x: 0.9 * math.sin(x), "warn")
    plot.curve("s", lambda x: 1.9 * math.sin(x), "done")
    b.step("Together they get stronger", "If two waves meet top on top, they add up. That is called constructive interference.")
    plot.curve("b", lambda x: -math.sin(x), "warn")
    plot.curve("s", lambda x: 0.0, "done")
    b.step("Or they delete each other", "If a top meets a valley, nothing is left. Headphones that make it quiet use exactly this.")
    b.result({"Speed": "wavelength · frequency"})
    b.step("One formula for all", "Speed = wavelength · frequency. It is true for sound, light, radio and the sea.")


@method("Doppler effect", r"doppler(?: effect| shift)?|ambulance siren")
def doppler(b: Board, ask: Ask) -> None:
    def rings(points: list[float], x: float, moving: bool) -> None:
        for i, center in enumerate(points):
            r = 26 + 30 * (len(points) - 1 - i)
            b.path(f"r{i}", [(center + r * math.cos(math.radians(t)), 150 + r * math.sin(math.radians(t))) for t in range(0, 361, 10)], "accent" if moving else "soft")
        b.icon("car", x, 150, "truck", 40, "active")

    b.icon("l", 110, 150, "ear", 40)
    b.icon("rr", 650, 150, "ear", 40)
    rings([380] * 4, 380, False)
    b.step("Standing still", "The siren sends out waves in all directions. Both people hear the same tone.")
    rings([335, 352, 369, 386], 400, True)
    b.step("Now it drives", "It drives to the right, and runs after its own waves. In front of it, they are pushed together.")
    b.look("rr")
    b.text("t1", 650, 200, "higher", "done", 15)
    b.step("In front", "More waves arrive every second. So the tone is higher.")
    b.look("l")
    b.text("t2", 110, 200, "lower", "bad", 15)
    b.step("Behind", "The waves are pulled apart. Fewer arrive every second, and the tone is lower.")
    b.step("What it is good for", "Radar measures the speed of cars like this. And the light of far galaxies is redder, because they move away.")


@method("Refraction of light", r"refraction(?: of light)?|snell'?s law|refractive index|light (?:bending|through (?:water|glass))|total internal reflection|bending of light")
def refraction(b: Board, ask: Ask) -> None:
    n = float(ask.number("index|n|refractive index", 1.33, 1.0001, 3))
    angle = float(ask.number("angle|at|incidence", 50, 5, 85))
    out = math.degrees(math.asin(math.sin(math.radians(angle)) / n))
    cx, cy, far = 380, 146, 140
    b.box("water", 60, cy, 640, 146, "", "soft", round=0)
    b.text("t1", 110, cy - 12, "air", "soft", 14)
    b.text("t2", 110, cy + 24, "water" if n == 1.33 else f"n = {number(n)}", "soft", 14)
    b.line("normal", cx, 14, cx, 286, tone="lane")
    a, o = math.radians(angle), math.radians(out)
    start = (cx - far * math.sin(a), cy - far * math.cos(a))
    b.line("in", *start, cx, cy, tone="active", arrow=True)
    b.text("a1", cx - 34, cy - 70, f"{number(angle)}°", "accent", 15)
    b.step("Light meets water", f"A ray of light hits the water at an angle of {number(angle)}°, measured from the upright line.")
    b.line("straight", cx, cy, cx + far * math.sin(a), cy + far * math.cos(a), tone="faint", dash=True)
    b.step("Straight on?", "If nothing happened, it would go straight on. But light is slower in water.")
    b.line("out", cx, cy, cx + far * math.sin(o), cy + far * math.cos(o), tone="done", arrow=True)
    b.text("a2", cx + 30, cy + 80, f"{out:.0f}°", "done", 15)
    b.step("It bends", f"It bends towards the upright line. In the water the angle is only {out:.0f}°.")
    limit = math.degrees(math.asin(1 / n))
    b.result({"Snell's law": f"1 · sin {number(angle)}° = {number(n)} · sin {out:.1f}°", "Limit from below": f"{limit:.0f}°"})
    b.step("Why it matters", f"Glasses, cameras and rainbows work because of this. From below, light above {limit:.0f}° cannot get out at all: so it stays in a glass fibre.")


@method("Lens and image", r"(?:convex |concave |converging )?lens(?:es)?(?: formula| images?| ray diagram)?|ray diagrams?|image formation|(?:concave |convex )?mirrors?(?: formula| ray diagram)?|focal length")
def lens(b: Board, ask: Ask) -> None:
    f, u = float(ask.number("focal length|focus|f", 10, 1, 100)), float(ask.number("object(?: distance)?|distance|u", 30, 1, 400))
    if abs(u - f) < 0.5 or u < f:
        f, u = 10.0, 30.0
    v = u * f / (u - f)
    unit = min(300 / u, 320 / v)
    cx, cy = 60 + u * unit + 20, 150
    high = min(70.0, 120 * u / v / 1.0, 110)
    small = high * v / u
    b.line("axis", 20, cy, 740, cy, tone="axis")
    b.path("lens", [(cx + 13 * math.cos(math.radians(t)), cy + 122 * math.sin(math.radians(t))) for t in range(0, 361, 8)], "accent")
    for side in (-1, 1):
        b.dot(f"f{side}", cx + side * f * unit, cy, "", "warn", 5)
        b.text(f"ft{side}", cx + side * f * unit, cy + 20, "F", "soft", 13)
    ox, ix = cx - u * unit, cx + v * unit
    b.line("obj", ox, cy, ox, cy - high, tone="done", arrow=True)
    b.step("In front of the lens", f"An arrow stands {number(u)} cm in front of a lens. Its focus F is {number(f)} cm away.")
    b.line("r1", ox, cy - high, cx, cy - high, tone="active")
    b.line("r1b", cx, cy - high, ix, cy + small, tone="active", arrow=True)
    b.step("The first ray", "A ray that comes in parallel to the line is bent so that it goes through the focus.")
    b.line("r2", ox, cy - high, ix, cy + small, tone="warn", arrow=True)
    b.step("The second ray", "A ray through the middle of the lens goes straight on.")
    b.line("img", ix, cy, ix, cy + small, tone="bad", arrow=True)
    b.step("Where they meet", f"There is the picture: {_round(v)} cm behind the lens, {'smaller' if v < u else 'bigger'} and upside down.")
    b.result({"1/f = 1/u + 1/v": f"v = {_round(v)} cm", "Size": f"{_round(v / u)} times"})
    b.step("Like in your eye", "Your eye and every camera work like this. The brain turns the picture around again.")


@method("Ohm's law", r"ohm'?s? law|voltage,? (?:and )?current(?:,? (?:and )?resistance)?|(?:simple )?electric(?:al)? circuits?|resistance and current|series and parallel(?: circuits?| resistors?)?|resistors? in (?:series|parallel)")
def ohm(b: Board, ask: Ask) -> None:
    volt, ohms = float(ask.number("voltage|volts?|v|battery", 12, 0.1)), float(ask.number("resistance|resistor|ohms?|r", 6, 0.1))
    way = [(170, 70), (590, 70), (590, 230), (170, 230), (170, 70)]
    b.path("wire", way)
    b.icon("bat", 170, 150, "battery", 52, "active")
    b.box("res", 330, 212, 100, 36, f"{number(ohms)} Ω", "warn", deep=True)
    b.icon("lamp", 590, 150, "bulb", 52)
    b.text("v", 104, 156, f"{number(volt)} V", "accent", 17)

    def flow(volt: float, ohms: float) -> float:
        amps = volt / ohms
        b.mover("e", way, max(0.8, min(7.0, 5 / max(amps, 0.1))))
        b.text("i", 380, 58, f"{_round(amps)} A", "done", 18)
        return amps

    b.step("Three things", "The voltage pushes, the current flows, and the resistance holds it back. Like water in a pipe.")
    amps = flow(volt, ohms)
    b.step("Ohm's law", f"Current = voltage : resistance. {number(volt)} : {number(ohms)} = {_round(amps)} ampere.")
    b.text("v", 104, 156, f"{number(volt * 2)} V", "accent", 17)
    amps = flow(volt * 2, ohms)
    b.look("lamp")
    b.step("Twice the voltage", f"With {number(volt * 2)} volts, twice as much flows: {_round(amps)} ampere. The lamp is brighter.")
    b.text("v", 104, 156, f"{number(volt)} V", "accent", 17)
    b.change("res", text=f"{number(ohms * 2)} Ω")
    amps = flow(volt, ohms * 2)
    b.step("Twice the resistance", f"Now only half as much can flow: {_round(amps)} ampere.")
    b.result({"Current": "I = V : R", "In a row": "R₁ + R₂", "Side by side": "1/R = 1/R₁ + 1/R₂"})
    b.step("Good to know", "In a row, resistances add up. Side by side, the current has two ways, so the whole resistance gets smaller.")


@method("Capacitor charging", r"(?:rc circuits?|capacitors?)(?: charging| discharging)*|charging (?:of )?(?:a )?capacitor|time constant")
def capacitor(b: Board, ask: Ask) -> None:
    plot = Plot(b, (0, 5.2), (0, 112), names=("time in RC", "charge in %"), h=240)

    def f(t: float) -> float:
        return 100 * (1 - math.exp(-t))

    b.step("Empty at first", "A capacitor stores charge, like a small tank. Through a resistor, it is filled slowly.")
    for t in (1, 2, 3, 5):
        plot.curve("c", f, "active", 0, t)
        plot.dot("p", t, f(t), f"{f(t):.0f} %")
        b.step(f"After {t} · RC", {1: "It is 63 % full. At first it goes fast, because nothing pushes back.", 2: "86 %. The fuller it is, the more it pushes back.", 3: "95 %. Now it gets very slow.", 5: "99 %: we call that full."}[t])
    plot.curve("d", lambda t: 100 * math.exp(-t), "bad")
    b.step("Empty again", "When it is discharged, it is the same curve upside down: fast at first, then slower and slower.")


@method("Inclined plane", r"inclined planes?|force(?:s)? on a slope|block on (?:a |an )?(?:ramp|slope|incline\w*)|free body diagrams?")
def slope(b: Board, ask: Ask) -> None:
    angle, mass = float(ask.number("angle|at|of", 30, 5, 60)), float(ask.number("mass|weight|block", 10, 0.1))
    a, g = math.radians(angle), 9.81
    long = 430
    x0, y0 = 150, 262
    top = (x0 + long * math.cos(a), y0 - long * math.sin(a))
    if top[1] < 40:
        long *= (y0 - 40) / (y0 - top[1])
        top = (x0 + long * math.cos(a), y0 - long * math.sin(a))
    b.path("ramp", [(x0, y0), (top[0], y0), top], "head", area=True)
    b.path("rampl", [(x0, y0), (top[0], y0), top, (x0, y0)])
    b.text("ang", x0 + 62, y0 - 9, f"{number(angle)}°", "accent", 14)
    mx, my = x0 + long * 0.55 * math.cos(a), y0 - long * 0.55 * math.sin(a)
    ux, uy = -math.cos(a), math.sin(a)
    nx, ny = -math.sin(a), -math.cos(a)
    side = 36
    corner = [(mx + ux * side / 2, my + uy * side / 2), (mx - ux * side / 2, my - uy * side / 2)]
    b.path("block", [*corner, (corner[1][0] + nx * side, corner[1][1] + ny * side), (corner[0][0] + nx * side, corner[0][1] + ny * side)], "active", area=True)
    cx, cy = mx + nx * side / 2, my + ny * side / 2
    force = mass * g
    unit = 96
    b.step("A block on a ramp", f"A block of {number(mass)} kg stands on a ramp of {number(angle)}°. Will it slide?")
    b.line("w", cx, cy, cx, cy + unit, tone="bad", arrow=True)
    b.text("wt", cx + 44, cy + unit - 6, f"{_round(force)} N", "bad", 14)
    b.step("Straight down", f"Gravity pulls it straight down: {number(mass)} · 9.81 = {_round(force)} newton.")
    b.line("p", cx, cy, cx + ux * unit * math.sin(a), cy + uy * unit * math.sin(a), tone="accent", arrow=True)
    b.text("pt", cx + ux * unit * math.sin(a) - 46, cy + uy * unit * math.sin(a) - 4, f"{_round(force * math.sin(a))} N", "accent", 14)
    b.step("Along the ramp", f"A part of it pulls along the ramp: {_round(force)} · sin {number(angle)}° = {_round(force * math.sin(a))} N.")
    b.line("n", cx, cy, cx + nx * unit * math.cos(a), cy + ny * unit * math.cos(a), tone="done", arrow=True)
    b.text("nt", cx + nx * unit * math.cos(a) - 40, cy + ny * unit * math.cos(a) + 2, f"{_round(force * math.cos(a))} N", "done", 14)
    b.step("The ramp pushes back", f"It holds the other part: {_round(force)} · cos {number(angle)}° = {_round(force * math.cos(a))} N, at a right angle.")
    b.result({"It slides if friction is below": f"{math.tan(a):.2f}", "Without friction": f"{_round(g * math.sin(a))} m/s²"})
    b.step("Will it slide?", f"It stays only if the friction can hold {_round(force * math.sin(a))} N. The steeper the ramp, the harder that is.")


@method("Newton's laws of motion", r"newton'?s? (?:three |3 )?(?:(?:first|second|third|1st|2nd|3rd) )?laws?(?: of motion)?|f ?= ?ma|laws of motion")
def newton_laws(b: Board, ask: Ask) -> None:
    b.line("ground", 40, 210, 720, 210)
    b.dot("ball", 120, 190, "", "active", 20)
    b.step("1. Nothing changes by itself", "A thing that rests stays at rest. A thing that moves goes on for ever, unless a force acts on it.")
    b.remove("ball")
    b.mover("roll", [(100 + i * 60, 190) for i in range(11)], 3)
    b.step("It would never stop", "On earth, a ball stops because of friction. In space, it would roll on for ever.")
    for i, (mass, y) in enumerate(((1, 120), (4, 178))):
        size = 34 + mass * 6
        b.box(f"m{i}", 120, y - size / 2, size, size, f"{mass} kg", "soft", deep=True)
        b.line(f"f{i}", 60, y, 114, y, tone="active", arrow=True)
    b.remove("ground")
    b.step("2. Force = mass · acceleration", "Both are pushed with the same force. Which one gets faster?")
    b.change("m0", x=600)
    b.change("m1", x=240)
    b.look("m0")
    b.step("The light one wins", "With 4 times the mass, it speeds up only a quarter as much. So F = m · a.")
    b.remove("m*", "f*")
    b.icon("rocket", 380, 110, "rocket", 90)
    b.line("up", 440, 130, 440, 50, tone="done", arrow=True)
    b.line("down", 340, 160, 340, 240, tone="bad", arrow=True)
    b.text("t1", 500, 90, "the rocket", "done", 14)
    b.text("t2", 280, 210, "the gas", "bad", 14)
    b.step("3. Action and reaction", "Every push has a push back that is just as strong. The rocket pushes gas down, and the gas pushes the rocket up.")


@method("Collisions and momentum", r"(?:elastic |inelastic )?collisions?(?! in hash)(?: in physics)?|(?:conservation of )?(?:linear )?momentum")
def collision(b: Board, ask: Ask) -> None:
    m1, m2, v1, v2 = 3.0, 1.0, 2.0, -2.0
    b.line("ground", 40, 200, 720, 200)

    def balls(x1: float, x2: float, a: float, c: float) -> None:
        for i, (x, v, m, r, tone) in enumerate(((x1, a, m1, 34, "soft"), (x2, c, m2, 22, "warn"))):
            b.dot(f"b{i}", x, 200 - r, f"{number(m)} kg", tone, r)
            if v:
                side = 1 if v > 0 else -1
                b.line(f"v{i}", x + side * (r + 6), 200 - r, x + side * (r + 6 + abs(v) * 22), 200 - r, tone="active", arrow=True)
            else:
                b.remove(f"v{i}")
            b.text(f"t{i}", x, 224, f"{_round(v)} m/s", "accent", 14)

    balls(150, 600, v1, v2)
    b.step("Two balls", f"The heavy one comes from the left with {number(v1)} m/s, the light one from the right with {number(-v2)} m/s.")
    p = m1 * v1 + m2 * v2
    b.text("p", WIDTH / 2, 40, f"momentum: 3 · 2 − 1 · 2 = {number(p)}", "", 17)
    b.step("Momentum", "Momentum is mass times speed. Together they have 4. This number will not change.")
    balls(340, 398, 0, 0)
    b.step("Crash!", "For a very short time they press each other together.")
    after1 = (m1 - m2) / (m1 + m2) * v1 + 2 * m2 / (m1 + m2) * v2
    after2 = 2 * m1 / (m1 + m2) * v1 + (m2 - m1) / (m1 + m2) * v2
    balls(340, 620, after1, after2)
    b.text("p", WIDTH / 2, 40, f"momentum: 3 · {_round(after1)} + 1 · {_round(after2)} = {number(round(m1 * after1 + m2 * after2, 2))}", "", 17)
    b.step("If they bounce", f"The light one flies away with {_round(after2)} m/s, and the heavy one stops. The momentum is still {number(p)}.")
    common = p / (m1 + m2)
    balls(400, 458, common, common)
    b.text("p", WIDTH / 2, 40, f"momentum: 4 · {_round(common)} = {number(p)}", "", 17)
    b.step("If they stick together", f"Then both go on with {_round(common)} m/s. The momentum is the same, but motion was turned into heat.")


@method("Energy conservation", r"(?:conservation of energy|energy conservation|kinetic and potential energy|potential and kinetic energy|kinetic energy|potential energy|mechanical energy|roller ?coaster(?: energy)?)")
def energy(b: Board, ask: Ask) -> None:
    def track(t: float) -> tuple[float, float]:
        return 50 + t * 500, 150 - 95 * math.cos(t * 3 * math.pi) * (1 - 0.32 * t)

    b.path("track", [track(i / 80) for i in range(81)])
    low = 245.0

    def show(t: float) -> None:
        x, y = track(t)
        share = (low - y) / (low - track(0)[1])
        b.dot("car", x, y - 13, "", "active", 12)
        for i, (name, part, tone) in enumerate((("height", share, "warn"), ("motion", 1 - share, "done"))):
            b.box(f"e{i}", 610 + i * 66, 240 - 190 * part, 46, max(190 * part, 2), f"{part * 100:.0f} %" if part > 0.12 else "", tone)
            b.text(f"et{i}", 633 + i * 66, 260, name, "soft", 13)

    show(0)
    b.step("At the top", "The car stands high up. All its energy is in the height. This is potential energy.")
    for t, title, say in ((0.17, "Downhill", "It gets faster. The height turns into motion, which is kinetic energy."), (0.335, "In the valley", "Here it is fastest. Nearly everything has become motion."), (0.66, "Up the next hill", "It climbs, gets slower, and stores energy in the height again."), (1, "And so on", "Without friction, this would go on for ever.")):
        show(t)
        b.step(title, say)
    b.step("The sum stays the same", "Energy is never lost, it only changes its form. The next hill can never be higher than the first one.")


@method("Orbits and Kepler's laws", r"kepler'?s? (?:(?:first|second|third|three|3) )?laws?|planetary (?:orbits?|motion)|orbits? of (?:the )?(?:planets?|earth|satellites?)|(?:satellite|elliptical) orbits?")
def kepler(b: Board, ask: Ask) -> None:
    a, e = 250.0, 0.55
    bb, c = a * math.sqrt(1 - e * e), a * e
    cx, cy = 400, 150
    small = 0.6

    def at(mean: float) -> tuple[float, float]:
        big = mean
        for _ in range(12):
            big -= (big - e * math.sin(big) - mean) / (1 - e * math.cos(big))
        return cx - a * math.cos(big), cy - bb * math.sin(big) * small

    sun = (cx - c, cy)
    b.path("way", [at(2 * math.pi * i / 90) for i in range(91)])
    b.icon("sun", *sun, "sun", 54, "active")
    b.dot("p", *at(0), "", "soft", 9)
    b.step("1. An ellipse", "Planets do not move in circles, but in ellipses. The sun is not in the middle, but in one focus.")
    b.path("s1", [sun, *(at(2 * math.pi * (i / 90 - 0.05)) for i in range(10))], "done", area=True)
    b.step("Near the sun", "In one month, the planet flies this far. It is near the sun, and very fast.")
    b.path("s2", [sun, *(at(math.pi + 2 * math.pi * (i / 90 - 0.05)) for i in range(10))], "warn", area=True)
    b.step("2. The same area", "Far away it is slow. But the line to the sun covers the same area in the same time.")
    b.remove("p")
    b.mover("fly", [at(2 * math.pi * i / 72) for i in range(73)], 6)
    b.step("Watch it", "See how it speeds up near the sun, and gets slower far away.")
    b.mover("fly", [at(2 * math.pi * i / 72) for i in range(73)], 6)
    b.result({"3rd law": "T² : a³ is the same for all planets"})
    b.step("3. Far away means slow", "Mercury needs 88 days for one turn, the earth 365 days, and Neptune 165 years.")


@method("AM and FM", r"(?:am|fm)(?: and (?:am|fm)| vs\.? (?:am|fm))?(?: modulation| radio| signals?)|(?:amplitude|frequency) modulation|modulation(?: techniques)?")
def modulation(b: Board, ask: Ask) -> None:
    left, w = 60, 640

    def wave(name: str, y: float, high: float, f: Function, tone: str) -> None:
        b.path(name, [(left + w * i / 320, y - high * f(i / 320)) for i in range(321)], tone)

    def sound(t: float) -> float:
        return math.sin(4 * math.pi * t)

    wave("s", 50, 26, sound, "done")
    b.text("st", left, 14, "sound", "done", 13, "left")
    b.step("A slow wave", "This is the sound. It is much too slow to fly through the air as a radio wave.")
    wave("c", 125, 22, lambda t: math.sin(60 * math.pi * t), "soft")
    b.text("ct", left, 94, "carrier", "soft", 13, "left")
    b.step("A fast wave", "The carrier is fast enough for that, but it says nothing. So it has to carry the sound.")
    wave("a", 205, 15, lambda t: (1 + 0.9 * sound(t)) * math.sin(60 * math.pi * t), "active")
    b.text("at", left, 170, "AM", "accent", 13, "left")
    b.step("AM: change the height", "The sound makes the carrier higher and lower. This goes far, but thunderstorms can be heard, too.")
    wave("f", 285, 20, lambda t: math.sin(60 * math.pi * t - 9 * math.cos(4 * math.pi * t)), "warn")
    b.text("ft", left, 256, "FM", "accent", 13, "left")
    b.step("FM: change the speed", "The height stays the same, but the waves come faster and slower. Noise changes the height, so FM sounds cleaner.")


@method("Sampling and quantization", r"(?:sampling(?: and quanti[sz]ation| theorem| rate)?(?! distribution)|quanti[sz]ation|nyquist(?: theorem| rate)?|analog(?:ue)? to digital(?: conversion)?|adc|digiti[sz]ation|aliasing|pcm)")
def sampling(b: Board, ask: Ask) -> None:
    plot = Plot(b, (0, 4 * math.pi), (-1.3, 1.3), ticks=(False, False), h=230)

    def f(t: float) -> float:
        return math.sin(t) * 0.8 + 0.25 * math.sin(3 * t)

    plot.curve("c", f, "accent")
    b.step("A smooth signal", "Sound is a smooth curve. A computer can only store numbers. How does a song get into it?")
    count = 24
    points = [(4 * math.pi * i / count, f(4 * math.pi * i / count)) for i in range(count + 1)]
    for i, (t, y) in enumerate(points):
        plot.line(f"l{i}", t, 0, t, y, "soft")
        plot.dot(f"d{i}", t, y, r=4)
    b.step("Sampling", "We measure the height again and again, at equal times. A CD does this 44,100 times every second.")
    levels = 7
    for k in range(levels + 1):
        y = -1 + 2 * k / levels
        plot.line(f"q{k}", 0, y, 4 * math.pi, y, "lane")
    for i, (t, y) in enumerate(points):
        near = round((y + 1) / 2 * levels) / levels * 2 - 1
        plot.dot(f"d{i}", t, near, tone="done", r=4)
        b.remove(f"l{i}")
    b.step("Rounding", "Every height is rounded to the nearest level. With 3 bits there are 8 levels, a CD has 65,536.")
    steps = []
    for (t, y), (t2, _) in zip(points, points[1:], strict=False):
        near = round((y + 1) / 2 * levels) / levels * 2 - 1
        steps += [plot.at(t, near), plot.at(t2, near)]
    b.path("s", steps, "warn")
    b.step("What is stored", "Now it is a row of numbers. When it is played, the steps are smoothed again.")
    b.step("How often is enough?", "One has to measure at least twice as fast as the fastest wave in it. Otherwise, wrong tones appear.")


@method("PWM", r"pwm|pulse[- ]width modulation|duty cycle|dimming (?:an? )?leds?")
def pwm(b: Board, ask: Ask) -> None:
    plot = Plot(b, (0, 4), (0, 1.25), ticks=(False, False), h=170, w=520, names=("time", ""))
    b.step("On and off", "A digital pin can only be on or off. How can it still make a lamp half as bright?")
    for share in (25, 50, 90):
        points = []
        for k in range(4):
            points += [plot.at(k, 0), plot.at(k, 1), plot.at(k + share / 100, 1), plot.at(k + share / 100, 0)]
        b.path("p", [*points, plot.at(4, 0)], "active")
        plot.line("m", 0, share / 100, 4, share / 100, "done", dash=True)
        b.icon("lamp", 670, 120, "bulb", 40 + share * 0.5, "active" if share > 40 else "")
        b.text("t", 670, 186, f"{share} %", "accent", 17)
        b.step(f"{share} % on", f"It is on for {share} % of the time, thousands of times every second. The eye only sees the average.")
    b.step("What it is good for", "Motors, fans and lamps are controlled like this, because it wastes hardly any energy.")


@method("Heating water", r"(?:heating curve|phase (?:changes?|transitions?|diagram)|latent heat|boiling (?:of )?water|melting (?:of )?ice|heating (?:of )?(?:water|ice))(?: of (?:water|ice))?|change of state")
def heating(b: Board, ask: Ask) -> None:
    plot = Plot(b, (0, 100), (-30, 130), names=("heat added", "°C"), ticks=(False, True), h=240)
    points = [(0, -20), (6, 0), (22, 0), (44, 100), (92, 100), (100, 120)]
    b.step("Ice from the freezer", "We heat ice of −20 °C with always the same flame. How warm does it get?")
    for k, (title, say) in enumerate((("The ice gets warmer", "Up to 0 °C the ice only gets warmer."), ("It melts", "Now the heat is needed to melt it. As long as there is ice, it stays at 0 °C."), ("The water gets warm", "All the ice is gone. The water gets warmer, up to 100 °C."), ("It boils", "It turns into steam. This needs a lot of heat, and it stays at 100 °C all the time."), ("Hot steam", "Only when all water is gone, the steam gets hotter than 100 °C."))):
        (x1, y1), (x2, y2) = points[k], points[k + 1]
        plot.line(f"l{k}", x1, y1, x2, y2, "warn" if y1 == y2 else "active")
        plot.dot("p", x2, y2, f"{y2} °C")
        b.step(title, say)
        b.tone("accent", f"l{k}")
    b.result({"Melting 1 kg": "334 kJ", "Boiling 1 kg": "2,257 kJ"})
    b.step("Hidden heat", "On the flat parts, heat goes in, but nothing gets warmer. It breaks the bonds between the molecules.")


@method("Gas laws", r"(?:boyle'?s?|charles'?s?|gay[- ]lussac'?s?|ideal gas|combined gas)(?: laws?| equation)*|gas laws?|pressure and volume|pv ?= ?nrt")
def gas(b: Board, ask: Ask) -> None:
    plot = Plot(b, (0, 10), (0, 10), names=("volume", "pressure"), ticks=(False, False), x=440, w=270, h=220)
    dots = random.Random(4)
    spots = [(dots.uniform(0.08, 0.92), dots.uniform(0.08, 0.92)) for _ in range(16)]

    def box(volume: float) -> None:
        high = 220 * volume / 8
        top = 250 - high
        b.box("pot", 90, top, 210, high, "", "head")
        b.box("lid", 84, top - 14, 222, 12, "", "active")
        for i, (x, y) in enumerate(spots):
            b.dot(f"g{i}", 90 + x * 210, top + max(8, min(high - 8, y * high)), "", "accent", 5)
        plot.dot("p", volume, 16 / volume)

    box(8)
    b.step("Gas in a pot", "The small balls of a gas fly around and hit the walls. All these hits together are the pressure.")
    plot.curve("c", lambda v: 16 / v, "active", 4, 8)
    box(4)
    b.step("Half the room", "We push the lid down. In half the room, they hit the walls twice as often: twice the pressure.")
    plot.curve("c", lambda v: 16 / v, "active", 2, 8)
    box(2)
    b.step("Half of it again", "The pressure doubles once more. Volume times pressure is always the same. That is Boyle's law.")
    plot.curve("h", lambda v: 22 / v, "bad", 2.4, 9.8)
    for i in range(16):
        b.look(f"g{i}", tone="bad")
    b.step("Now heat it", "Hot balls fly faster and hit harder. At the same volume, the pressure is higher.")
    b.result({"All in one": "p · V = n · R · T"})
    b.step("One formula", "Pressure times volume depends on how much gas there is, and how warm it is. A bicycle pump gets warm like this.")
