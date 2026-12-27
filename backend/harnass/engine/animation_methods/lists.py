"""Stacks, queues, linked lists, hash tables, and what is built with them."""

from __future__ import annotations

import re

from harnass.engine.animation_board import WIDTH, Board, Row, listed
from harnass.engine.animation_methods.base import Ask, method


@method("Stack", r"stacks?(?! (?:vs\.?|and|or|versus) heap)(?! memory| overflow| frames?)(?: data structure| operations?| push(?: and pop)?)?|push and pop|lifo", "line")
def stack(b: Board, ask: Ask) -> None:
    values = (ask.numbers([], most=6) or [w.upper() for w in re.findall(r"\bpush ([a-z0-9]+)\b", ask.text)][:6] or ["A", "B", "C"])[:6]
    floor, x, w = 270, 310, 130
    b.line("l", x - 8, 50, x - 8, floor + 8)
    b.line("r", x + w + 8, 50, x + w + 8, floor + 8)
    b.line("f", x - 8, floor + 8, x + w + 8, floor + 8)
    inside: list[str] = []

    def top() -> None:
        b.remove("top")
        if inside:
            b.text("top", x + w + 26, floor - len(inside) * 40 + 25, "← top", "accent", 13, "left")

    def push(name: str, value: object) -> None:
        inside.append(name)
        b.box(name, x, floor - len(inside) * 40 + 4, w, 34, value)
        b.look(name)
        top()

    def pop() -> str:
        name = inside.pop()
        text = b.now[name]["text"]
        b.change(name, x=x + 250, y=60)
        b.look(name, tone="warn")
        b._once.add(name)
        top()
        return text

    b.step("Like a pile of plates", "A stack holds things one on top of the other. You can only reach the top one.")
    for i, value in enumerate(values):
        push(f"v{i}", value)
        b.step(f"Push {value}", f"{value} goes on the top." if i else f"{value} is the first one, so it lies at the bottom.")
    text = pop()
    b.step("Pop", f"Pop takes the top one away. That is {text}, the last one that came.")
    if inside:
        b.look(inside[-1], tone="soft")
        b.step("Peek", f"Now {b.now[inside[-1]]['text']} is on the top. To look at it without taking it is called peek.")
        text = pop()
        b.step("Pop again", f"{text} leaves next. The first one that came goes last.")
    b.result({"Comes out first": "the last one in (LIFO)", "Push and pop": "O(1)", "Used for": "undo, function calls"})
    b.step("Last in, first out", "Your browser uses a stack for its Back button, and programs use one for function calls.")


@method("Queue", r"(?<!priority )(?<!circular )(?<!message )queues?(?: data structure| operations?)?|enqueue(?: and dequeue)?|fifo(?! page)", "line")
def queue(b: Board, ask: Ask) -> None:
    values = (ask.numbers([], most=6) or ["A", "B", "C"])[:6]
    row = Row(b, "q", [], 110, places=max(5, len(values) + 1), size=70, numbers=False)
    b.box("pipe", row.x(0) - 12, 92, max(5, len(values) + 1) * 79 + 16, 80, "", "head")

    def ends() -> None:
        b.remove("q^*")
        if row.values:
            row.point("f", 0, "front", up=True, once=False)
            if len(row.values) > 1:
                row.point("b", len(row.values) - 1, "back", up=True, once=False)

    b.step("Like people at a counter", "A queue is a line. New ones join at the back, and the front one is served first.")
    for i, value in enumerate(values):
        row.add(value)
        row.look(i)
        ends()
        b.step(f"Enqueue {value}", f"{value} joins at the back." if i else f"{value} is alone, so it is the front and the back.")
    for turn in range(min(2, len(values) - 1)):
        value = row.values[0]
        row.take(0)
        b.box("out", 30, 24, 70, 40, value, "warn", once=True)
        ends()
        b.step("Dequeue", f"The front one leaves: {value} came first, so it goes first." if not turn else f"Next is {value}. Everybody waits their turn.")
    b.result({"Comes out first": "the first one in (FIFO)", "Enqueue and dequeue": "O(1)", "Used for": "printers, messages"})
    b.step("First in, first out", "Printers, web servers and the keyboard use queues, so that nobody is forgotten.")


