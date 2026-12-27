"""Graphs: ways through a net, cheapest connections, and orders."""

from __future__ import annotations

import heapq
import math
import re

from harnass.engine.animation_board import WIDTH, Board, Net, Table, listed, number, ring
from harnass.engine.animation_methods.base import Ask, method


_EDGE_RE = re.compile(r"\b([A-Za-z]|\d{1,2})\s*(?:->|→|--?|–)\s*([A-Za-z]|\d{1,2})\b(?:\s*[:=(]?\s*(-?\d+)\)?(?!\s*(?:->|→|-|–)))?")
_SIX = {"A": (60, 150), "B": (190, 60), "C": (190, 240), "D": (340, 60), "E": (340, 240), "F": (470, 150)}
_ROADS = "A-B 4, A-C 2, B-C 1, B-D 5, C-D 8, C-E 10, D-E 2, D-F 6, E-F 3"


class _Graph:
    """The graph of the message, or an example, on the left side of the board."""

    def __init__(self, b: Board, ask: Ask, example: str = _ROADS, places: dict | None = None, *, arrows: bool = False, weights: bool = True) -> None:
        found = _EDGE_RE.findall(ask.raw)
        names = {n.upper() for a, c, _ in found for n in (a, c)}
        own = len(found) > 2 and len(names) < 10
        if not own:
            found = _EDGE_RE.findall(example)
        self.b, self.arrows = b, arrows
        self.edges = [(a.upper(), c.upper(), int(w) if w else 1) for a, c, w in found]
        self.nodes = sorted({n for a, c, _ in self.edges for n in (a, c)}, key=lambda n: (len(n), n))
        spots = ring(self.nodes, 265, 152, 205, 112) if own else places or _SIX
        self.net = Net(b, r=20, arrows=arrows)
        for node in self.nodes:
            self.net.dot(node, *spots[node])
        both = {(a, c) for a, c, _ in self.edges} & {(c, a) for a, c, _ in self.edges}
        for a, c, w in self.edges:
            self.net.link(a, c, w if weights else "", aside=9 if arrows and (a, c) in both else 0)
        start = re.search(r"\b(?:from|start(?:ing)?(?: at| from)?|source)\s+(?:node |vertex )?([a-z]|\d{1,2})\b", ask.text)
        self.start = start[1].upper() if start and start[1].upper() in self.nodes else self.nodes[0]

    def near(self, node: str) -> list[tuple[str, int]]:
        """Return the neighbours of a node and what the way costs."""
        ways = [(c, w) for a, c, w in self.edges if a == node]
        if not self.arrows:
            ways += [(a, w) for a, c, w in self.edges if c == node]
        return sorted(ways)

    def way(self, tone: str, *pairs: tuple[str, str]) -> None:
        self.b.tone(tone, *(self.net.edge(*pair) for pair in pairs))


def _line(b: Board, name: str, values: list, y: float = 300) -> None:
    """Show a queue, a stack or an order below the graph."""
    b.remove("w*")
    b.text("wt", 40, y + 22, name, "soft", 13, "left")
    for i, value in enumerate(values):
        b.box(f"w{i}", 150 + i * 46, y, 40, 32, value)


@method("Breadth-first search", r"bfs(?: traversal| algorithm)?|breadth[- ]first(?: search| traversal)?", "walk")
def bfs(b: Board, ask: Ask) -> None:
    g = _Graph(b, ask, weights=False)
    queue, seen, order = [g.start], {g.start: 0}, []
    g.net.tone("soft", g.start)
    _line(b, "queue", queue)
    b.step("Like a wave", f"Breadth first starts at {g.start}, and visits everything that is near before it goes further away.")
    while queue:
        node = queue.pop(0)
        order.append(node)
        new = [n for n, _ in g.near(node) if n not in seen]
        for n in new:
            seen[n] = seen[node] + 1
            g.way("done", (node, n))
            g.net.tone("soft", n)
            g.net.note(n, f"{seen[n]} step{'s' if seen[n] > 1 else ''}")
        queue += new
        _line(b, "queue", queue)
        g.net.tone("done", node)
        g.net.look(node)
        b.step(f"Visit {node}", f"{node} leaves the queue. " + (f"{listed(new)} {'are' if len(new) > 1 else 'is'} new, and join{'s' if len(new) == 1 else ''} at the end." if new else "All its neighbours are known already."))
    b.result({"Order": " ".join(order), "Uses": "a queue", "Time": "O(V + E)"})
    b.step("The shortest number of steps", "The numbers say how far each one is from the start. Maps of friends and mazes are searched like this.")


