"""Dynamic programming and other methods that fill a table."""

from __future__ import annotations

from harnass.engine.animation_board import WIDTH, Board, Row, Table, listed
from harnass.engine.animation_methods.base import Ask, method


@method("Knapsack problem", r"(?:0[-/]1 |fractional |01 )?knapsack(?: problem| algorithm| dp| dynamic programming)*")
def knapsack(b: Board, ask: Ask) -> None:
    weights = [int(w) for w in ask.numbers([1, 3, 4, 5], name="weights?|wt", most=6, least=2, low=1, high=20)]
    values = [int(v) for v in ask.numbers([1, 4, 5, 7], name="values?|profits?|prices?|val", most=6, least=2, low=0, high=999)]
    if len(weights) != len(values):
        weights, values = [1, 3, 4, 5], [1, 4, 5, 7]
    room = int(ask.number("capacity|w|bag|room", 7, 2, 14))
    n = len(weights)
    table = Table(b, "t", n + 1, room + 1, y=30, h=36, head=range(room + 1), side=["no item", *(f"{w} kg, {v} ₹" for w, v in zip(weights, values, strict=True))], corner="room →")
    best = [[0] * (room + 1) for _ in range(n + 1)]
    for c in range(room + 1):
        table.set(0, c, 0)
    b.step("What to pack?", f"The bag can carry {room} kg. Which things together are worth the most? Each one is there only once.")
    for i, (w, v) in enumerate(zip(weights, values, strict=True), 1):
        took = []
        for c in range(room + 1):
            best[i][c] = max(best[i - 1][c], best[i - 1][c - w] + v if c >= w else 0)
            table.set(i, c, best[i][c])
            if best[i][c] > best[i - 1][c]:
                took.append(c)
        table.look(*((i, c) for c in took))
        if took:
            c = took[-1]
            table.look((i - 1, c - w), (i - 1, c), tone="soft")
            say = f"With room for {c} kg: leave it, {best[i - 1][c]}, or take it, {v} + {best[i - 1][c - w]} = {best[i][c]}. The better one counts."
        else:
            say = "It never makes the bag worth more, so nothing changes."
        b.step(f"The thing with {w} kg", say)
    c, packed = room, []
    for i in range(n, 0, -1):
        if best[i][c] != best[i - 1][c]:
            packed.append(i - 1)
            table.look((i, c), tone="done")
            c -= weights[i - 1]
    b.step("Read it backwards", f"Go up from the last cell. Where the number changes, the thing was packed: {listed(f'{weights[i]} kg' for i in reversed(packed))}.")
    b.result({"Best value": best[n][room], "Weight": f"{sum(weights[i] for i in packed)} of {room} kg", "Time": "O(n · room)"})
    b.step("The best bag", f"The things are worth {best[n][room]} together. Every cell was calculated once, instead of trying all combinations.")


@method("Longest common subsequence", r"longest common sub ?sequences?|lcs(?: problem| dp)?", "words")
def lcs(b: Board, ask: Ask) -> None:
    first, second = (w.upper() for w in ask.pair("STONE", "LONGEST"))
    table, best = _letters(b, first, second)
    for r in range(len(first) + 1):
        for c in range(len(second) + 1):
            best[r][c] = 0
    _border(table, best, first, second)
    b.step("What do they share?", f"Which letters are in {first} and in {second}, in the same order? Letters in between may be left out.")
    for r, x in enumerate(first, 1):
        same = []
        for c, y in enumerate(second, 1):
            best[r][c] = best[r - 1][c - 1] + 1 if x == y else max(best[r - 1][c], best[r][c - 1])
            table.set(r, c, best[r][c])
            if x == y:
                same.append(c)
        table.look(*((r, c) for c in same))
        b.step(f"The letter {x}", (f"{x} is in both words. There the number is one more than on the upper left." if same else f"{x} is not in {second}, so the bigger number from above or from the left is copied."))
    r, c, found = len(first), len(second), []
    while r and c:
        if first[r - 1] == second[c - 1]:
            found.append(first[r - 1])
            table.look((r, c), tone="done")
            r, c = r - 1, c - 1
        elif best[r - 1][c] >= best[r][c - 1]:
            table.look((r, c), tone="soft")
            r -= 1
        else:
            table.look((r, c), tone="soft")
            c -= 1
    word = "".join(reversed(found)) or "nothing"
    b.step("Go back", f"From the last cell we walk back. Each green cell gives one letter: {word}.")
    b.result({"Longest": word, "Length": best[-1][-1], "Time": "O(n · m)"})
    b.step("Good for comparing", "Programs that show the difference between two files work like this, and so does the comparison of DNA.")