@method("Circular queue", r"circular queues?|ring buffers?|circular buffers?")
def circular_queue(b: Board, ask: Ask) -> None:
    import math

    size, cx, cy = int(ask.number("size|capacity", 6, 4, 8)), 380, 170
    spots = [(cx + 112 * math.cos(math.radians(-90 + 360 * i / size)), cy + 112 * math.sin(math.radians(-90 + 360 * i / size))) for i in range(size)]
    for i, (x, y) in enumerate(spots):
        b.dot(f"s{i}", x, y, "", "", 27)
        b.text(f"i{i}", cx + (x - cx) * 1.42, cy + (y - cy) * 1.38 + 4, i, "faint", 12)
    front = count = 0

    def show(title: str, say: str) -> None:
        b.text("front", 130, 130, f"front = {front}", "accent", 15, once=True)
        b.text("rear", 130, 156, f"rear = {(front + count - 1) % size if count else '-'}", "accent", 15, once=True)
        b.text("count", 130, 182, f"{count} of {size} used", "soft", 13, once=True)
        b.step(title, say)

    show("A line that goes around", "The places form a ring. So a place that became free can be used again.")
    letters = "ABCDEFGHIJK"
    used = 0

    def put() -> str:
        nonlocal count, used
        at, letter = (front + count) % size, letters[used]
        b.dot(f"s{at}", *spots[at], letter, "soft", 27)
        b.look(f"s{at}")
        count, used = count + 1, used + 1
        return letter

    for _ in range(size - 1):
        letter = put()
        if used in (1, 2, size - 1):
            show(f"Put in {letter}", f"{letter} goes to the next free place" + ("." if used < size - 1 else ". Only one place is left."))
    for _ in range(2):
        letter = b.now[f"s{front}"]["text"]
        b.dot(f"s{front}", *spots[front], "", "", 27)
        b.look(f"s{front}", tone="bad")
        front, count = (front + 1) % size, count - 1
        show(f"Take out {letter}", f"{letter} leaves, and front moves on to place {front}. Nothing else has to move.")
    for _ in range(2):
        at = (front + count) % size
        letter = put()
        show(f"Put in {letter}", f"{letter} goes to place {at}" + (": rear has jumped from the end to the beginning." if at == 0 else "."))
    b.result({"Next place": f"(rear + 1) mod {size}", "Time": "O(1)"})
    show("No place is wasted", "Music players and network cards use rings like this for data that comes and goes all the time.")


@method("Linked list", r"(?:singly |single )?linked ?lists?(?: insert\w*| delet\w*| operations?)?", "list")
def linked_list(b: Board, ask: Ask) -> None:
    values = [str(v) for v in (ask.numbers([], most=5) or [3, 7, 12, 20])][:5]
    names = [f"n{i}" for i in range(len(values))]
    y, x0 = 90, (WIDTH - len(values) * 124 - 76) / 2

    def draw(order: list[str], text: dict[str, str]) -> None:
        for i, name in enumerate(order):
            x = x0 + i * 124
            b.box(name, x, y, 54, 42, text[name], "", deep=True)
            b.box(f"{name}p", x + 54, y, 22, 42, "•" if i < len(order) - 1 else "/")
            if i < len(order) - 1:
                b.line(f"{name}a", x + 78, y + 21, x + 121, y + 21, arrow=True)
            else:
                b.remove(f"{name}a")

    text = dict(zip(names, values, strict=True))
    order = list(names)
    b.pointer("head", x0 + 27, y - 12, "head")
    draw(order, text)
    b.step("A chain", "Every element knows only the next one. The last one points to nothing.")
    for i, name in enumerate(order[:3]):
        b.look(name)
        b.pointer("head", x0 + 27 + i * 124, y - 12, "here")
        b.step("Walk along", f"To reach the {['first', 'second', 'third'][i]} one, we follow the arrows from the beginning.", minor=i == 1)
    b.pointer("head", x0 + 27, y - 12, "head")
    new = "9" if "9" not in values else "10"
    at = 2 if len(order) > 2 else 1
    b.box("new", x0 + (at - 0.5) * 124, y + 92, 54, 42, new, "active", deep=True)
    b.box("newp", x0 + 54 + (at - 0.5) * 124, y + 92, 22, 42, "•", "active")
    b.step(f"Insert {new}", f"The new element {new} is made somewhere in memory. Nothing has to make room for it.")
    nx, ax = x0 + (at - 0.5) * 124, x0 + at * 124
    b.line("newa", nx + 78, y + 100, ax + 20, y + 46, tone="active", arrow=True)
    b.step("First the new arrow", f"First, {new} points to {text[order[at]]}. If we did it the other way round, the rest would be lost.")
    before = order[at - 1]
    b.line(f"{before}a", x0 + (at - 1) * 124 + 68, y + 44, nx + 10, y + 86, tone="active", arrow=True)
    b.step("Then the old arrow", f"Now {text[before]} points to {new}. Only two arrows have changed.")
    b.remove("new*")
    text["new"] = new
    order.insert(at, "new")
    draw(order, text)
    b.look("new", "newp", tone="done")
    b.step("Part of the chain", f"The list is now {listed(text[n] for n in order)}.")
    gone = order[1]
    b.look(gone, f"{gone}p", tone="bad")
    b.path("jump", [(x0 + 66, y - 2), (x0 + 66, y - 26), (x0 + 275, y - 26), (x0 + 275, y - 8)], "accent", once=True)
    b.remove(f"{order[0]}a")
    b.step(f"Delete {text[gone]}", f"The arrow of {text[order[0]]} jumps over {text[gone]}. Now nobody points to it, and it can go.")
    b.remove(gone, f"{gone}p", f"{gone}a")
    order.remove(gone)
    draw(order, text)
    b.result({"Insert or delete": "O(1) at a known place", "Find the n-th": "O(n)", "Memory": "in pieces"})
    b.step("Good and bad", "Inserting is cheap because nothing moves. But to find an element, you always have to start at the head.")