@method("Depth-first search", r"dfs(?: traversal| algorithm)?|depth[- ]first(?: search| traversal)?", "walk")
def dfs(b: Board, ask: Ask) -> None:
    g = _Graph(b, ask, weights=False)
    seen: list[str] = []
    stack: list[str] = []
    _line(b, "stack", [])
    b.step("As deep as possible", f"Depth first starts at {g.start}, and always goes on. Only when there is no way, it steps back.")

    def go(node: str) -> None:
        seen.append(node)
        stack.append(node)
        _line(b, "stack", stack)
        g.net.tone("soft", node)
        g.net.look(node)
        b.step(f"Visit {node}", f"{node} is new, so we go in. The stack remembers the way back.")
        for n, _ in g.near(node):
            if n not in seen:
                g.way("done", (node, n))
                go(n)
        stack.pop()
        g.net.tone("done", node)
        _line(b, "stack", stack)
        if stack:
            g.net.look(stack[-1])
            b.step(f"Back to {stack[-1]}", f"{node} has no new neighbour, so we step back to {stack[-1]}.", minor=True)

    go(g.start)
    b.result({"Order": " ".join(seen), "Uses": "a stack, or recursion", "Time": "O(V + E)"})
    b.step("Everything is visited", "Good for mazes, for finding circles, and for putting tasks in order.")


@method("Dijkstra's shortest path", r"dijkstra'?s?(?: shortest path)?(?: algorithm)?|shortest path(?: algorithm| problem)?", "path")
def dijkstra(b: Board, ask: Ask) -> None:
    g = _Graph(b, ask)
    table = Table(b, "t", len(g.nodes), 2, x=545, y=28, w=62, h=32, head=("way", "from"), side=g.nodes, side_w=44)
    row = {n: i for i, n in enumerate(g.nodes)}
    far, back, done = {n: math.inf for n in g.nodes}, {}, []
    far[g.start] = 0
    for n in g.nodes:
        table.set(row[n], 0, "0" if n == g.start else "∞")
    g.net.look(g.start)
    b.step("Nothing is known yet", f"How far is it from {g.start} to all others? {g.start} itself is 0 away. The rest is unknown: ∞.")
    while len(done) < len(g.nodes):
        node = min((n for n in g.nodes if n not in done), key=lambda n: far[n])
        if far[node] == math.inf:
            break
        done.append(node)
        said = []
        for n, w in g.near(node):
            if n in done:
                continue
            new = far[node] + w
            if new < far[n]:
                said.append(f"{n}: {number(far[node])} + {w} = {number(new)}" + (f", better than {number(far[n])}" if far[n] < math.inf else ""))
                if n in back:
                    g.way("", (back[n], n))
                far[n], back[n] = new, node
                g.way("accent", (node, n))
                table.set(row[n], 0, new)
                table.set(row[n], 1, node)
                table.look((row[n], 0), (row[n], 1))
        g.net.tone("done", node)
        g.net.look(node)
        table.tone("done", (row[node], 0), (row[node], 1))
        b.step(f"Take {node}", f"{node} is the nearest one that is left, so {number(far[node])} is final. " + (f"{'; '.join(said)}." if said else "There is no shorter way through it."), minor=False)
    end = next((e[1].upper() for e in [re.search(r"\bto\s+(?:node |vertex )?([a-z])\b", ask.text)] if e and e[1].upper() in g.nodes), g.nodes[-1])
    way = [end]
    while way[-1] in back:
        way.append(back[way[-1]])
    way.reverse()
    for a, c, _ in g.edges:
        g.way("faint", (a, c))
    g.way("done", *zip(way, way[1:], strict=False))
    g.net.look(*way)
    b.step(f"The way to {end}", f"The shortest way is {' → '.join(way)}, and it costs {number(far[end])}.")
    b.result({f"To {end}": far[end], "Time": "O(E log V)", "Needs": "no negative costs"})
    b.step("How maps work", "Navigation finds its routes with this idea. It only works if no road has a negative cost.")