def _letters(b: Board, first: str, second: str) -> tuple[Table, list[list[int]]]:
    high = min(36, 270 / (len(first) + 2))
    table = Table(b, "t", len(first) + 1, len(second) + 1, y=24, w=min(56, 620 / (len(second) + 2)), h=high, head=["", *second], side=["", *first], side_w=44)
    return table, [[0] * (len(second) + 1) for _ in range(len(first) + 1)]


def _border(table: Table, best: list[list[int]], first: str, second: str) -> None:
    for r in range(len(first) + 1):
        table.set(r, 0, best[r][0])
    for c in range(len(second) + 1):
        table.set(0, c, best[0][c])


@method("Edit distance", r"edit distance|levenshtein(?: distance)?|minimum edit distance|spell(?:ing)? check\w*", "words")
def edit_distance(b: Board, ask: Ask) -> None:
    first, second = (w.upper() for w in ask.pair("KITTEN", "SITTING"))
    table, best = _letters(b, first, second)
    for r in range(len(first) + 1):
        best[r][0] = r
    best[0] = list(range(len(second) + 1))
    _border(table, best, first, second)
    b.step("How different are they?", f"How many letters must be changed, added or deleted to turn {first} into {second}?")
    for r, x in enumerate(first, 1):
        same = []
        for c, y in enumerate(second, 1):
            best[r][c] = min(best[r - 1][c] + 1, best[r][c - 1] + 1, best[r - 1][c - 1] + (x != y))
            table.set(r, c, best[r][c])
            if x == y:
                same.append(c)
        table.look(*((r, c) for c in same))
        b.step(f"The letter {x}", f"Where {x} meets {x}, nothing has to be done, and the number from the upper left is taken over." if same else f"No letter of {second} is {x}. So it costs one more than the smallest neighbour.")
    r, c, did = len(first), len(second), []
    while r or c:
        table.look((r, c), tone="done")
        if r and c and best[r][c] == best[r - 1][c - 1] + (first[r - 1] != second[c - 1]):
            if first[r - 1] != second[c - 1]:
                did.append(f"{first[r - 1]} → {second[c - 1]}")
            r, c = r - 1, c - 1
        elif c and best[r][c] == best[r][c - 1] + 1:
            did.append(f"add {second[c - 1]}")
            c -= 1
        else:
            did.append(f"delete {first[r - 1]}")
            r -= 1
    b.step("The changes", f"The way back shows what to do: {listed(reversed(did))}.")
    b.result({"Distance": best[-1][-1], "Time": "O(n · m)", "Used for": "spelling, DNA"})
    b.step("How far apart", f"{best[-1][-1]} changes turn {first} into {second}. Spelling programs suggest the words with the smallest distance.")


@method("Coin change", r"coin[- ]?change(?: problem| dp)?|(?:minimum|fewest) (?:number of )?coins")
def coin_change(b: Board, ask: Ask) -> None:
    coins = sorted({int(c) for c in ask.numbers([1, 3, 4], name="coins?|denominations?", most=5, least=2, low=1, high=20)})
    amount = int(ask.number("amount|make|sum|total|for|target", 6, 3, 14))
    if 1 not in coins:
        coins = [1, *coins]
    for i, coin in enumerate(coins):
        b.dot(f"coin{i}", WIDTH / 2 + (i - (len(coins) - 1) / 2) * 60, 42, coin, "warn")
    row = Row(b, "a", ["0"], 110, places=amount + 1)
    b.step("As few coins as possible", f"We have coins of {listed(coins)}. How few coins make {amount}? For 0 we need no coin.")
    best, used = [0], [0]
    for value in range(1, amount + 1):
        ways = [(best[value - coin] + 1, -coin) for coin in coins if coin <= value]
        fewest, coin = min(ways)
        best.append(fewest)
        used.append(-coin)
        row.add(str(fewest))
        row.look(value)
        row.look(value + coin, tone="soft")
        b.look(f"coin{coins.index(-coin)}")
        b.step(f"Make {value}", f"Take the coin {-coin}. Then {value + coin} is left, and that needs {best[value + coin]}. Together {fewest}.")
    left, taken = amount, []
    while left:
        taken.append(used[left])
        row.tone("done", left)
        left -= used[left]
    row.tone("done", 0)
    greedy, rest = [], amount
    for coin in reversed(coins):
        while rest >= coin:
            greedy.append(coin)
            rest -= coin
    b.result({"Fewest coins": len(taken), "Coins": " + ".join(map(str, taken)), "Time": "O(amount · coins)"})
    more = f" Always taking the biggest coin would need {len(greedy)}: {' + '.join(map(str, greedy))}." if len(greedy) > len(taken) else ""
    b.step("The answer", f"{amount} = {' + '.join(map(str, taken))}.{more}")