@method("Reverse a linked list", r"revers(?:e|al|ing)(?: of)?(?: an?| the)? (?:singly )?linked ?list|linked ?list revers\w+")
def reverse_list(b: Board, ask: Ask) -> None:
    values = (ask.numbers([], most=6) or [1, 2, 3, 4, 5])[:6]
    n, y = len(values), 110
    x = [WIDTH / 2 - n * 58 + i * 116 for i in range(n)]
    for i, value in enumerate(values):
        b.box(f"n{i}", x[i], y, 62, 44, value, deep=True)
        if i < n - 1:
            b.line(f"a{i}", x[i] + 66, y + 22, x[i + 1] - 3, y + 22, arrow=True)
    b.step("Turn the arrows around", "We do not move the elements. We only turn every arrow, with three helpers: before, now and next.")
    for i in range(n):
        for name, at in (("before", i - 1), ("now", i), ("next", i + 1)):
            if 0 <= at < n:
                b.pointer(name, x[at] + 31, y - 12, name, once=True)
        b.look(f"n{i}")
        if i:
            b.line(f"a{i - 1}", x[i] - 3, y + 22, x[i - 1] + 72, y + 22, tone="done", arrow=True)
            say = f"{values[i]} now points back to {values[i - 1]}. Then all three helpers move one on."
        else:
            say = f"{values[0]} will be the last one, so it points to nothing. We remember where the next one is."
        if i < n - 1:
            b.change(f"a{i}", tone="faint")
        b.step(f"At {values[i]}", say)
        b.tone("done", f"n{i}")
    b.pointer("head", x[-1] + 31, y - 12, "new head")
    b.result({"Time": "O(n)", "Extra memory": "O(1)"})
    b.step("Turned around", f"All arrows point the other way. {values[-1]} is the new head of the list.")


@method("Doubly linked list", r"doubly[- ]linked ?lists?|double linked ?lists?|two[- ]way linked ?lists?", "list")
def doubly_linked(b: Board, ask: Ask) -> None:
    values, y = [str(v) for v in (ask.numbers([], most=4) or [4, 8, 15])][:4], 110
    apart, start = 176, WIDTH / 2 - len(values) * 88 + 30

    def draw(order: list[str]) -> None:
        for i, value in enumerate(order):
            x = start + i * apart
            b.box(f"n{value}", x, y, 104, 44, f"• {value} •", "", deep=True)
            if i < len(order) - 1:
                b.line(f"f{value}", x + 110, y + 10, x + apart - 3, y + 10, arrow=True)
                b.line(f"b{value}", x + apart - 3, y + 32, x + 110, y + 32, arrow=True)
            else:
                b.remove(f"f{value}", f"b{value}")

    draw(values)
    b.step("Two arrows each", "Every element knows the next one and the one before. So we can walk in both directions.")
    for i, value in enumerate(values):
        b.look(f"n{value}")
        b.step("Forward", f"Along the upper arrows we go forward: {value}.", minor=0 < i < len(values) - 1)
    b.look(f"n{values[-2]}")
    b.step("And back", f"The lower arrows lead back, from {values[-1]} to {values[-2]}.")
    gone = values[1]
    b.look(f"n{gone}", f"f{gone}", f"b{gone}", f"f{values[0]}", f"b{values[0]}", tone="bad")
    b.step(f"Delete {gone}", f"{gone} knows both neighbours, so it can tell them about each other. Nobody has to search from the head.")
    b.remove(f"n{gone}", f"f{gone}", f"b{gone}")
    rest = [v for v in values if v != gone]
    start += apart / 2
    draw(rest)
    b.look(f"f{values[0]}", f"b{values[0]}")
    b.result({"Insert or delete": "O(1) at a known element", "Find the n-th": "O(n)", "Memory": "one more arrow each"})
    b.step("Closed again", "The neighbours now point to each other. Music players use this for the song before and the next one.")