@method("Bellman–Ford", r"bellman[- –]?ford(?: algorithm)?|negative (?:edge )?weights?", "path")
def bellman_ford(b: Board, ask: Ask) -> None:
    spots = {"A": (60, 150), "B": (220, 60), "C": (220, 240), "D": (370, 150), "E": (480, 250)}
    g = _Graph(b, ask, "A->B 6, A->C 7, B->D 5, C->D -3, D->B -2, B->E -4, C->E 9", spots, arrows=True)
    table = Table(b, "t", len(g.nodes), 1, x=590, y=28, w=74, h=32, head=("way",), side=g.nodes, side_w=44)
    row, far = {n: i for i, n in enumerate(g.nodes)}, {n: math.inf for n in g.nodes}
    far[g.start] = 0
    for n in g.nodes:
        table.set(row[n], 0, far[n])
    b.step("Costs below zero", "Some ways here have a negative cost. Dijkstra cannot handle that, but this method can.")
    for turn in range(1, len(g.nodes)):
        changed = False
        for a, c, w in g.edges:
            if far[a] + w < far[c]:
                old, far[c], changed = far[c], far[a] + w, True
                table.set(row[c], 0, far[c])
                table.look((row[c], 0))
                b.look(g.net.edge(a, c))
                g.net.look(c)
                b.step(f"Round {turn}: {a} → {c}", f"{number(far[a])} {'−' if w < 0 else '+'} {abs(w)} = {number(far[c])} is better than {number(old)}.")
        if not changed:
            b.step(f"Round {turn}", "No way got shorter in this round, so we can stop.")
            break
    b.result({"Time": "O(V · E)", "Finds": "circles that get cheaper forever"})
    b.step("Slower, but safer", "It simply tries all ways again and again. If something still changes after the last round, there is a negative circle.")


def _spanning(b: Board, g: _Graph, chosen: list[tuple[str, str]], total: int, say: str) -> None:
    for a, c, _ in g.edges:
        if (a, c) not in chosen and (c, a) not in chosen:
            g.way("faint", (a, c))
    b.result({"Total cost": total, "Lines": len(chosen), "Time": "O(E log V)"})
    b.step("Everything is connected", say)


@method("Prim's algorithm", r"prim'?s(?: algorithm| mst)?|prim algorithm", "spanning")
def prim(b: Board, ask: Ask) -> None:
    g = _Graph(b, ask)
    inside, chosen, total = {g.start}, [], 0
    g.net.tone("done", g.start)
    b.text("sum", 560, 60, "cost so far: 0", "accent", 15, "left")
    b.step("Connect everything", f"All places shall be connected as cheaply as possible, like houses with cables. We start at {g.start}.")
    while len(inside) < len(g.nodes):
        ways = [(w, a, c) for a in sorted(inside) for c, w in g.near(a) if c not in inside]
        if not ways:
            break
        w, a, c = min(ways)
        for _, x, y in ways:
            b.look(g.net.edge(x, y), tone="accent")
        inside.add(c)
        chosen.append((a, c))
        total += w
        g.way("done", (a, c))
        g.net.tone("done", c)
        g.net.look(c)
        b.text("sum", 560, 60, f"cost so far: {total}", "accent", 15, "left")
        b.step(f"Add {a} – {c}", f"Of all lines that lead out of the green part, {a} – {c} is the cheapest one. It costs {w}.")
    _spanning(b, g, chosen, total, "Prim grows one tree from a single place, always by the cheapest line that leads out.")


@method("Kruskal's algorithm", r"kruskal'?s?(?: algorithm| mst)?|minimum spanning trees?(?: algorithm)?|mst", "spanning")
def kruskal(b: Board, ask: Ask) -> None:
    g = _Graph(b, ask)
    order = sorted(g.edges, key=lambda e: (e[2], e[0], e[1]))
    group = {n: n for n in g.nodes}
    for i, (a, c, w) in enumerate(order):
        b.box(f"l{i}", 570, 24 + i * 29, 120, 26, f"{a} – {c}: {w}")
    b.step("The cheapest first", "All lines are sorted by their cost. We go through the list, and leave out what would close a circle.")
    chosen, total = [], 0
    for i, (a, c, w) in enumerate(order):
        b.look(f"l{i}")
        b.look(g.net.edge(a, c))
        if group[a] == group[c]:
            b.look(g.net.edge(a, c), tone="bad")
            b.step(f"Leave out {a} – {c}", f"{a} and {c} are connected already. This line would only close a circle.")
            b.tone("faint", f"l{i}")
            continue
        old = group[c]
        group = {n: group[a] if k == old else k for n, k in group.items()}
        chosen.append((a, c))
        total += w
        g.way("done", (a, c))
        g.net.tone("done", a, c)
        b.step(f"Take {a} – {c}", f"It costs {w} and connects two parts that were apart. Together: {total}.")
        b.tone("done", f"l{i}")
        if len(chosen) == len(g.nodes) - 1:
            break
    _spanning(b, g, chosen, total, "Kruskal always takes the cheapest line that does not close a circle. The parts grow together.")


