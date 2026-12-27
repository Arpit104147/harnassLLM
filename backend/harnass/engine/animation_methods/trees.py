"""Trees, heaps and recursion."""

from __future__ import annotations

import heapq
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass

from harnass.engine.animation_board import WIDTH, Board, Net, listed, number, spread, tree_places
from harnass.engine.animation_methods.base import Ask, method


@dataclass(eq=False)
class _Node:
    value: float
    left: _Node | None = None
    right: _Node | None = None

    def __iter__(self) -> Iterator[_Node]:
        """Walk through the values in their order."""
        if self.left:
            yield from self.left
        yield self
        if self.right:
            yield from self.right


def _insert(root: _Node | None, value: float) -> _Node:
    if root is None:
        return _Node(value)
    if value < root.value:
        root.left = _insert(root.left, value)
    elif value > root.value:
        root.right = _insert(root.right, value)
    return root


def _depths(node: _Node | None, depth: int = 0) -> dict[_Node, int]:
    if node is None:
        return {}
    return {node: depth, **_depths(node.left, depth + 1), **_depths(node.right, depth + 1)}


def _draw(b: Board, net: Net, root: _Node, top: float = 44, down: float = 62) -> None:
    """Draw a tree whose values stand from left to right in their order."""
    depths = _depths(root)
    step = min(74.0, (WIDTH - 90) / max(1, len(depths) - 1))
    left = WIDTH / 2 - step * (len(depths) - 1) / 2
    at = {node: (left + i * step, top + depths[node] * down) for i, node in enumerate(root)}
    for name in [n for n in b.now if n.startswith(f"{net.key}e:")]:
        b.remove(name)
    for node, (x, y) in at.items():
        tone = b.now.get(net.name(node.value), {}).get("tone", "")
        net.dot(node.value, x, y, tone=tone)
    for node in at:
        for child in (node.left, node.right):
            if child:
                net.link(node.value, child.value)


def _tree(b: Board, ask: Ask, default: list[int], most: int = 12) -> tuple[_Node, Net, list]:
    values = list(dict.fromkeys(ask.numbers(default, most=most)))
    root = None
    for value in values:
        root = _insert(root, value)
    net = Net(b, r=20)
    _draw(b, net, root)
    return root, net, values


@method("Binary search tree", r"(?:binary search trees?|bst)(?: insert\w*| search\w*| operations?)?|insert\w* (?:in|into|in a|into a) (?:binary search tree|bst)")
def search_tree(b: Board, ask: Ask) -> None:
    values = list(dict.fromkeys(ask.numbers([50, 30, 70, 20, 40, 60, 80], most=11)))
    net, root = Net(b, r=20), _Node(values[0])
    _draw(b, net, root)
    net.look(values[0])
    b.step("The first one is the root", f"{values[0]} is the root. Smaller numbers go to the left, bigger ones to the right.")
    for k, value in enumerate(values[1:]):
        way, node = [], root
        while node:
            way.append(node.value)
            node = node.left if value < node.value else node.right
        _insert(root, value)
        _draw(b, net, root)
        net.look(*way, tone="soft")
        net.look(value)
        turns = [f"{'left' if value < v else 'right'} of {number(v)}" for v in way]
        b.step(f"Insert {value}", f"{value} goes {listed(turns)}. There is a free place.", minor=k > 3)
    wanted = ask.number("for|find|search|target|key", values[-2])
    node, looks = root, 0
    while node:
        looks += 1
        if node.value == wanted:
            net.look(node.value, tone="done")
            b.step(f"Find {wanted}", f"There it is, after {looks} looks instead of {len(values)}.")
            break
        net.look(node.value)
        b.step(f"Find {wanted}", f"{wanted} is {'smaller' if wanted < node.value else 'bigger'} than {number(node.value)}, so we go {'left' if wanted < node.value else 'right'}.")
        node = node.left if wanted < node.value else node.right
    else:
        b.step("Not there", f"The way ends here, so {wanted} is not in the tree.")
    b.result({"Find, insert": "O(log n)", "Worst": "O(n), if it is lopsided"})
    b.step("Always half of it", "Each step leaves out a whole side. If the numbers come in order, the tree becomes a list and gets slow.")


@method("Delete from a search tree", r"(?:bst|binary search tree) delet\w+|delet\w+ (?:of |from |in |a node from |a node in )*(?:a |an |the )?(?:bst|binary search tree)")
def search_tree_delete(b: Board, ask: Ask) -> None:
    root, net, values = _tree(b, ask, [50, 30, 70, 20, 40, 60, 80, 65])
    b.step("Three cases", "How a number is deleted depends on how many children it has: none, one or two.")

    def children(node: _Node) -> int:
        return bool(node.left) + bool(node.right)

    def drop(node: _Node | None, value: float) -> _Node | None:
        if node is None:
            return None
        if value < node.value:
            node.left = drop(node.left, value)
        elif value > node.value:
            node.right = drop(node.right, value)
        elif not node.left or not node.right:
            return node.left or node.right
        else:
            least = next(iter(node.right))
            node.value = least.value
            node.right = drop(node.right, least.value)
        return node

    for case, title in ((0, "No children"), (1, "One child"), (2, "Two children")):
        node = next((n for n in root if children(n) == case and (n is not root or case == 2)), None)
        if node is None:
            continue
        value = node.value
        net.look(value, tone="bad")
        if case == 2:
            heir = next(iter(node.right))
            net.look(heir.value, tone="active")
            say = f"{number(value)} has two children. The next bigger number, {number(heir.value)}, will take its place."
        else:
            say = f"{number(value)} has no children, so it can simply go." if not case else f"{number(value)} has one child. The child moves up."
        b.step(f"{title}: delete {number(value)}", say)
        b.remove(net.name(value))
        root = drop(root, value)
        _draw(b, net, root)
        b.step("Still in order", f"{number(value)} is gone. Everything on the left is still smaller, and everything on the right is bigger.")
    b.result({"Delete": "O(log n)", "Worst": "O(n)"})
    b.step("The order stays", "Whatever is deleted: from left to right, the numbers are always sorted.")