@method("Balanced brackets", r"balanced (?:brackets?|parenthes[ei]s)|(?:brackets?|parenthes[ei]s) (?:matching|check\w*|balanc\w*)|valid parenthes[ei]s")
def brackets(b: Board, ask: Ask) -> None:
    said = next((s for s in re.findall(r"[()\[\]{}]{2,14}", ask.raw) if len(s) > 1), "{[()]}(")
    row = Row(b, "a", list(said), 40, size=44)
    b.box("pile", 40, 150, WIDTH - 80, 62, "", "head")
    b.text("pilet", 56, 142, "stack of open brackets", "soft", 13, "left")
    b.step("Every bracket needs a partner", f"Are the brackets in {said} in order? A stack remembers the ones that are still open.")
    pairs, open_ones, good = {")": "(", "]": "[", "}": "{"}, [], True
    for i, sign in enumerate(said):
        row.look(i)
        if sign not in pairs:
            open_ones.append(sign)
            b.box(f"s{len(open_ones)}", 56 + (len(open_ones) - 1) * 50, 162, 42, 38, sign, deep=True)
            b.look(f"s{len(open_ones)}")
            b.step(f"{sign} opens", f"{sign} opens, so it goes on the stack.")
        elif open_ones and open_ones[-1] == pairs[sign]:
            b.look(f"s{len(open_ones)}", tone="done")
            b.step(f"{sign} closes", f"{sign} closes the last open one, {open_ones[-1]}. Both fit together.")
            b.remove(f"s{len(open_ones)}")
            open_ones.pop()
            row.tone("done", i)
        else:
            row.tone("bad", i)
            good = False
            b.step(f"{sign} does not fit", f"{sign} closes, but the last open one is {open_ones[-1] if open_ones else 'missing'}. So the order is wrong.")
            break
    if good and open_ones:
        b.look(*(f"s{k + 1}" for k in range(len(open_ones))), tone="bad")
        b.step("Something is left", f"The end is reached, but {listed(open_ones)} is still open. So something is missing.")
    b.result({"Balanced": "yes" if good and not open_ones else "no", "Time": "O(n)"})
    b.step("The answer", "Everything that was opened is closed again." if good and not open_ones else "Editors use this to show you a missing bracket.")


_RANK = {"+": 1, "-": 1, "*": 2, "/": 2, "^": 3}