@method("Topological sort", r"topological (?:sort\w*|order\w*)|kahn'?s algorithm|dependency order")
def topological(b: Board, ask: Ask) -> None:
    g = _Graph(b, ask, "A->C, B->C, B->D, C->E, D->E, E->F, D->F", _SIX, arrows=True, weights=False)
    need = {n: sum(c == n for _, c, _ in g.edges) for n in g.nodes}

    def notes() -> None:
        for n in g.nodes:
            if n not in order:
                g.net.note(n, f"needs {need[n]}" if need[n] else "ready")

    order: list[str] = []
    notes()
    b.step("What has to come first?", "An arrow means: this has to be done before that. In which order can everything be done?")
    while len(order) < len(g.nodes):
        ready = [n for n in g.nodes if not need[n] and n not in order]
        if not ready:
            g.net.look(*(n for n in g.nodes if n not in order), tone="bad")
            b.step("It is a circle", "Everything that is left waits for something else. Such an order does not exist.")
            return
        node = ready[0]
        order.append(node)
        b.remove(f"d:{node}")
        after = [c for a, c, _ in g.edges if a == node]
        for n in after:
            need[n] -= 1
            g.way("faint", (node, n))
        g.net.tone("done", node)
        g.net.look(node)
        notes()
        _line(b, "order", order)
        b.step(f"{node} is next", f"{node} waits for nothing any more. " + (f"When it is done, {listed(after)} need{'s' if len(after) == 1 else ''} one less." if after else "Nobody waits for it."))
    b.result({"Order": " ".join(order), "Time": "O(V + E)"})
    b.step("A possible order", "Builds, course plans and spreadsheets are put in order like this. It only works without circles.")


@method("Floyd–Warshall", r"floyd[- –]?warshall(?: algorithm)?|all[- ]pairs shortest paths?", "path")
def floyd_warshall(b: Board, ask: Ask) -> None:
    spots = {"A": (60, 70), "B": (260, 70), "C": (260, 230), "D": (60, 230)}
    g = _Graph(b, ask, "A->B 3, B->C 2, C->D 1, D->A 2, A->D 7, B->A 8, C->A 5", spots, arrows=True)
    nodes, n = g.nodes, len(g.nodes)
    far = {(a, c): 0 if a == c else math.inf for a in nodes for c in nodes}
    far |= {(a, c): w for a, c, w in g.edges}
    size = min(54, 300 / n)
    table = Table(b, "t", n, n, x=400, y=30, w=size, h=min(46, 230 / n), head=nodes, side=nodes, side_w=34)
    for i, a in enumerate(nodes):
        for k, c in enumerate(nodes):
            table.set(i, k, far[a, c])
    b.step("From everywhere to everywhere", "The table shows the way from the row to the column. At first, only the direct ways are known.")
    for k, by in enumerate(nodes):
        better = []
        for i, a in enumerate(nodes):
            for j, c in enumerate(nodes):
                new = far[a, by] + far[by, c]
                if new < far[a, c]:
                    better.append(f"{a} → {c}: {number(far[a, by])} + {number(far[by, c])} = {number(new)}")
                    far[a, c] = new
                    table.set(i, j, new)
                    table.look((i, j), tone="done")
        table.look(*((k, j) for j in range(n)), *((i, k) for i in range(n)), tone="soft")
        g.net.look(by)
        b.step(f"Over {by}", (f"Is it shorter over {by}? {'; '.join(better[:3])}" + (f" and {len(better) - 3} more." if len(better) > 3 else ".")) if better else f"No way gets shorter over {by}.")
    b.result({"Time": "O(n³)", "Answers": f"all {n * (n - 1)} ways at once"})
    b.step("The whole table", "Now every shortest way is known. It is simple: three loops, one inside the other.")


