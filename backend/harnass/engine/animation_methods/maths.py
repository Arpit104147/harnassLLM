"""Calculations, step by step, as on paper."""

from __future__ import annotations

import math
import re
from fractions import Fraction
from itertools import combinations, permutations

from harnass.engine.animation_board import WIDTH, Board, Paper, Plot, Row, Table, listed, number
from harnass.engine.animation_methods.base import Ask, method


def _frac(value: Fraction) -> str:
    return str(value).replace("-", "−")


@method("Euclid's algorithm (GCD)", r"euclid(?:ean|'?s)?(?: algorithm)?(?: for)?(?: gcd| hcf)?|gcd|hcf|greatest common (?:divisor|factor)|highest common factor", "divide")
def gcd(b: Board, ask: Ask) -> None:
    x, y = (abs(int(v)) or 1 for v in (ask.numbers([48, 18], least=2, most=2, low=1, high=999999)))
    a, c = max(x, y), min(x, y)
    paper = Paper(b)
    b.big(f"{a}  and  {c}")
    b.step("Divide again and again", f"What is the biggest number that divides both {a} and {c}? We divide, and go on with the rest.")
    big, small, rounds = a, c, 0
    while small:
        rest = big % small
        paper.write(f"{big} = {big // small} · {small} + {rest}", f"{big} : {small}", f"{small} fits into {big} {big // small} time{'s' if big // small != 1 else ''}, and {rest} is left." + (" Nothing is left, so we are done." if not rest else ""))
        big, small, rounds = small, rest, rounds + 1
    b.look(f"line{rounds - 1}", tone="done")
    b.result({"GCD": big, "LCM": a * c // big, "Divisions": rounds})
    b.step("The answer", f"The last number we divided by is the answer: {big}. Trying all numbers would take much longer.")


@method("Prime factorization", r"prime factor(?:i[sz]ation|s|ing)?(?: of)?|factor tree|lcm|least common multiple|lowest common multiple", "divide")
def prime_factors(b: Board, ask: Ask) -> None:
    given = [int(n) for n in re.findall(r"\b\d{1,6}\b", ask.text) if int(n) > 3]
    start = given[0] if given else 360
    x, y, value, factors = 200.0, 40.0, start, []
    b.dot("n0", x + 120, y, value, "soft", 24)
    b.step("Take it apart", f"Which prime numbers make {start} when they are multiplied? We always try the smallest one first.")
    k, tried = 0, 2
    while value > 1 and k < 9:
        while value % tried:
            tried += 1 if tried * tried <= value else value - tried
        factors.append(tried)
        value //= tried
        px, py = x + 120 + k * 44, y + k * 46
        k += 1
        b.dot(f"p{k}", px - 62, py + 46, tried, "done", 20)
        b.line(f"a{k}", px - 16, py + 18, px - 48, py + 32)
        if value > 1:
            b.dot(f"n{k}", px + 44, py + 46, value, "", 24)
            b.line(f"c{k}", px + 16, py + 18, px + 30, py + 28)
        b.step(f"{value * tried} : {tried} = {value}", f"{tried} is prime and divides {value * tried}." + (f" {value} is left." if value > 1 else " Now 1 is left, and we are done."))
    parts = [f"{p}" + (f"^{factors.count(p)}" if factors.count(p) > 1 else "") for p in sorted(set(factors))]
    b.result({str(start): " · ".join(parts), "Prime factors": len(factors)})
    b.step("The result", f"{start} = {' · '.join(map(str, factors))}. Every number has exactly one such row of primes.")


@method("Sieve of Eratosthenes", r"sieve(?: of eratosthenes)?|prime (?:number )?sieve|prime numbers?(?: up to| under| till| finding)?|finding primes")
def sieve(b: Board, ask: Ask) -> None:
    top = int(ask.number("to|till|under|below|n|until", 50, 10, 60))
    size = 56
    left = (WIDTH - 10 * (size + 6)) / 2

    def cell(n: int, tone: str = "") -> None:
        r, c = divmod(n - 1, 10)
        b.box(f"c{n}", left + c * (size + 6), 18 + r * 42, size, 36, n, tone)

    for n in range(1, top + 1):
        cell(n, "faint" if n == 1 else "")
    b.step("All numbers", f"Which numbers up to {top} are prime? We cross out everything that can be divided. 1 does not count.")
    out = {1}
    n = 2
    while n * n <= top:
        if n not in out:
            gone = [k for k in range(n * n, top + 1, n) if k not in out]
            b.tone("done", f"c{n}")
            b.look(*(f"c{k}" for k in gone), tone="bad")
            b.step(f"{n} is prime", f"{n} stays. All its multiples go: {listed(gone[:4])}{' and so on' if len(gone) > 4 else ''}." if gone else f"{n} stays. Its multiples are gone already.")
            b.tone("faint", *(f"c{k}" for k in gone))
            out |= set(gone)
        n += 1
    primes = [k for k in range(2, top + 1) if k not in out]
    b.tone("done", *(f"c{k}" for k in primes))
    b.result({"Primes": len(primes), "Time": "O(n log log n)"})
    b.step("What is left", f"After {n - 1} we can stop, because {n} · {n} is more than {top}. All that is left is prime.")


@method("Long multiplication", r"(?:long|column|manual) multiplication|multiply(?:ing)? (?:two )?(?:large |big |2 digit |two digit )?numbers|multiply \d+ (?:by|and|with|x|\*) \d+|\d{2,} ?(?:x|×|\*|times) ?\d+|\d ?(?:×|\*|times) ?\d+")
def multiplication(b: Board, ask: Ask) -> None:
    found = re.search(r"\b(\d{1,5}) ?(?:x|×|\*|times|by|and|with) ?(\d{1,4})\b", ask.text)
    x, y = (int(found[1]), int(found[2])) if found else (47, 36)
    x, y = max(x, y), max(1, min(x, y))
    paper = Paper(b, w=600)
    paper.write(f"{x} · {y}", "Cut one number apart", f"{y} is {' + '.join(str(int(d) * 10**i) for i, d in reversed(list(enumerate(reversed(str(y))))) if d != '0')}. We multiply with each part.")
    parts = []
    for i, d in enumerate(reversed(str(y))):
        if d == "0":
            continue
        part = x * int(d) * 10**i
        parts.append(part)
        paper.write(f"{x} · {int(d) * 10**i} = {part}", f"Times {int(d) * 10**i}", f"{x} · {d} = {x * int(d)}" + (f", and {i} zero{'s' if i > 1 else ''} behind it." if i else "."))
    if len(parts) > 1:
        paper.write(f"{' + '.join(map(str, parts))} = {x * y}", "Add the parts", f"All parts together make {x * y}.", "done")
    b.result({"Result": f"{x} · {y} = {x * y}"})
    b.step("Done", f"{x} · {y} = {x * y}. About {round(x, -1)} · {round(y, -1)} = {round(x, -1) * round(y, -1)}, so it can be right.")


@method("Long division", r"long division|divide \d+ by \d+|\d+ ?(?:÷|divided by) ?\d+|division (?:step by step|method)")
def division(b: Board, ask: Ask) -> None:
    found = re.search(r"\b(\d{1,7}) ?(?:÷|/|by|divided by) ?(\d{1,3})\b", ask.text)
    x, y = (int(found[1]), int(found[2])) if found and int(found[2]) else (952, 7)
    digits = str(x)
    row = Row(b, "x", list(digits), 24, size=46, numbers=False)
    out = Row(b, "q", [""] * len(digits), 100, size=46, numbers=False)
    b.text("tx", row.left - 16, 54, f"{x} : {y}", "soft", 15, "right")
    b.text("tq", row.left - 16, 130, "result", "soft", 15, "right")
    b.step("Digit by digit", f"How often does {y} fit into {x}? We go through the digits from the left.")
    rest, said = 0, ""
    for i, d in enumerate(digits):
        now = rest * 10 + int(d)
        q, new = divmod(now, y)
        said += str(q)
        out.set(i, str(q) if said.strip("0") or i == len(digits) - 1 else "", "done")
        row.look(i)
        b.text("calc", WIDTH / 2, 190, f"{now} : {y} = {q}, rest {new}", "accent", 18)
        b.step(f"Take down {d}", f"With the rest from before, that is {now}. {y} fits {q} time{'s' if q != 1 else ''}, and {new} is left.")
        rest = new
    b.result({"Result": x // y, "Rest": rest, "As a decimal": number(round(x / y, 4))})
    b.step("Check it", f"{x // y} · {y}{f' + {rest}' if rest else ''} = {x}. Right!")


@method("Adding fractions", r"(?:add(?:ing|ition of)?|sum of) (?:two )?(?:unlike )?fractions?|fractions?(?: addition)?|\d+/\d+ ?(?:\+|plus|and) ?\d+/\d+")
def fractions(b: Board, ask: Ask) -> None:
    found = re.findall(r"\b(\d{1,2})/(\d{1,2})\b", ask.text)
    (a, x), (c, y) = [(int(n), int(d)) for n, d in found[:2]] if len(found) > 1 and all(int(d) for _, d in found[:2]) else [(1, 2), (1, 3)]
    common = math.lcm(x, y)

    def bar(key: str, row: int, count: int, of: int, tone: str) -> None:
        b.remove(f"{key}*")
        w = 420 / of
        for i in range(of * max(1, math.ceil(count / of))):
            b.box(f"{key}{i}", 190 + i % of * w, 24 + row * 62 + i // of * 34, w, 32, "", tone if i < count else "")
        b.text(f"{key}t", 176, 46 + row * 62, f"{count}/{of}", "", 17, "right")

    bar("a", 0, a, x, "soft")
    bar("c", 1, c, y, "warn")
    b.step("Pieces of different size", f"{a}/{x} and {c}/{y}: the pieces are not equally big, so we cannot simply count them.")
    bar("a", 0, a * common // x, common, "soft")
    bar("c", 1, c * common // y, common, "warn")
    b.step("Cut them smaller", f"{common} can be divided by {x} and by {y}. So we cut both into {common} parts. The amount stays the same.")
    total = Fraction(a, x) + Fraction(c, y)
    count = a * common // x + c * common // y
    bar("s", 2, count, common, "done")
    b.step("Now count", f"{a * common // x} + {c * common // y} = {count} pieces, so it is {count}/{common}.")
    b.result({"Result": str(total), "As a decimal": number(round(float(total), 4))})
    b.step("The result", f"{a}/{x} + {c}/{y} = {count}/{common}" + (f" = {total}, because both can be divided by {count // total.numerator}." if str(total) != f"{count}/{common}" else ". It cannot be made simpler."))


@method("Percentages", r"percent(?:age)?s?(?: calculation)?|\d+ ?% of \d+")
def percentages(b: Board, ask: Ask) -> None:
    found = re.search(r"(\d{1,3}(?:\.\d+)?) ?(?:%|percent) (?:of|from) (\d+(?:\.\d+)?)", ask.text)
    share, whole = (float(found[1]), float(found[2])) if found and float(found[1]) <= 100 else (15.0, 240.0)
    size, left = 25, 60
    for i in range(100):
        b.box(f"c{i}", left + i % 10 * size, 20 + i // 10 * size, size - 2, size - 2, "")
    b.step("Of a hundred", "Percent means: of a hundred. So we think of the whole as 100 little squares.")
    b.text("l1", 370, 70, f"100 squares = {number(whole)}", "", 17, "left")
    b.text("l2", 370, 112, f"1 square = {number(whole)} : 100 = {number(whole / 100)}", "", 17, "left")
    b.look("c0", tone="active")
    b.step("One percent", f"All squares together are {number(whole)}. So one square is {number(whole / 100)}.")
    b.tone("done", *(f"c{i}" for i in range(round(share))))
    b.text("l3", 370, 154, f"{number(share)} squares = {number(share)} · {number(whole / 100)} = {number(share * whole / 100)}", "done", 17, "left")
    b.step(f"{number(share)} percent", f"{number(share)} squares make {number(share * whole / 100)}.")
    b.result({f"{number(share)} % of {number(whole)}": number(share * whole / 100), "The rest": number(whole - share * whole / 100)})
    b.step("The result", f"{number(share)} % of {number(whole)} is {number(share * whole / 100)}. A shorter way: {number(whole)} · {number(share / 100)}.")


def _matrices(ask: Ask) -> list[list[list[int]]]:
    found = []
    for rows in re.findall(r"\[\s*(\[[-\d,\s\[\]]+?\])\s*\]", ask.raw):
        matrix = [[int(n) for n in re.findall(r"-?\d+", row)] for row in re.findall(r"\[([^\[\]]+)\]", rows)]
        if matrix and len({len(r) for r in matrix}) == 1 and len(matrix) < 4 and len(matrix[0]) < 4:
            found.append(matrix)
    return found


@method("Matrix multiplication", r"(?:matrix|matrices) multiplications?|multipl(?:y|ying|ication of) (?:two )?(?:matrix|matrices)|matrix product|dot product")
def matrix_product(b: Board, ask: Ask) -> None:
    given = _matrices(ask)
    a, c = given[:2] if len(given) > 1 and len(given[0][0]) == len(given[1]) else ([[1, 2], [3, 4]], [[5, 6], [7, 8]])
    w = 50
    rows, inner, columns = len(a), len(c), len(c[0])
    total = (inner + columns + columns) * w + 110
    x = (WIDTH - total) / 2
    first = Table(b, "a", rows, inner, x=x, y=60, w=w, h=46)
    second = Table(b, "b", inner, columns, x=first.right + 44, y=60, w=w, h=46)
    out = Table(b, "r", rows, columns, x=second.right + 66, y=60, w=w, h=46)
    for r in range(rows):
        for k in range(inner):
            first.set(r, k, a[r][k])
    for k in range(inner):
        for col in range(columns):
            second.set(k, col, c[k][col])
    middle = 60 + max(rows, inner) * 23 + 6
    b.text("x", first.right + 22, middle, "·", "", 24)
    b.text("e", second.right + 33, middle, "=", "", 22)
    b.step("Row times column", "Every number of the result comes from one row on the left and one column on the right.")
    for r in range(rows):
        for col in range(columns):
            value = sum(a[r][k] * c[k][col] for k in range(inner))
            out.set(r, col, value)
            first.look(*((r, k) for k in range(inner)))
            second.look(*((k, col) for k in range(inner)))
            out.look((r, col), tone="done")
            said = " + ".join(f"{a[r][k]}·{c[k][col]}" for k in range(inner))
            b.text("calc", WIDTH / 2, 230, f"{said} = {value}", "accent", 18)
            b.step(f"Row {r + 1}, column {col + 1}", f"{said} = {value}.")
    b.remove("calc")
    b.result({"Size": f"{rows}×{inner} · {inner}×{columns} = {rows}×{columns}", "Multiplications": rows * inner * columns})
    b.step("The order matters", "The width of the first one must be the height of the second one. And A · B is usually not B · A.")


@method("Determinant", r"determinants?(?: of (?:a )?(?:\d ?[x×] ?\d )?matrix| \d ?[x×] ?\d)?|\d ?[x×] ?\d (?:matrix )?determinant|inverse (?:of )?(?:a )?matrix")
def determinant(b: Board, ask: Ask) -> None:
    given = _matrices(ask)
    m = given[0] if given and len(given[0]) == len(given[0][0]) and len(given[0]) in (2, 3) else [[2, 1, 3], [0, 4, 1], [5, 2, 1]] if ask.has(r"3 ?[x×] ?3") else [[3, 1], [4, 2]]
    n = len(m)
    table = Table(b, "m", n, n + (2 if n == 3 else 0), y=30, w=60, h=48)
    for r in range(n):
        for c in range(n):
            table.set(r, c, m[r][c])
    if n == 2:
        b.step("One number for a matrix", "The determinant says how much a matrix makes an area bigger. We multiply crosswise.")
        table.look((0, 0), (1, 1), tone="done")
        plus = m[0][0] * m[1][1]
        b.text("p", WIDTH / 2, 160, f"{m[0][0]} · {m[1][1]} = {plus}", "done", 18)
        b.step("From the upper left", f"{m[0][0]} · {m[1][1]} = {plus}.")
        table.look((0, 1), (1, 0), tone="bad")
        minus = m[0][1] * m[1][0]
        b.text("q", WIDTH / 2, 190, f"{m[0][1]} · {m[1][0]} = {minus}", "bad", 18)
        b.step("From the upper right", f"{m[0][1]} · {m[1][0]} = {minus}.")
        value = plus - minus
        b.step("Subtract", f"{plus} − {minus} = {value}.")
    else:
        b.step("Three times three", "The trick by Sarrus: write the first two columns once more on the right side.")
        for r in range(3):
            for c in range(2):
                table.set(r, 3 + c, m[r][c], "faint")
        b.step("Write them again", "Now we multiply along six diagonals.")
        value, said = 0, []
        for sign, tone in ((1, "done"), (-1, "bad")):
            products = []
            for k in range(3):
                cells = [(r, k + r if sign > 0 else k + 2 - r) for r in range(3)]
                table.look(*cells, tone=tone)
                product = math.prod(m[r][c % 3] for r, c in cells)
                products.append(product)
                b.step(f"{'Down' if sign > 0 else 'Up'} {k + 1}", f"{' · '.join(str(m[r][c % 3]) for r, c in cells)} = {product}. It is {'added' if sign > 0 else 'taken away'}.")
            value += sign * sum(products)
            said.append(" + ".join(map(str, products)))
        b.step("Put it together", f"({said[0]}) − ({said[1]}) = {value}.")
    b.result({"Determinant": value, "Can be inverted": "yes" if value else "no"})
    b.step("What it says", f"The determinant is {value}. " + ("It is not 0, so there is exactly one solution, and the matrix can be inverted." if value else "It is 0, so the matrix flattens everything and cannot be inverted."))


@method("Gaussian elimination", r"gauss(?:ian)?(?:[- ]jordan)?(?: elimination)?|(?:system|systems) of (?:linear )?equations?|simultaneous equations?|solv(?:e|ing) (?:two|three|2|3) equations")
def gauss(b: Board, ask: Ask) -> None:
    found = re.findall(r"([+-]?\s*\d*)\s*x\s*([+-]\s*\d*)\s*y\s*(?:([+-]\s*\d*)\s*z)?\s*=\s*(-?\d+)", ask.text)

    def factor(text: str) -> int:
        text = text.replace(" ", "")
        return int(text + "1") if text in ("", "+", "-") else int(text)

    rows = [[factor(v) for v in (x, y, *([z] if z else []))] + [int(r)] for x, y, z, r in found]
    if len(rows) not in (2, 3) or any(len(r) != len(rows) + 1 for r in rows):
        rows = [[2, 1, -1, 8], [-3, -1, 2, -11], [-2, 1, 2, -3]] if ask.has("three|3|xyz") else [[2, 1, 5], [1, -3, -8]]
    n = len(rows)
    m = [[Fraction(v) for v in row] for row in rows]
    names = "xyz"[:n]
    table = Table(b, "m", n, n + 1, y=26, w=84, h=42, head=[*names, "="], side=[f"({i + 1})" for i in range(n)], side_w=50)

    def show() -> None:
        for r in range(n):
            for c in range(n + 1):
                table.set(r, c, _frac(m[r][c]), "soft" if c == n else "")

    show()
    b.step("Only the numbers", "We write the equations as a table. The goal: one letter in each row, and zeros everywhere else.")
    for k in range(n):
        swap = next((r for r in range(k, n) if m[r][k]), None)
        if swap is None:
            b.step("No single answer", "A row became zero, so there is no solution, or there are endlessly many.")
            return
        if swap != k:
            m[k], m[swap] = m[swap], m[k]
            show()
            b.step("Swap rows", f"Row {k + 1} has a 0 here, so we swap it with row {swap + 1}.")
        if m[k][k] != 1:
            by = m[k][k]
            m[k] = [v / by for v in m[k]]
            show()
            table.look(*((k, c) for c in range(n + 1)))
            b.step(f"Row {k + 1} : {_frac(by)}", f"We divide the whole row, so that {names[k]} stands alone with a 1.")
        for r in range(n):
            if r == k or not m[r][k]:
                continue
            by = m[r][k]
            m[r] = [v - by * w for v, w in zip(m[r], m[k], strict=True)]
            show()
            table.look(*((r, c) for c in range(n + 1)))
            table.look(*((k, c) for c in range(n + 1)), tone="soft")
            b.step(f"Row {r + 1} {'−' if by > 0 else '+'} {_frac(abs(by))} · row {k + 1}", f"Now there is a 0 below {names[k]} in row {r + 1}.")
    said = [f"{name} = {_frac(m[i][n])}" for i, name in enumerate(names)]
    table.tone("done", *((i, n) for i in range(n)))
    b.result({name: _frac(m[i][n]) for i, name in enumerate(names)})
    first = " + ".join(f"{rows[0][i]}·({_frac(m[i][n])})" for i in range(n))
    b.step("The solution", f"{listed(said)}. Check it in the first equation: {first} = {rows[0][n]}.")


@method("Quadratic equation", r"quadratic(?: equations?| formula)?|solve [-\d ]*x(?:\^2|²|\*\*2)[^=]*= ?-?\d+|discriminant")
def quadratic(b: Board, ask: Ask) -> None:
    text = ask.text.replace("²", "^2").replace("**2", "^2").replace(" ", "").replace("−", "-")
    found = re.search(r"([+-]?\d*)x\^2(?:([+-]\d*)x)?([+-]\d+)?=(-?\d+)", text)

    def factor(value: str | None, one: int = 1) -> int:
        return one if value in ("", "+") else -one if value == "-" else int(value or 0)

    p, q, r = (factor(found[1]), factor(found[2]) if found[2] else 0, int(found[3] or 0) - int(found[4])) if found else (1, -5, 6)
    if not p:
        p, q, r = 1, -5, 6
    paper = Paper(b, x=205, w=390, down=44, size=17)

    def term(value: int, name: str, first: bool = False) -> str:
        if not value:
            return ""
        size = "" if abs(value) == 1 and name else abs(value)
        return (f"{'−' if value < 0 else ''}" if first else f" {'−' if value < 0 else '+'} ") + f"{size}{name}"

    paper.write(f"{term(p, 'x²', True)}{term(q, 'x')}{term(r, '')} = 0", "The equation", f"Here a = {p}, b = {q} and c = {r}. These three numbers are all we need.")
    d = q * q - 4 * p * r
    paper.write(f"b² − 4ac = {q * q} − ({4 * p * r}) = {d}", "Under the root", "It says how many solutions there are: two if it is positive, one if it is 0, and none if it is negative.")
    middle = -q / (2 * p)
    far = max(3.0, abs(d) ** 0.5 / (2 * abs(p)) * 1.8)

    def f(x: float) -> float:
        return p * x * x + q * x + r

    heights = [f(middle), f(middle + far), 0]
    room = (max(heights) - min(heights)) * 0.15 or 1
    plot = Plot(b, (min(middle - far, 0), max(middle + far, 0)), (min(heights) - room, max(heights) + room), x=450, y=30, w=270, h=190)
    plot.curve("f", f, "accent")
    if d < 0:
        b.step("No solution", "There is no root of a negative number. The curve never touches the line.")
        b.result({"Solutions": "none", "Discriminant": d})
        b.step("The picture", "A solution would be a place where the curve crosses the line. This one stays away from it.")
        return
    root = d**0.5
    paper.write(f"√{d} = {number(round(root, 3))}", "Take the root", f"The root of {d} is {number(round(root, 3))}.")
    roots = sorted({round((-q - root) / (2 * p), 3), round((-q + root) / (2 * p), 3)})
    paper.write(f"x = ({-q} ± {number(round(root, 3))}) : {2 * p}", "The formula", "x = (−b ± √(b² − 4ac)) : 2a. We put in the numbers.")
    for i, x in enumerate(roots):
        plot.dot(f"r{i}", x, 0, f"x = {number(x)}", "done", dx=(-24, 24)[i] if len(roots) > 1 else 0)
    paper.write("   or   ".join(f"x = {number(x)}" for x in roots), "The solution", f"The curve crosses the line at {listed(roots)}." if len(roots) > 1 else f"The curve touches the line once, at {number(roots[0])}.", "done")
    b.result({"Solutions": listed(roots), "Lowest point" if p > 0 else "Highest point": f"({number(round(middle, 2))}, {number(round(f(middle), 2))})"})
    b.step("Check it", f"Put in {number(roots[0])}: the result is {number(abs(round(f(roots[0]), 1)))}. Right!")


@method("Linear equation", r"linear equations?(?: in one variable)?|solve (?:for x|[-\d ]*x ?[+-] ?\d+ ?= ?-?\d+)")
def linear(b: Board, ask: Ask) -> None:
    found = re.search(r"(-?\d*)x([+-]\d+)=(-?\d+)", ask.text.replace(" ", "").replace("−", "-"))
    p, q, r = (int(found[1] + "1" if found[1] in ("", "-") else found[1]), int(found[2]), int(found[3])) if found else (3, 4, 19)
    p = p or 3
    paper = Paper(b)
    paper.write(f"{p}x {'+' if q > 0 else '−'} {abs(q)} = {r}", "Like a pair of scales", "Both sides are the same. If we do the same on both sides, that stays true.")
    paper.write(f"{p}x = {r} {'−' if q > 0 else '+'} {abs(q)}", f"{'Take away' if q > 0 else 'Add'} {abs(q)}", f"We {'take' if q > 0 else 'add'} {abs(q)} {'away from' if q > 0 else 'to'} both sides. Then {p}x stands alone.")
    paper.write(f"{p}x = {r - q}", "Calculate", f"{r} {'−' if q > 0 else '+'} {abs(q)} = {r - q}.")
    answer = Fraction(r - q, p)
    paper.write(f"x = {_frac(answer)}", f"Divide by {p}", f"{p} times x is {r - q}, so one x is {r - q} : {p}.", "done")
    b.result({"x": _frac(answer)})
    b.step("Check it", f"{p} · {_frac(answer)} {'+' if q > 0 else '−'} {abs(q)} = {r}. Right!")


@method("Pythagorean theorem", r"pythagor(?:as|ean)(?:'s)?(?: theorem| triples?)?|right[- ]angled? triangle|hypotenuse")
def pythagoras(b: Board, ask: Ask) -> None:
    p, q = (float(v) for v in ask.numbers([3, 4], least=2, most=2, low=1, high=99))
    c = math.hypot(p, q)
    unit = 88 / max(p, q)
    x, y, w, h = 330.0, 190.0, q * unit, p * unit
    corner, right, top = (x, y), (x + w, y), (x, y - h)
    b.path("t", [corner, right, top], "head", area=True)
    b.path("tl", [corner, right, top, corner])
    b.text("a", x - 10, y - h / 2 + 5, number(p), "", 14, "right")
    b.text("b", x + w / 2, y + 18, number(q))
    b.step("A right angle", f"In this triangle, two sides meet at a right angle: {number(p)} and {number(q)}. How long is the third one?")
    b.path("sa", [corner, top, (x - h, y - h), (x - h, y)], "soft", area=True)
    b.text("sat", x - h / 2, y - h / 2 + 5, f"{number(p)}² = {number(p * p)}", "", 14)
    b.remove("a")
    b.step("The first square", f"Over the side {number(p)} we draw a square. Its area is {number(p * p)}.")
    b.path("sb", [corner, right, (x + w, y + w), (x, y + w)], "warn", area=True)
    b.text("sbt", x + w / 2, y + w / 2 + 5, f"{number(q)}² = {number(q * q)}", "", 14)
    b.remove("b")
    b.step("The second square", f"The square over the side {number(q)} has the area {number(q * q)}.")
    b.path("sc", [right, top, (x + h, y - h - w), (x + w + h, y - w)], "done", area=True)
    b.text("sct", x + (w + h) / 2 + 4, y - (h + w) / 2 + 5, number(p * p + q * q), "", 14)
    b.step("The big square", f"The square over the long side is exactly as big as both others together: {number(p * p)} + {number(q * q)} = {number(p * p + q * q)}.")
    b.result({"a² + b² = c²": f"{number(p * p)} + {number(q * q)} = {number(p * p + q * q)}", "c": number(round(c, 3))})
    b.step("The long side", f"The root of {number(p * p + q * q)} is {number(round(c, 3))}. So the long side is {number(round(c, 3))}. It works in every triangle with a right angle.")


@method("Mean, median and mode", r"(?:mean|median|mode|averages?(?! speed| velocity| case| cost| time| temperature| person)|standard deviation|variance)(?:,? (?:and |& )?(?:mean|median|mode|average|standard deviation|variance|range))*")
def averages(b: Board, ask: Ask) -> None:
    values = ask.numbers([4, 8, 6, 5, 3, 8, 15], most=11, low=0)
    n = len(values)
    row = Row(b, "a", values, 40, bars=True, numbers=False)
    mean = sum(values) / n
    b.step("Three kinds of middle", f"These are {n} values. What is typical for them? There are three answers.")

    def level(name: str, value: float, tone: str) -> None:
        y = row.floor - 30 - (row.high - 30) * value / row.most
        b.line(f"l{name}", row.x(0) - 14, y, row.x(n - 1) + row.size + 14, y, tone=tone, dash=True)
        b.text(f"t{name}", row.x(n - 1) + row.size + 20, y + 5, f"{name} {number(round(value, 2))}", "accent", 13, "left")

    level("mean", mean, "accent")
    b.step("The mean", f"All added up and shared equally: {number(sum(values))} : {n} = {number(round(mean, 2))}.")
    order = sorted(range(n), key=lambda i: (row.values[i], i))
    row.values, row.cells = [row.values[i] for i in order], [row.cells[i] for i in order]
    for i in range(n):
        row._place(i)
    low, high = (n - 1) // 2, n // 2
    median = (row.values[low] + row.values[high]) / 2
    row.look(low, high, tone="done")
    b.step("The median", f"Put them in order and take the one in the middle: {number(median)}. Half are smaller, half are bigger.")
    counts = {v: row.values.count(v) for v in row.values}
    most = max(counts.values())
    modes = [v for v, k in counts.items() if k == most]
    if most > 1:
        row.look(*(i for i, v in enumerate(row.values) if v in modes))
    b.step("The mode", f"The one that comes most often: {listed(modes)}, {most} times." if most > 1 else "The one that comes most often. Here, every value is there only once.")
    spread = math.sqrt(sum((v - mean) ** 2 for v in values) / n)
    b.result({"Mean": round(mean, 2), "Median": median, "Mode": listed(modes) if most > 1 else "none", "Standard deviation": round(spread, 2)})
    b.step("Which one is best?", "One very big value pulls the mean up, but not the median. So for incomes, people use the median.")


@method("Two dice", r"(?:two|2|rolling|throwing) dice(?: probability| sum)?|dice probabilit(?:y|ies)|probability(?: distribution)?(?: of (?:two )?dice)?")
def dice(b: Board, ask: Ask) -> None:
    unit, floor, w = 30, 226, 50
    for total in range(2, 13):
        b.text(f"t{total}", 80 + (total - 2) * 60, floor + 20, total, "soft", 13)
    b.line("ax", 40, floor, 720, floor, tone="axis")
    b.step("Two dice", "What is the most likely sum of two dice? Each one shows 1 to 6, so there are 6 · 6 = 36 possible throws.")
    count = dict.fromkeys(range(2, 13), 0)
    for first in range(1, 7):
        for second in range(1, 7):
            total = first + second
            b.box(f"d{first}{second}", 80 + (total - 2) * 60 - w / 2, floor - (count[total] + 1) * unit, w, unit - 3, f"{first}+{second}", "soft", size=13)
            count[total] += 1
        b.look(*(f"d{first}{k}" for k in range(1, 7)))
        b.step(f"The first one shows {first}", f"Then the sums {first + 1} to {first + 6} are possible, each of them once more.")
    b.look(*(f"d{i}{7 - i}" for i in range(1, 7)), tone="done")
    b.result({"Sum 7": "6 of 36 = 16.7 %", "Sum 2 or 12": "1 of 36 each = 2.8 %"})
    b.step("Seven wins", "There are six ways to get a 7, but only one way to get a 2. So the sum 7 comes most often.")


@method("Permutations and combinations", r"permutations?(?:,? (?:and|&|vs|versus) combinations?)?|combinations?(?:,? (?:and|&|vs|versus) permutations?)?|n ?c ?r|n ?p ?r")
def choosing(b: Board, ask: Ask) -> None:
    n, k = 4, 2
    letters = "ABCD"
    for i, letter in enumerate(letters):
        b.dot(f"l{i}", WIDTH / 2 + (i - 1.5) * 66, 36, letter, "soft", 22)
    b.step("Two out of four", "Four people: A, B, C and D. In how many ways can we choose two of them?")
    pairs = list(permutations(letters, k))
    for idx, pair in enumerate(pairs):
        b.box(f"p{''.join(pair)}", 116 + idx % 6 * 90, 90 + idx // 6 * 46, 78, 38, "".join(pair))
    b.step("If the order counts", "First and second prize: AB is not the same as BA. There are 4 · 3 = 12 ways. These are permutations.")
    for x, y in combinations(letters, 2):
        b.look(f"p{x}{y}", f"p{y}{x}", tone="active" if (x, y) == ("A", "B") else "")
    b.step("But for a team …", "AB and BA are the same team. So every team is there twice.")
    for idx, (x, y) in enumerate(combinations(letters, 2)):
        b.remove(f"p{y}{x}")
        b.box(f"p{x}{y}", 116 + idx * 90, 112, 78, 38, x + y, "done")
    b.step("If the order does not count", "12 : 2 = 6 teams are left. These are combinations.")
    b.result({"Permutations": "n! : (n − k)! = 12", "Combinations": "n! : (k! · (n − k)!) = 6"})
    b.step("How to remember it", "Ask yourself: does the order matter? A code for a lock: yes. A team or a pizza: no.")


@method("Sets and Venn diagrams", r"(?:venn diagrams?|set theory|sets? (?:operations?|union|intersection)|union and intersection|intersection and union)(?: of sets?| in maths?)?")
def venn(b: Board, ask: Ask) -> None:
    first, second = {1, 2, 3, 4, 5}, {4, 5, 6, 7}
    b.path("a", [(300 + 130 * math.cos(math.radians(t)), 140 + 112 * math.sin(math.radians(t))) for t in range(0, 361, 6)], "accent")
    b.path("c", [(450 + 130 * math.cos(math.radians(t)), 140 + 112 * math.sin(math.radians(t))) for t in range(0, 361, 6)], "done")
    b.text("at", 200, 40, "A", "accent", 20)
    b.text("ct", 552, 40, "B", "done", 20)
    spots = {1: (225, 110), 2: (270, 160), 3: (235, 195), 4: (375, 110), 5: (375, 175), 6: (490, 110), 7: (510, 175)}
    for value, (x, y) in spots.items():
        b.dot(f"n{value}", x, y, value, r=17)
    names = {value: f"n{value}" for value in spots}
    b.step("Two groups", f"A has {listed(sorted(first))}. B has {listed(sorted(second))}. Some are in both.")
    for title, group, say in (
        ("Together: A ∪ B", first | second, "The union has everything that is in A or in B. Nothing is counted twice."),
        ("In both: A ∩ B", first & second, "The intersection has only what is in both."),
        ("Only in A: A − B", first - second, "The difference is A without what is in B."),
        ("Not in both: A △ B", first ^ second, "Everything that is in exactly one of them."),
    ):
        b.look(*(names[v] for v in group))
        b.text("res", WIDTH / 2, 290, "{ " + ", ".join(map(str, sorted(group))) + " }", "accent", 18, once=True)
        b.step(title, say)
    b.step("Where you meet it", "Search engines and databases use this: AND is the intersection, and OR is the union.")


@method("Sum of 1 to n", r"sum of (?:the )?(?:first \d+ |first n )?(?:natural|consecutive) numbers|gauss(?:'s)? (?:sum|trick)|arithmetic (?:series|progression)|sum (?:of|from) 1 to \w+")
def gauss_sum(b: Board, ask: Ask) -> None:
    n = int(ask.number("to|first|n", 10, 4, 12))
    n += n % 2
    size = min(56, 640 / n)
    for i in range(n):
        b.box(f"a{i}", WIDTH / 2 + (i - n / 2) * size, 60, size - 6, 44, i + 1, deep=True)
    b.step("A clever pupil", f"How much is 1 + 2 + 3 up to {n}? Adding one after the other takes long.")
    for i in range(n // 2):
        b.box(f"a{n - 1 - i}", WIDTH / 2 + (i - n / 4) * size * 1.6, 126, size - 6, 44, n - i, "warn", deep=True)
        b.box(f"a{i}", WIDTH / 2 + (i - n / 4) * size * 1.6, 60, size - 6, 44, i + 1, "soft", deep=True)
    b.step("Fold it", "We turn the second half around and put it below the first one.")
    for i in range(n // 2):
        b.text(f"s{i}", WIDTH / 2 + (i - n / 4) * size * 1.6 + size / 2 - 3, 200, n + 1, "done", 17)
    b.step("Every pair is the same", f"1 + {n} = {n + 1}, 2 + {n - 1} = {n + 1}. Each pair makes {n + 1}.")
    b.result({"Pairs": n // 2, "Sum": f"{n // 2} · {n + 1} = {n * (n + 1) // 2}", "In general": "n · (n + 1) : 2"})
    b.step("Multiply", f"{n // 2} pairs of {n + 1} make {n * (n + 1) // 2}. It works for 100 or a million just as fast.")