@method("Infix to postfix", r"infix (?:expression )?to (?:a )?postfix(?: conversion)?|shunting[- ]yard(?: algorithm)?|postfix conversion")
def infix_to_postfix(b: Board, ask: Ask) -> None:
    found = re.search(r"[a-z0-9(][a-z0-9()+*/^ -]*[+*/^-][a-z0-9()+*/^ -]*[a-z0-9)]", re.sub(r"\b[a-z]{2,}\b", " ; ", ask.text))
    signs = [c.upper() for c in (found[0] if found else "a+b*(c-d)") if c != " "][:13]
    if signs.count("(") != signs.count(")"):
        signs = list("A+B*(C-D)")
    row = Row(b, "a", signs, 34, size=min(44, 620 / len(signs)), numbers=False)
    b.text("t1", 60, 134, "stack of signs", "soft", 13, "left")
    b.text("t2", 60, 214, "result", "soft", 13, "left")
    b.box("pile", 56, 142, WIDTH - 112, 48, "", "head")
    b.box("out", 56, 222, WIDTH - 112, 48, "", "head")
    b.step("Signs after the numbers", f"People write {''.join(signs)}. A computer likes it better when every sign comes after its two values.")
    stack, out = [], []

    def show(title: str, say: str) -> None:
        for name in [n for n in b.now if n[0] in "so" and n[1:].isdigit()]:
            b.remove(name)
        for k, sign in enumerate(stack):
            b.box(f"s{k}", 66 + k * 44, 148, 38, 36, sign)
        for k, sign in enumerate(out):
            b.box(f"o{k}", 66 + k * 44, 228, 38, 36, sign, "done")
        b.step(title, say)

    for i, sign in enumerate(signs):
        row.look(i)
        if sign.isalnum():
            out.append(sign)
            show(f"{sign} is a value", f"Values go straight to the result: {sign}.")
        elif sign == "(":
            stack.append(sign)
            show("( opens", "An opening bracket waits on the stack.")
        elif sign == ")":
            moved = []
            while stack and stack[-1] != "(":
                moved.append(stack.pop())
            if stack:
                stack.pop()
            out += moved
            show(") closes", f"The bracket is closed. {listed(moved)} leaves the stack, and the bracket disappears.")
        else:
            moved = []
            while stack and stack[-1] != "(" and (_RANK[stack[-1]] > _RANK[sign] or _RANK[stack[-1]] == _RANK[sign] and sign != "^"):
                moved.append(stack.pop())
            out += moved
            stack.append(sign)
            show(f"{sign} is a sign", (f"{listed(moved)} is stronger or the same, so it goes first. " if moved else "") + f"{sign} waits on the stack.")
    while stack:
        out.append(stack.pop())
    show("Empty the stack", "At the end, the rest of the stack goes to the result.")
    b.result({"Postfix": " ".join(out), "Brackets needed": "none", "Time": "O(n)"})
    b.step("Done", f"{''.join(signs)} becomes {' '.join(out)}. No brackets are needed any more.")


@method("Evaluate postfix", r"(?:evaluat\w+|calculat\w+|solv\w+) (?:of )?(?:an? |the )?postfix(?: expressions?| notation)?|postfix evaluation|reverse polish(?: notation)?|rpn")
def evaluate_postfix(b: Board, ask: Ask) -> None:
    found = re.search(r"\d+(?:\s+(?:\d+|[+*/^-]))+", ask.text)
    parts = found[0].split() if found else []
    if not parts or sum(p in "+-*/^" for p in parts) != sum(p not in "+-*/^" for p in parts) - 1:
        parts = "5 3 + 8 2 - *".split()
    row = Row(b, "a", parts, 40, size=48, numbers=False)
    b.box("pile", 100, 130, WIDTH - 200, 60, "", "head")
    b.text("pilet", 112, 122, "stack", "soft", 13, "left")
    b.step("From left to right", "Numbers go on a stack. A sign takes the last two numbers and puts back the result.")
    stack: list[float] = []

    def show() -> None:
        for name in [n for n in b.now if n[0] == "s" and n[1:].isdigit()]:
            b.remove(name)
        for k, value in enumerate(stack):
            b.box(f"s{k}", 112 + k * 72, 140, 62, 40, str(round(value, 3)).removesuffix(".0"), deep=True)

    for i, part in enumerate(parts):
        row.look(i)
        if part not in "+-*/^":
            stack.append(float(part))
            show()
            b.look(f"s{len(stack) - 1}")
            b.step(f"{part} is a number", f"{part} goes on the stack.")
            continue
        right, left = stack.pop(), stack.pop()
        value = {"+": left + right, "-": left - right, "*": left * right, "/": left / right if right else 0.0, "^": left**right}[part]
        stack.append(value)
        show()
        b.look(f"s{len(stack) - 1}", tone="done")
        said = [str(round(v, 3)).removesuffix(".0") for v in (left, right, value)]
        b.step(f"{said[0]} {part} {said[1]} = {said[2]}", f"{part} takes {said[0]} and {said[1]} from the stack, and puts {said[2]} back.")
    b.result({"Result": str(round(stack[-1], 3)).removesuffix(".0"), "Time": "O(n)"})
    b.step("One number is left", "The last number on the stack is the result. No brackets and no rules about the order were needed.")