@method("Tree traversals", r"(?:(?:in|pre|post)[- ]?order|level[- ]?order)(?:,? (?:and )?(?:(?:in|pre|post)[- ]?order|level[- ]?order))*(?: tree)?(?: traversals?)?|(?:binary )?tree traversals?|traversals? of (?:a )?(?:binary )?tree")
def traversals(b: Board, ask: Ask) -> None:
    root, net, values = _tree(b, ask, [50, 30, 70, 20, 40, 60, 80], most=9)
    b.box("out", 40, 262, WIDTH - 80, 42, "", "head")
    ways = {
        "in": ("In-order", "first the left side, then the node, then the right side"),
        "pre": ("Pre-order", "first the node, then the left side, then the right side"),
        "post": ("Post-order", "first both sides, and the node last"),
        "level": ("Level order", "floor by floor, from the left to the right"),
    }

    def walk(node: _Node | None, way: str) -> list[float]:
        if node is None:
            return []
        left, right = walk(node.left, way), walk(node.right, way)
        return [*left, node.value, *right] if way == "in" else [node.value, *left, *right] if way == "pre" else [*left, *right, node.value]

    asked = [w for w in ways if ask.has(rf"{w}[- ]?order")] or (["in", "pre", "post", "level"])
    for way in asked:
        title, rule = ways[way]
        depths = _depths(root)
        order = sorted((n.value for n in root), key=lambda v: next(d for n, d in depths.items() if n.value == v)) if way == "level" else walk(root, way)
        b.remove("o*")
        b.box("out", 40, 262, WIDTH - 80, 42, "", "head")
        net.tone("", *order)
        b.step(title, f"{title} means: {rule}.")
        for i, value in enumerate(order):
            b.box(f"o{i}", 52 + i * 74, 267, 66, 32, number(value), "soft")
            net.look(value)
            b.step(title, f"{'First' if not i else 'Then'} {number(value)}. So far: {listed(order[: i + 1])}.", minor=len(asked) > 1 and 0 < i < len(order) - 1)
            net.tone("done", value)
    b.step("What it is good for", "In-order gives the numbers sorted. Pre-order copies a tree, post-order deletes one, and level order goes floor by floor.")


def _heap_places(count: int, y: float = 40, down: float = 60) -> list[tuple[float, float]]:
    places = []
    for i in range(count):
        depth = (i + 1).bit_length() - 1
        width = 2**depth
        places.append((WIDTH / 2 + ((i + 1 - width + 0.5) / width - 0.5) * 520, y + depth * down))
    return places