@method("Longest increasing subsequence", r"longest increasing sub ?sequences?|lis(?: problem| dp)?")
def lis(b: Board, ask: Ask) -> None:
    values = ask.numbers([3, 1, 8, 2, 5, 9, 4], most=10)
    row = Row(b, "a", values, 40)
    long = Row(b, "l", [], 150, places=len(values), size=row.size, numbers=False)
    b.text("t", 14, 178, "length", "soft", 12, "left")
    b.step("Always growing", "Which numbers can we pick, from left to right, so that they get bigger and bigger? As many as possible.")
    best, back = [], []
    for i, value in enumerate(values):
        before = [(best[k], -k) for k in range(i) if values[k] < value]
        length, k = max(before, default=(0, 1))
        best.append(length + 1)
        back.append(-k)
        long.add(length + 1)
        row.look(i)
        long.look(i)
        if before:
            row.look(-k, tone="soft")
        b.step(f"Up to {value}", f"{value} can follow {values[-k]}. That makes {length + 1} in a row." if before else f"No smaller number stands before {value}, so it begins a new row.")
    i, way = best.index(max(best)), []
    while i >= 0:
        way.append(i)
        i = back[i]
    row.tone("done", *way)
    b.result({"Longest": listed(values[i] for i in reversed(way)), "Length": max(best), "Time": "O(n²)"})
    b.step("The longest one", f"{listed(values[i] for i in reversed(way))}: {max(best)} numbers that always grow.")


@method("Activity selection", r"activity selection(?: problem)?|interval scheduling|(?:meeting|class) rooms? (?:problem|scheduling)|greedy algorithms?")
def activities(b: Board, ask: Ask) -> None:
    starts = ask.numbers([1, 3, 0, 5, 8, 5, 9], name="starts?|start times?", most=9, low=0, high=24)
    ends = ask.numbers([4, 5, 6, 7, 9, 10, 12], name="ends?|finish(?: times?)?|end times?", most=9, low=1, high=24)
    if len(starts) != len(ends) or any(s >= e for s, e in zip(starts, ends, strict=True)):
        starts, ends = [1, 3, 0, 5, 8, 5, 9], [4, 5, 6, 7, 9, 10, 12]
    todo = sorted(zip(starts, ends, strict=True), key=lambda t: t[1])
    unit, left = 640 / max(ends), 70
    for hour in range(0, int(max(ends)) + 1, 1 if max(ends) < 14 else 2):
        b.text(f"h{hour}", left + hour * unit, 24, hour, "faint", 12)
        b.line(f"g{hour}", left + hour * unit, 32, left + hour * unit, 38 + len(todo) * 32, tone="lane")
    for i, (start, end) in enumerate(todo):
        b.box(f"a{i}", left + start * unit, 40 + i * 32, (end - start) * unit, 26, f"{start} – {end}")
    b.step("One room, many meetings", "How many meetings fit into one room? They are sorted by the time when they end.")
    free, took = 0, 0
    for i, (start, end) in enumerate(todo):
        b.look(f"a{i}")
        if start >= free:
            b.tone("done", f"a{i}")
            took += 1
            b.step(f"Take {start} – {end}", f"The room is free from {free} on, so this one fits. Now it is free again from {end}.")
            free = end
        else:
            b.look(f"a{i}", tone="bad")
            b.step(f"Not {start} – {end}", f"It begins at {start}, but the room is taken until {free}.")
            b.tone("faint", f"a{i}")
    b.result({"Meetings": took, "Time": "O(n log n)"})
    b.step("Greedy, and right", "Always take the one that ends first. It leaves the most time for the others. Such a simple rule is called greedy.")


@method("Pascal's triangle", r"pascal'?s triangle|binomial (?:coefficients?|theorem|expansion)")
def pascal(b: Board, ask: Ask) -> None:
    n = int(ask.number("n|rows?|power|up to", 6, 3, 8))
    size = min(66, 700 / (n + 1))
    rows = [[1]]
    for _ in range(n):
        rows.append([a + c for a, c in zip([0, *rows[-1]], [*rows[-1], 0], strict=True)])
    for r, values in enumerate(rows):
        for c, value in enumerate(values):
            b.box(f"p{r},{c}", WIDTH / 2 + (c - (r + 1) / 2) * size, 20 + r * 36, size - 4, 32, value)
        b.look(*(f"p{r},{c}" for c in range(len(values))), tone="soft")
        if r > 1:
            c = len(values) // 2
            b.look(f"p{r},{c}", f"p{r - 1},{c - 1}", f"p{r - 1},{c}")
            b.step(f"Row {r}", f"Every number is the sum of the two above it: {rows[r - 1][c - 1]} + {rows[r - 1][c]} = {values[c]}.")
        elif not r:
            b.step("Start with 1", "At the top there is a 1. The edges are always 1.")
    b.look(*(f"p3,{c}" for c in range(4)), tone="done")
    b.step("What it is good for", "Row 3 gives (a + b)³ = a³ + 3a²b + 3ab² + b³. And each number says in how many ways you can choose.")