@method("A* search", r"a[- ]?(?:\*|star)(?: search| algorithm| path ?finding)*|path ?finding(?: algorithm)?|maze solv\w+")
def a_star(b: Board, ask: Ask) -> None:
    rows, columns, size = 6, 12, 40
    walls = {(1, 3), (2, 3), (3, 3), (4, 3), (0, 6), (1, 6), (2, 6), (4, 6), (5, 6), (2, 9), (3, 9), (4, 9), (5, 9)}
    start, end = (4, 1), (3, 11)
    left = (WIDTH - columns * size) / 2

    def cell(at: tuple[int, int], text: object = "", tone: str = "") -> str:
        r, c = at
        return b.box(f"c{r},{c}", left + c * size, 20 + r * size, size - 2, size - 2, text, tone)

    for r in range(rows):
        for c in range(columns):
            cell((r, c), "", "head" if (r, c) in walls else "")
    cell(start, "S", "done")
    cell(end, "Z", "warn")
    b.step("From S to Z", "The grey fields are walls. A* looks for the shortest way, and has a feeling for the direction.")

    def guess(at: tuple[int, int]) -> int:
        return abs(at[0] - end[0]) + abs(at[1] - end[1])

    todo, cost, back, looked = [(guess(start), guess(start), start)], {start: 0}, {}, 0
    closed: set[tuple[int, int]] = set()
    while todo:
        _, _, at = heapq.heappop(todo)
        if at in closed:
            continue
        closed.add(at)
        if at == end:
            break
        looked += 1
        if at != start:
            cell(at, cost[at] + guess(at), "soft")
        for dr, dc in ((-1, 0), (0, 1), (1, 0), (0, -1)):
            n = (at[0] + dr, at[1] + dc)
            if not (0 <= n[0] < rows and 0 <= n[1] < columns) or n in walls or cost.get(n, 99) <= cost[at] + 1:
                continue
            cost[n], back[n] = cost[at] + 1, at
            heapq.heappush(todo, (cost[n] + guess(n), guess(n), n))
            if n != end:
                cell(n, cost[n] + guess(n))
        b.look(f"c{at[0]},{at[1]}")
        b.step(f"Field {looked}", f"{cost[at]} steps so far, and at least {guess(at)} more to Z: together {cost[at] + guess(at)}. The smallest number goes first.", minor=looked > 3)
    way, at = [], end
    while at in back:
        way.append(at)
        at = back[at]
    b.tone("done", *(f"c{r},{c}" for r, c in way))
    b.result({"Steps": len(way), "Fields looked at": looked, "Of": rows * columns - len(walls)})
    b.step("The shortest way", "Because it always adds the distance that is left, it does not waste time in the wrong direction. Games use this.")


@method("PageRank", r"page ?rank(?: algorithm)?")
def page_rank(b: Board, ask: Ask) -> None:
    spots = {"A": (90, 70), "B": (330, 70), "C": (330, 240), "D": (90, 240)}
    g = _Graph(b, ask, "A->B, A->C, B->C, C->A, D->C", spots, arrows=True, weights=False)
    out = {n: [c for a, c, _ in g.edges if a == n] for n in g.nodes}
    rank = dict.fromkeys(g.nodes, 1 / len(g.nodes))
    table = Table(b, "t", len(g.nodes), 1, x=500, y=50, w=90, h=36, head=("points",), side=g.nodes, side_w=50)

    def show() -> None:
        for i, n in enumerate(g.nodes):
            table.set(i, 0, f"{rank[n] * 100:.0f} %")
            b.change(g.net.name(n), r=14 + rank[n] * 40)

    show()
    b.step("Who is important?", "An arrow is a link between two pages. At first, all pages get the same number of points.")
    for turn in range(1, 9):
        new = dict.fromkeys(g.nodes, 0.15 / len(g.nodes))
        for n in g.nodes:
            for c in out[n] or g.nodes:
                new[c] += 0.85 * rank[n] / len(out[n] or g.nodes)
        rank = new
        if turn in (1, 2, 3, 8):
            show()
            g.net.look(max(g.nodes, key=rank.get))
            b.step(f"Round {turn}", "Every page shares its points among the pages it links to." if turn == 1 else f"The points move on. {max(g.nodes, key=rank.get)} has the most." if turn < 8 else "After some rounds, hardly anything changes.")
    best = max(g.nodes, key=rank.get)
    g.net.tone("done", best)
    b.step("The most important page", f"{best} wins, because many links lead to it. A link from an important page counts more. Google began with this.")