class _Heap:
    """A heap as a tree, and below it as the array in which it is really stored."""

    def __init__(self, b: Board, values: list, most: bool) -> None:
        self.b, self.values, self.most, self.net = b, values, most, Net(b, r=20)
        self.names = list(range(len(values)))
        self.places = _heap_places(max(len(values) + 1, 7))
        self.row_y = self.places[len(values) - 1][1] + 44 if values else 200
        self.done: list = []
        self.draw()

    def draw(self) -> None:
        b, n = self.b, len(self.values)
        for name in [x for x in b.now if x.startswith("e:")]:
            b.remove(name)
        for i in range(n):
            self.net.dot(self.names[i], *self.places[i], self.values[i])
        for i in range(1, n):
            self.net.link(self.names[(i - 1) // 2], self.names[i])
        size = min(52, 640 / max(n + len(self.done), 1) - 8)
        left = WIDTH / 2 - (n + len(self.done)) * (size + 8) / 2
        for i, value in enumerate([*self.values, *self.done]):
            b.box(f"a{i}", left + i * (size + 8), self.row_y, size, 32, value, "done" if i >= n else "")

    def look(self, *places: int, tone: str = "active") -> None:
        self.net.look(*(self.names[i] for i in places), tone=tone)
        self.b.look(*(f"a{i}" for i in places), tone=tone)

    def swap(self, i: int, j: int) -> None:
        for kept in (self.values, self.names):
            kept[i], kept[j] = kept[j], kept[i]
        self.draw()

    def above(self, a: float, b: float) -> bool:
        return a > b if self.most else a < b

    def down(self, i: int, title: str, minor: bool = False) -> None:
        """Let a value sink until both children are in order."""
        while True:
            best = i
            for child in (2 * i + 1, 2 * i + 2):
                if child < len(self.values) and self.above(self.values[child], self.values[best]):
                    best = child
            if best == i:
                return
            low, high = self.values[i], self.values[best]
            self.swap(i, best)
            self.look(i, best)
            self.b.step(title, f"{high} is {'bigger' if self.most else 'smaller'} than {low}, so they swap. {low} sinks down.", minor=minor)
            i = best


@method("Heap", r"(?:(?:max|min|binary)[- ]?)?(?<!stack vs )(?<!stack and )heap(?:s|ify)?(?! memory)(?: data structure| insert\w*| operations?| property)?|priority queues?")
def heap(b: Board, ask: Ask) -> None:
    most = not ask.has(r"min[- ]?heap")
    values = ask.numbers([20, 15, 12, 7, 9], most=9)
    word = "biggest" if most else "smallest"
    begin: list = []
    for v in values:
        heapq.heappush(begin, -v if most else v)
    h = _Heap(b, [-v if most else v for v in begin], most)
    b.step("The boss is on top", f"In a {'max' if most else 'min'}-heap, every parent is {'bigger' if most else 'smaller'} than its children. So the {word} number is always on top.")
    new = ask.number("insert|add|push", (max(values) - 1) if most else max(1, min(values) - 1))
    h.values.append(new)
    h.names.append(len(values))
    h.draw()
    i = len(h.values) - 1
    h.look(i)
    b.step(f"Insert {new}", f"{new} starts at the first free place at the bottom.")
    while i and h.above(h.values[i], h.values[(i - 1) // 2]):
        up = (i - 1) // 2
        other = h.values[up]
        h.swap(i, up)
        h.look(up)
        b.step("It climbs up", f"{new} is {'bigger' if most else 'smaller'} than its parent {other}, so they swap.")
        i = up
    h.look(0, tone="warn")
    top = h.values[0]
    b.step(f"Take out the {word}", f"The {word} one is on top: {top}. We take it, and nobody has to search.")
    last = len(h.values) - 1
    h.swap(0, last)
    h.values.pop()
    b.remove(h.net.name(h.names.pop()), f"a{last}")
    h.draw()
    h.look(0)
    b.step("The last one fills the gap", f"{h.values[0]} from the bottom comes to the top. That is only for a moment.")
    h.down(0, "It sinks down")
    b.result({"Look at the top": "O(1)", "Insert, take out": "O(log n)", "Used for": "priority queues"})
    b.step("In order again", "The tree is stored in a simple array: the children of place i are at 2i + 1 and 2i + 2.")


@method("Heap sort", r"heap ?sort\w*", "sorting")
def heap_sort(b: Board, ask: Ask) -> None:
    values = ask.numbers([4, 10, 3, 5, 1, 8], most=10)
    h = _Heap(b, list(values), True)
    b.step("A tree in an array", "We read the list as a tree. First we make it a heap, in which every parent is bigger than its children.")
    for i in range(len(values) // 2 - 1, -1, -1):
        h.down(i, "Make a heap")
    h.look(0)
    b.step("The heap is ready", f"Now the biggest number, {h.values[0]}, is on top.")
    for _ in range(len(values) - 1):
        last, top = len(h.values) - 1, h.values[0]
        h.swap(0, last)
        h.done.insert(0, h.values.pop())
        b.remove(h.net.name(h.names.pop()))
        h.draw()
        h.look(0)
        b.step(f"{top} is in place", f"{top} goes to the end of the list and stays there. {h.values[0]} comes to the top.")
        h.down(0, "Put it in order", minor=True)
    b.remove(h.net.name(h.names.pop()))
    h.done.insert(0, h.values.pop())
    h.draw()
    b.result({"Best": "O(n log n)", "Worst": "O(n log n)", "Extra memory": "none"})
    b.step("Sorted", "Always fast, and it needs no extra memory.")


def _height(node: _Node | None) -> int:
    return 1 + max(_height(node.left), _height(node.right)) if node else 0


@method("AVL tree", r"avl(?: trees?)?(?: rotations?| insert\w*)?|(?:self[- ])?balanc(?:ed|ing) (?:binary )?(?:search )?trees?|tree rotations?")
def avl(b: Board, ask: Ask) -> None:
    values = list(dict.fromkeys(ask.numbers([10, 20, 30, 40, 50, 25], most=9)))
    net = Net(b, r=20)
    root: _Node | None = None
    turned: list[str] = []

    def right(node: _Node) -> _Node:
        up = node.left
        node.left, up.right = up.right, node
        return up

    def left(node: _Node) -> _Node:
        up = node.right
        node.right, up.left = up.left, node
        return up

    def fix(node: _Node | None, value: float) -> _Node | None:
        """Turn the lowest node that is out of balance on the way to the new value."""
        if node is None:
            return None
        if value < node.value:
            node.left = fix(node.left, value)
        elif value > node.value:
            node.right = fix(node.right, value)
        tilt = _height(node.left) - _height(node.right)
        if abs(tilt) < 2:
            return node
        side = node.left if tilt > 0 else node.right
        inner = value > side.value if tilt > 0 else value < side.value
        turned.append(f"{number(node.value)}: its {'left' if tilt > 0 else 'right'} side is two floors deeper than the other|{'double' if inner else 'single'}")
        if tilt > 0:
            if inner:
                node.left = left(side)
            return right(node)
        if inner:
            node.right = right(side)
        return left(node)

    count = 0
    for k, value in enumerate(values):
        root = _insert(root, value)
        _draw(b, net, root)
        net.look(value)
        b.step(f"Insert {value}", f"{value} is the root." if not k else f"{value} goes to its place, as in every search tree.")
        turned.clear()
        root = fix(root, value)
        if turned:
            count += 1
            where, how = turned[0].split("|")
            before = where.split(":")[0]
            net.look(before if before in net.at else float(before), tone="bad")
            for v in net.at:
                if number(v) == before:
                    net.look(v, tone="bad")
            b.step("Out of balance", f"Look at {where}.")
            _draw(b, net, root)
            b.step("Rotate", f"A {how} rotation lifts the middle one up. Now both sides are about equally deep again.")
    b.result({"Rotations here": count, "Find, insert": "O(log n), always"})
    b.step("Never lopsided", "Because the tree repairs itself after every change, searching stays fast even with sorted numbers.")


@method("Trie", r"tries?(?: data structure| insert\w*| search)?|prefix trees?|autocomplete")
def trie(b: Board, ask: Ask) -> None:
    import re

    said = [w.upper() for w in re.findall(r"\b[A-Z]{2,6}\b|[\"']([a-z]{2,6})[\"']", ask.raw) if w]
    words = list(dict.fromkeys(said))[:5] if len(said) > 1 else ["CAR", "CAT", "CARD", "DOG", "DO"]
    children: dict[str, list[str]] = {"": []}
    net = Net(b, r=18)

    def draw() -> None:
        for name in [n for n in b.now if n.startswith("e:")]:
            b.remove(name)
        for node, (x, y) in spread(tree_places(children, ""), top=36, down=56).items():
            net.dot(node, x, y, node[-1:] or "•", "done" if node in full else "")
        for node, below in children.items():
            for child in below:
                net.link(node, child)

    full: set[str] = set()
    draw()
    b.step("Words that begin alike", "A trie stores words letter by letter. Words with the same beginning share the same way.")
    for word in words:
        new = 0
        for i in range(1, len(word) + 1):
            if word[:i] not in children:
                children[word[:i]] = []
                children[word[: i - 1]].append(word[:i])
                new += 1
        full.add(word)
        draw()
        net.look(*(word[:i] for i in range(1, len(word) + 1)))
        shared = len(word) - new
        b.step(f"Insert {word}", f"{'The first ' + str(shared) + ' letters are there already. ' if shared > 1 else 'The first letter is there already. ' if shared else ''}{new or 'No'} new letter{'s' if new != 1 else ''}. The last one is marked as the end of a word.")
    begin = max((w[:2] for w in words), key=lambda p: sum(w.startswith(p) for w in words))
    net.look(*(n for n in children if n.startswith(begin)), tone="soft")
    net.look(begin[:1], begin)
    b.step(f"What begins with {begin}?", f"Follow {begin}. Everything below it fits: {listed(sorted(w for w in words if w.startswith(begin)))}.")
    b.result({"Find a word": "O(length of the word)", "Used for": "autocomplete, spelling"})
    b.step("Good for typing help", "It does not matter how many words there are. Only the length of the word counts.")


@method("Huffman coding", r"huffman(?: coding| codes?| trees?| encoding| algorithm| compression)*")
def huffman(b: Board, ask: Ask) -> None:
    word = ask.word("ABRACADABRA", most=20, least=4).upper().replace(" ", "")
    count = Counter(word)
    if not 2 <= len(count) <= 7:
        word, count = "ABRACADABRA", Counter("ABRACADABRA")
    parts = [(n, i, letter) for i, (letter, n) in enumerate(sorted(count.items(), key=lambda c: (c[1], c[0])))]
    children: dict[str, list[str]] = {letter: [] for _, _, letter in parts}
    amount = {letter: n for n, _, letter in parts}
    net = Net(b, r=20)
    order = [letter for _, _, letter in parts]

    def draw(names: list[str]) -> None:
        for name in [n for n in b.now if n.startswith("e:")]:
            b.remove(name)
        trees, at = [], 0.0
        for name in names:
            places = tree_places(children, name)
            trees.append((places, at))
            at += max(x for x, _ in places.values()) + 1.15
        step = min(92.0, 660 / max(at - 1, 1))
        depth = max(d for places, _ in trees for _, d in places.values())
        for places, start in trees:
            low = max(d for _, d in places.values())
            for node, (x, d) in places.items():
                net.dot(node, WIDTH / 2 - (at - 1.15) * step / 2 + (start + x) * step, 44 + (depth - low + d) * 58, f"{node}{amount[node]}" if len(node) == 1 else amount[node])
        for name in names:
            for node in tree_places(children, name):
                for bit, child in enumerate(children[node]):
                    net.link(node, child, str(bit) if len(names) == 1 else "")

    draw(order)
    b.step("Count the letters", f"How often is each letter in {word}? Frequent letters shall get short codes.")
    fresh = len(parts)
    heapq.heapify(parts)
    while len(parts) > 1:
        (n1, _, first), (n2, _, second) = heapq.heappop(parts), heapq.heappop(parts)
        new = first + second
        children[new], amount[new] = [first, second], n1 + n2
        heapq.heappush(parts, (n1 + n2, fresh, new))
        fresh += 1
        order = [name for name in order if name not in (first, second)] + [new]
        draw(order)
        net.look(new)
        net.look(first, second, tone="soft")
        b.step(f"{n1} + {n2} = {n1 + n2}", "The two rarest ones are tied together. Their numbers are added up.")
    codes: dict[str, str] = {}

    def read(node: str, code: str) -> None:
        if len(node) == 1:
            codes[node] = code
        for bit, child in enumerate(children[node]):
            read(child, code + str(bit))

    read(parts[0][2], "")
    net.tone("done", *codes)
    short = sorted(codes.items(), key=lambda c: (len(c[1]), c[1]))
    b.step("Read the codes", f"Go down from the top: left is 0, right is 1. {listed(f'{letter} = {code}' for letter, code in short)}.")
    bits = sum(count[letter] * len(code) for letter, code in codes.items())
    b.result({"Before": f"{len(word) * 8} bits", "After": f"{bits} bits", "Used in": "ZIP, JPEG, MP3"})
    b.step("Much smaller", f"{word} needs {bits} bits instead of {len(word) * 8}. And no code is the beginning of another one, so nothing gets mixed up.")


@method("Recursion: factorial", r"recursi(?:on|ve function)s?(?: factorial| call stack)?|factorial(?: recursion| using recursion| function)?|call stack")
def recursion(b: Board, ask: Ask) -> None:
    n = int(ask.number(r"n|factorial|of|fact", 4, 2, 7))

    def frame(k: int, text: str, tone: str = "") -> None:
        depth = n - k
        b.box(f"f{k}", 210 + depth * 26, 30 + depth * 44, 300, 38, text, tone)

    b.text("title", 380, 18, "every call waits for the next one", "soft", 13)
    for k in range(n, 0, -1):
        frame(k, f"fact({k}) = {k} × fact({k - 1})" if k > 1 else "fact(1) = 1")
        b.look(f"f{k}")
        b.step(f"Call fact({k})", f"To know fact({k}), we need fact({k - 1}). So the function calls itself with a smaller number." if k > 1 else "This is the smallest case. The answer is 1, and no more call is needed.")
    result = 1
    for k in range(1, n + 1):
        result *= k
        frame(k, f"fact({k}) = {k} × {result // k} = {result}" if k > 1 else "fact(1) = 1", "done")
        b.step(f"fact({k}) = {result}", f"Now the call fact({k}) can finish. It gives back {result}." + (" That is the answer." if k == n else ""))
    b.result({"Result": f"{n}! = {result}", "Calls": n, "Memory": "O(n) for the waiting calls"})
    b.step("Two things it needs", "A smallest case where it stops, and a step that makes the problem smaller. Without the first one, it never ends.")


@method("Fibonacci with recursion", r"fibonacci(?: recursion| recursive| tree| memoi[sz]ation| dynamic programming| series| sequence| numbers?)*|memoi[sz]ation")
def fibonacci(b: Board, ask: Ask) -> None:
    n = int(ask.number(r"n|fib|of|for", 5, 3, 6))
    children: dict[str, list[str]] = {}
    value: dict[str, int] = {}

    def grow(name: str, k: int) -> None:
        value[name] = k
        children[name] = []
        if k > 1:
            for idx, below in enumerate((k - 1, k - 2)):
                child = f"{name}{idx}"
                children[name].append(child)
                grow(child, below)

    grow("r", n)
    fib = [0, 1]
    while len(fib) <= n:
        fib.append(fib[-1] + fib[-2])
    net = Net(b, r=17)
    places = spread(tree_places(children, "r"), top=30, down=52)
    for node, (x, y) in places.items():
        net.dot(node, x, y, f"f{value[node]}", "faint")
    for node, below in children.items():
        for child in below:
            net.link(node, child, tone="faint")
    net.tone("active", "r")
    b.step("Two calls each time", f"Each Fibonacci number is the sum of the two before it. To get f{n}, the function calls itself twice.")
    for k in range(n - 1, -1, -1):
        same = [node for node in value if value[node] == k]
        net.tone("soft", *same)
        net.look(*same, tone="active" if len(same) == 1 else "bad")
        b.step(f"f{k}: {len(same)} time{'s' if len(same) > 1 else ''}", f"f{k} is calculated {len(same)} times, although the result is always {fib[k]}." if len(same) > 1 else f"f{k} is needed once.")
    calls = len(value)
    seen: set[int] = set()

    def keep(node: str) -> None:
        if value[node] in seen:
            net.tone("done", node)
            for child in children[node]:
                hide(child)
            return
        for child in children[node]:
            keep(child)
        seen.add(value[node])
        net.tone("soft", node)

    def hide(node: str) -> None:
        b.remove(net.name(node), *(net.edge(node, c) for c in children[node]))
        for parent, below in children.items():
            if node in below:
                b.remove(net.edge(parent, node))
        for child in children[node]:
            hide(child)

    keep("r")
    left = sum(net.name(node) in b.now for node in value)
    b.step("Remember the results", "If every result is written down once, the green ones are only looked up. Whole branches disappear.")
    b.result({"Calls before": calls, "Calls now": left, "Time": "O(2ⁿ) → O(n)", f"f{n}": fib[n]})
    b.step("Dynamic programming", f"{left} calls instead of {calls}. Writing down results that are needed again is called memoization.")


@method("Tower of Hanoi", r"towers? of hanoi|hanoi(?: towers?)?")
def hanoi(b: Board, ask: Ask) -> None:
    n = int(ask.number(r"n|with|hanoi|for", 3, 2, 5))
    floor, pegs = 230, [150, 380, 610]
    for i, x in enumerate(pegs):
        b.line(f"peg{i}", x, 60, x, floor)
        b.text(f"t{i}", x, floor + 24, "ABC"[i], "soft")
    b.line("floor", 40, floor, 720, floor)
    on: list[list[int]] = [list(range(n, 0, -1)), [], []]

    def draw() -> None:
        for i, discs in enumerate(on):
            for k, disc in enumerate(discs):
                w = 56 + disc * 26
                b.box(f"d{disc}", pegs[i] - w / 2, floor - (k + 1) * 27, w, 25, disc, round=9)

    draw()
    b.step("The puzzle", f"All {n} discs shall go from A to C. Only one at a time, and never a bigger one on a smaller one.")
    count = 0

    def move(k: int, start: int, to: int, by: int) -> None:
        nonlocal count
        if not k:
            return
        move(k - 1, start, by, to)
        on[to].append(on[start].pop())
        count += 1
        draw()
        b.look(f"d{k}")
        say = "The biggest one goes to C. It never has to move again." if k == n else f"Disc {k} goes from {'ABC'[start]} to {'ABC'[to]}."
        b.step(f"Move {count}", say, minor=k < n and count > 8)
        move(k - 1, by, to, start)

    move(n, 0, 2, 1)
    b.tone("done", *(f"d{k + 1}" for k in range(n)))
    b.result({"Moves": count, "In general": "2ⁿ − 1"})
    b.step("Done", f"{count} moves for {n} discs. The trick: first move all smaller ones away, then the biggest, then the smaller ones back on it.")


@method("N queens", r"(?:n|\d|eight|four)[- ]?queens?(?: problem| puzzle)?|backtracking(?: algorithm)?|queens puzzle")
def queens(b: Board, ask: Ask) -> None:
    import re

    found = re.search(r"\b(\d)[- ]?queens?", ask.text)
    n = min(6, max(4, int(found[1]) if found else 4))
    size = min(52, 250 / n)
    left = (WIDTH - n * size) / 2
    for r in range(n):
        for c in range(n):
            b.box(f"c{r},{c}", left + c * size, 20 + r * size, size, size, "", "head" if (r + c) % 2 else "")
    b.step("The question", f"Can {n} queens stand on this board so that none can take another one? Not in one line, and not diagonally.")
    placed: list[int] = []
    tried = back = 0

    def hits(r: int, c: int) -> int | None:
        return next((q for q, at in enumerate(placed) if at == c or abs(at - c) == r - q), None)

    def put(r: int) -> bool:
        nonlocal tried, back
        if r == n:
            return True
        for c in range(n):
            tried += 1
            bad = hits(r, c)
            b.dot(f"q{r}", left + (c + 0.5) * size, 20 + (r + 0.5) * size, "♛", "active", size * 0.38)
            if bad is not None:
                b.look(f"q{r}", f"q{bad}", tone="bad")
                b.step(f"Row {r + 1}", f"Not here: the queen in row {bad + 1} could take it.", minor=True)
                continue
            placed.append(c)
            b.tone("soft", f"q{r}")
            b.look(f"q{r}", tone="done")
            b.step(f"Row {r + 1}", "This place is safe, so we go on with the next row." if r < n - 1 else "This place is safe as well!", minor=tried > 30)
            if put(r + 1):
                return True
            placed.pop()
            back += 1
            b.look(f"q{r}", tone="warn")
            b.step("Go back", f"The next row has no safe place. So the queen in row {r + 1} was wrong, and has to move on.")
        b.remove(f"q{r}")
        return False

    put(0)
    b.tone("done", *(f"q{r}" for r in range(n)))
    b.result({"Places tried": tried, "Steps back": back})
    b.step("Solved", "Try, and if it does not work, go one step back. This is called backtracking, and solves sudokus as well.")


@method("Segment tree", r"segment trees?(?: range (?:query|sum))?|range sum quer(?:y|ies)")
def segment_tree(b: Board, ask: Ask) -> None:
    values = ask.numbers([2, 5, 1, 4, 9, 3, 7, 6], most=8)
    values = (values + [0] * 8)[: 4 if len(values) <= 4 else 8]
    n = len(values)
    children: dict[tuple[int, int], list[tuple[int, int]]] = {}

    def split(low: int, high: int) -> None:
        middle = (low + high) // 2
        children[low, high] = [(low, middle), (middle + 1, high)] if low < high else []
        for part in children[low, high]:
            split(*part)

    split(0, n - 1)
    net = Net(b, r=22)
    places = spread(tree_places(children, (0, n - 1)), top=36, down=64)
    depth = {part: 0 for part in children}
    for part in sorted(children, key=lambda p: p[0] - p[1], reverse=False):
        for child in children[part]:
            depth[child] = depth[part] + 1
    for i in range(n):
        net.dot((i, i), *places[i, i], values[i], "soft")
        b.text(f"i{i}", places[i, i][0], places[i, i][1] + 38, i, "faint", 12)
    b.step("The numbers are the leaves", "We want to add up any part of this list quickly, and change numbers in between.")
    for level in range(max(depth.values()) - 1, -1, -1):
        parts = [p for p in children if depth[p] == level]
        for part in parts:
            net.dot(part, *places[part], sum(values[part[0] : part[1] + 1]))
            for child in children[part]:
                net.link(part, child)
        net.look(*parts)
        b.step("Add up in pairs", "Every node holds the sum of its two children." if level else f"The root holds the sum of everything: {sum(values)}.")
    low, high = 2, n - 2
    used: list[tuple[int, int]] = []

    def ask_for(part: tuple[int, int]) -> None:
        if high < part[0] or part[1] < low:
            return
        if low <= part[0] and part[1] <= high:
            used.append(part)
            return
        for child in children[part]:
            ask_for(child)

    ask_for((0, n - 1))
    net.look(*used, tone="done")
    sums = [sum(values[p[0] : p[1] + 1]) for p in used]
    b.step(f"Sum from {low} to {high}", f"Only {len(used)} nodes are needed: {' + '.join(map(str, sums))} = {sum(sums)}.")
    b.result({"Sum of a part": "O(log n)", "Change a number": "O(log n)"})
    b.step("Fast in both ways", "When a number changes, only the nodes above it have to be corrected.")


@method("Minimax", r"mini?[- ]?max(?: algorithm| game tree)?|game trees?|alpha[- ]beta(?: pruning)?")
def minimax(b: Board, ask: Ask) -> None:
    leaves = (ask.numbers([3, 5, 2, 9, 1, 8, 6, 4], most=8, least=8) + [0] * 8)[:8]
    children: dict[str, list[str]] = {"r": ["r0", "r1"], "r0": ["r00", "r01"], "r1": ["r10", "r11"]}
    children |= {f"r{a}{c}": [f"r{a}{c}{d}" for d in "01"] for a in "01" for c in "01"}
    ends = [f"r{a}{c}{d}" for a in "01" for c in "01" for d in "01"]
    net = Net(b, r=20)
    places = spread(tree_places(children, "r"), top=36, down=64, left=130)
    value = dict(zip(ends, leaves, strict=True))
    for node, at in places.items():
        net.dot(node, *at, value.get(node, ""))
    for node, below in children.items():
        for child in below:
            net.link(node, child)
    for depth, who in enumerate(("I choose", "you choose", "I choose", "points for me")):
        b.text(f"w{depth}", 20, 41 + depth * 64, who, "soft", 13, "left")
    b.step("Think ahead", "Each line is a possible move. At the bottom we see how many points I get in the end.")
    for depth, best, who in ((2, max, "I take the bigger one"), (1, min, "You leave me the smaller one"), (0, max, "I take the bigger one")):
        nodes = [n for n in places if len(n) == depth + 1]
        for node in nodes:
            value[node] = best(value[c] for c in children[node])
            net.dot(node, *places[node], value[node])
        net.look(*nodes)
        for node in nodes:
            b.look(net.edge(node, next(c for c in children[node] if value[c] == value[node])))
        b.step("My turn" if best is max else "Your turn", f"{who} of both.")
    way, node = ["r"], "r"
    while node in children:
        node = next(c for c in children[node] if value[c] == value[node])
        way.append(node)
    net.tone("done", *way)
    b.tone("done", *(net.edge(x, y) for x, y in zip(way, way[1:], strict=False)))
    b.result({"Best result": value["r"], "Time": "O(moves ^ depth)"})
    b.step("The best move", f"If both play well, I get {value['r']} points. So I choose the green way. Chess programs think like this.")


@method("All subsets", r"(?:all |generate |generating )?(?:subsets|power ?set)(?: generation)?")
def subsets(b: Board, ask: Ask) -> None:
    letters = list("ABC")
    children: dict[str, list[str]] = {"": []}
    for depth in range(3):
        for node in [n for n in children if len(n) == depth]:
            children[node] = [f"{node}1", f"{node}0"]
            children |= {f"{node}1": [], f"{node}0": []}
    net = Net(b, r=22)
    places = spread(tree_places(children, ""), top=34, down=66)

    def name(node: str) -> str:
        return "".join(letter for letter, bit in zip(letters, node, strict=False) if bit == "1") or "∅"

    net.dot("", *places[""], "∅")
    b.step("Take it or leave it", "How many groups can be made out of A, B and C? For each one there are two ways: with it or without it.")
    for depth, letter in enumerate(letters):
        for node in [n for n in children if len(n) == depth]:
            for child, word in zip(children[node], ("with", "without"), strict=True):
                net.dot(child, *places[child], name(child))
                net.link(node, child, word if depth < 2 else "")
        new = [n for n in children if len(n) == depth + 1]
        net.look(*new)
        b.step(f"With or without {letter}", f"Every group is split in two. Now there are {len(new)}.")
    net.tone("done", *(n for n in children if len(n) == 3))
    b.result({"Groups": 8, "In general": "2ⁿ"})
    b.step("All of them", "Three things make 2 · 2 · 2 = 8 groups. With 20 things, it is more than a million.")


@method("Union find", r"union[- ]find|disjoint[- ]sets?(?: union)?|dsu")
def union_find(b: Board, ask: Ask) -> None:
    net = Net(b, r=20, arrows=True)
    parent = {i: i for i in range(1, 8)}

    def draw() -> None:
        for name in [n for n in b.now if n.startswith("e:")]:
            b.remove(name)
        at = 0.0
        for root in [i for i in parent if parent[i] == i]:
            below: dict[int, list[int]] = {i: [k for k in parent if parent[k] == i and k != i] for i in parent}
            places = tree_places(below, root)
            for node, (x, depth) in places.items():
                net.dot(node, 80 + (at + x) * 88, 50 + depth * 74)
            at += max(x for x, _ in places.values()) + 1
        for node, up in parent.items():
            if node != up:
                net.link(node, up)

    def root_of(node: int) -> int:
        while parent[node] != node:
            node = parent[node]
        return node

    draw()
    b.step("Everybody alone", "At first, each number is a group of its own. An arrow will always lead to the leader of a group.")
    for a, c in ((1, 2), (3, 4), (2, 3), (5, 6)):
        first, second = root_of(a), root_of(c)
        parent[second] = first
        draw()
        net.look(first)
        net.look(second, tone="soft")
        b.step(f"Join {a} and {c}", f"The leader of {c} is {second}. Now {second} follows {first}, and both groups are one.")
    net.look(4, 3, tone="soft")
    net.look(root_of(4))
    b.step("Are 4 and 2 together?", f"Follow the arrows: 4 leads to {root_of(4)}, and 2 leads to {root_of(2)}. It is the same leader, so yes.")
    parent[4] = root_of(4)
    draw()
    net.look(4, tone="done")
    b.step("A shortcut", "On the way we make the path shorter: 4 now points straight to the leader. The next question is faster.")
    b.result({"Join, find": "almost O(1)", "Used for": "Kruskal, networks"})
    b.step("Who belongs to whom", "It answers one question very fast: are these two connected?")


@method("B-tree", r"b[- +]?\+? ?trees?(?: insert\w*| index)?|database index\w*")
def b_tree(b: Board, ask: Ask) -> None:
    values = list(dict.fromkeys(ask.numbers([10, 20, 5, 30, 15, 25, 40, 35], most=10)))
    root: list = [[], []]  # keys and children
    splits = 0

    def draw(looked: float | None = None) -> None:
        b.remove("k*", "e*")
        levels, line = [], [root]
        while line:
            levels.append(line)
            line = [c for node in line for c in node[1]]
        at: dict[int, tuple[float, float]] = {}
        for depth, nodes in enumerate(levels):
            widths = [len(node[0]) * 44 + 34 for node in nodes]
            x = (WIDTH - sum(widths) + 34) / 2
            for node, w in zip(nodes, widths, strict=True):
                at[id(node)] = (x + (w - 34) / 2, 40 + depth * 88)
                for k, key in enumerate(node[0]):
                    b.box(f"k{number(key)}", x + k * 44, 40 + depth * 88, 42, 36, number(key), "active" if key == looked else "")
                x += w
        for nodes in levels:
            for node in nodes:
                for i, child in enumerate(node[1]):
                    (x, y), (x2, y2) = at[id(node)], at[id(child)]
                    x += (i - len(node[0]) / 2) * 44
                    b.line(f"e{node[0][0]}-{i}", x, y + 38, x2, y2 - 3)

    def insert(node: list, value: float) -> tuple | None:
        nonlocal splits
        keys, below = node
        at = sum(k < value for k in keys)
        if below:
            up = insert(below[at], value)
            if not up:
                return None
            key, right = up
            keys.insert(at, key)
            below.insert(at + 1, right)
        else:
            keys.insert(at, value)
        if len(keys) < 3:
            return None
        splits += 1
        right = [keys[2:], below[2:]]
        key = keys[1]
        node[0], node[1] = keys[:1], below[:2]
        return key, right

    for k, value in enumerate(values):
        before = splits
        up = insert(root, value)
        if up:
            root = [[up[0]], [root, up[1]]]
        draw(value)
        if splits > before:
            b.step(f"Insert {value}", "The box would have three numbers. So it is split, and the middle one moves up.")
        else:
            b.step(f"Insert {value}", f"{value} goes into the box where it belongs. There is still room." if k else "Every box has room for two numbers.")
    draw()
    b.result({"Find, insert": "O(log n)", "Boxes split": splits, "Used for": "databases, file systems"})
    b.step("Wide and flat", "A real one has hundreds of numbers in a box. So three or four reads from the disk find one row among millions.")