@method("Hash table", r"hash ?(?:tables?|maps?|ing)(?: collisions?| with chaining| linear probing| function)?|separate chaining|linear probing|(?:hash )?collision (?:handling|resolution)")
def hash_table(b: Board, ask: Ask) -> None:
    size = int(ask.number("size|mod|modulo|buckets|slots", 7, 5, 10))
    values = [int(v) for v in ask.numbers([15, 11, 27, 8, 22, 4], most=8, low=0)]
    probing = ask.has(r"linear probing|open addressing|probing")
    w = min(76, 680 / size)
    left = (WIDTH - size * w) / 2
    for i in range(size):
        b.box(f"h{i}", left + i * w, 110, w, 40, "", "head")
        b.text(f"i{i}", left + (i + 0.5) * w, 102, i, "faint", 12)
    b.step("Know the place at once", f"A hash table calculates where something belongs. Here: number mod {size}, the rest when dividing by {size}.")
    chains: list[list[int]] = [[] for _ in range(size)]
    crashes = 0
    for k, value in enumerate(values):
        place = value % size
        b.box("new", WIDTH / 2 - 34, 26, 68, 36, value, "active", once=True, deep=True)
        b.text("calc", WIDTH / 2 + 60, 50, f"{value} mod {size} = {place}", "accent", 15, "left", once=True)
        if probing:
            tried = 0
            while chains[(place + tried) % size] and tried < size:
                b.look(f"h{(place + tried) % size}", tone="bad")
                tried += 1
            at = (place + tried) % size
            crashes += bool(tried)
            chains[at].append(value)
            b.box(f"v{k}", left + at * w + 5, 112, w - 10, 34, value, "soft", deep=True)
            b.look(f"v{k}", tone="done")
            b.step(f"{value} goes to {at}", f"Place {place} is free." if not tried else f"Place {place} is taken. We go on to the next free one: {at}.")
        else:
            chains[place].append(value)
            deep = len(chains[place])
            crashes += deep > 1
            b.box(f"v{k}", left + place * w + 5, 116 + deep * 44, w - 10, 34, value, "soft", deep=True)
            if deep > 1:
                b.line(f"c{k}", left + (place + 0.5) * w, 106 + deep * 44, left + (place + 0.5) * w, 113 + deep * 44)
            b.look(f"h{place}", f"v{k}")
            b.step(f"{value} goes to {place}", f"Place {place} is empty, so {value} goes there." if deep == 1 else f"Place {place} is taken. That is a collision. {value} is hung below the other one.")
    wanted = values[-1]
    b.look(*(f"v{k}" for k, v in enumerate(values) if v == wanted), tone="done")
    b.text("calc", WIDTH / 2, 50, f"{wanted} mod {size} = {wanted % size}", "accent", 15, once=True)
    b.step(f"Find {wanted}", f"We calculate {wanted} mod {size} = {wanted % size}, and look only there. The other places do not matter.")
    b.result({"Collisions here": crashes, "Find, on average": "O(1)", "Worst": "O(n)"})
    b.step("Why it is so fast", "It does not matter how much is stored: the place is calculated, not searched. The table should not get too full.")


@method("LRU cache", r"lru cache|least recently used cache|cache eviction")
def lru_cache(b: Board, ask: Ask) -> None:
    size = int(ask.number("size|capacity", 3, 2, 5))
    wanted = [str(v) for v in ask.numbers([], most=10)] or list("ABCADAE")
    row = Row(b, "r", wanted, 34, size=48, numbers=False)
    b.text("t", WIDTH / 2, 118, "newest   →   oldest", "soft", 13)
    left = WIDTH / 2 - size * 43
    for i in range(size):
        b.box(f"s{i}", left + i * 86, 128, 80, 56, "", "head")
    b.step("Room for a few only", f"A cache keeps things that were used, so they are there at once. This one has room for {size}.")
    inside: list[str] = []
    hits = 0
    for i, name in enumerate(wanted):
        hit, gone = name in inside, ""
        if hit:
            inside.remove(name)
        elif len(inside) == size:
            gone = inside.pop()
            b.remove(f"v:{gone}")
        inside.insert(0, name)
        for k, other in enumerate(inside):
            b.box(f"v:{other}", left + k * 86 + 9, 138, 58, 38, other, "soft", deep=True)
        b.look(f"v:{name}", tone="done" if hit else "active")
        row.tone("done" if hit else "bad", i)
        hits += hit
        b.step(f"{name}: {'hit' if hit else 'miss'}", f"{name} is in the cache. It moves to the front, because it was just used." if hit else f"{name} is not there, so it is fetched." + (f" {gone} was not used for the longest time and has to go." if gone else ""))
    b.result({"Hits": hits, "Misses": len(wanted) - hits, "Time": "O(1) with a hash map and a doubly linked list"})
    b.step("Least recently used", "What was not used for the longest time goes first. Browsers and processors work like this.")