@method("Maximum flow", r"max(?:imum)?[- ]?flow(?: problem| algorithm)?|ford[- –]?fulkerson(?: algorithm)?|edmonds[- –]?karp(?: algorithm)?|min(?:imum)?[- ]?cut")
def max_flow(b: Board, ask: Ask) -> None:
    g = _Graph(b, ask, "A->B 10, A->C 8, B->C 2, B->D 6, C->E 9, D->F 8, E->D 3, E->F 7", _SIX, arrows=True)
    start, end = g.nodes[0], g.nodes[-1]
    room = {(a, c): w for a, c, w in g.edges}
    free = dict(room)
    for a, c in room:
        free.setdefault((c, a), 0)
        b.change(g.net.edge(a, c), text=f"0/{room[a, c]}")
    b.text("sum", 560, 60, "flow: 0", "accent", 16, "left")
    b.step("Water in pipes", f"How much can flow from {start} to {end}? Each number says how much fits through a pipe.")
    total = 0
    while True:
        back: dict[str, str] = {start: ""}
        line = [start]
        while line and end not in back:
            at = line.pop(0)
            for n in g.nodes:
                if free.get((at, n), 0) > 0 and n not in back:
                    back[n] = at
                    line.append(n)
        if end not in back:
            break
        way = [end]
        while back[way[-1]]:
            way.append(back[way[-1]])
        way.reverse()
        pairs = list(zip(way, way[1:], strict=False))
        least = min(free[p] for p in pairs)
        total += least
        for a, c in pairs:
            free[a, c] -= least
            free[c, a] += least
        for a, c in room:
            used = room[a, c] - free[a, c]
            b.change(g.net.edge(a, c), text=f"{max(0, used)}/{room[a, c]}", tone="bad" if used == room[a, c] else "")
        b.look(*(g.net.edge(*p) for p in pairs))
        g.net.look(*way, tone="soft")
        b.text("sum", 560, 60, f"flow: {total}", "accent", 16, "left")
        b.step(f"+ {least} on {' → '.join(way)}", f"The narrowest pipe on this way has room for {least}. So {least} more can flow. Together: {total}.")
    side = [n for n in g.nodes if n in back]
    g.net.tone("soft", *side)
    b.result({"Biggest flow": total, "Time": "O(V · E²)"})
    b.step("Nothing more fits", "The red pipes are full. Together they are the bottleneck between both sides.")


@method("Graph coloring", r"graph colou?ring(?: problem| algorithm)?|map colou?ring|(?:four|4)[- ]colou?r theorem")
def coloring(b: Board, ask: Ask) -> None:
    g = _Graph(b, ask, weights=False)
    names, tones, used = ["red", "green", "yellow", "orange"], ["bad", "done", "warn", "active"], {}
    b.step("Neighbours must differ", "Two dots with a line between them must not have the same colour. How few colours are enough?")
    for node in g.nodes:
        taken = {used[n] for n, _ in g.near(node) if n in used}
        used[node] = next(i for i in range(9) if i not in taken)
        g.net.tone(tones[used[node] % 4], node)
        b.step(f"{node} gets {names[used[node] % 4]}", f"Its neighbours have {listed(names[t % 4] for t in sorted(taken))}, so {node} gets {names[used[node] % 4]}." if taken else f"No neighbour has a colour yet, so {node} gets the first one, red.")
    b.result({"Colours": len(set(used.values())), "Used for": "timetables, radio channels"})
    b.step("Done", "Exams are planned like this: subjects with the same students must not get the same time.")


@method("Travelling salesman", r"travell?ing sales(?:man|person)(?: problem)?|tsp")
def salesman(b: Board, ask: Ask) -> None:
    spots = {"A": (120, 130), "B": (260, 50), "C": (420, 90), "D": (620, 60), "E": (560, 230), "F": (380, 260), "G": (200, 250)}
    net = Net(b, r=18)
    for name, at in spots.items():
        net.dot(name, *at)

    def far(a: str, c: str) -> float:
        return math.dist(spots[a], spots[c]) / 10

    b.step("One round trip", "Visit every town once and come home, on the shortest way. This is much harder than it looks.")
    way, total = ["A"], 0.0
    net.tone("done", "A")
    while len(way) < len(spots):
        here = way[-1]
        near = min((n for n in spots if n not in way), key=lambda n: far(here, n))
        total += far(here, near)
        way.append(near)
        net.link(here, near, tone="accent")
        net.tone("done", near)
        net.look(near)
        b.step(f"On to {near}", f"The nearest town that is left is {near}, {far(here, near):.0f} km away.")
    net.link(way[-1], "A", tone="accent")
    total += far(way[-1], "A")
    b.step("Home again", f"The whole trip is {total:.0f} km long. This simple rule is quick, but not always the best one.")
    b.result({"This trip": f"{total:.0f} km", "Ways to try for 7 towns": 360, "For 20 towns": "about 60 quadrillion"})
    b.step("Why it is so hard", "The number of possible trips explodes. Nobody knows a fast way that always finds the very best one.")
