"""A research that always goes the same way, for the browser tests and the pictures of the app."""

import asyncio
import json
import re
from typing import Any

from harnass.providers.base import ProviderRequest
from tests.fakes.research import FakeWeb, kind_of, quoting

QUESTION = "Tell me about balanced search trees and their use in practice"
BALANCED = "What does it mean for a search tree to be balanced?"
ROTATE = "How does a search tree keep its balance when items are added or removed?"
DATABASES = "Which trees do databases and file systems use today?"
LIBRARIES = "Which balanced trees are used in common programming libraries?"

_POSTGRES = (
    "PostgreSQL documentation: Index Types",
    "# Index Types\n\nPostgreSQL provides several index types, and each one uses a different algorithm. "
    "By default, the CREATE INDEX command creates B-tree indexes, which fit the most common situations. "
    "B-trees can handle equality and range queries on data that can be sorted into some ordering.\n",
)
_BTRFS = (
    "Introduction to Btrfs",
    "# Btrfs\n\nBtrfs is a copy on write file system for Linux. Internally, Btrfs stores all of its metadata "
    "in B-trees, which are copied on every write. This makes snapshots cheap, and it lets the file system "
    "check what it reads from the disk.\n",
)
_TREEMAP = (
    "TreeMap (Java SE 21)",
    "# Class TreeMap\n\nTreeMap is a Red-Black tree based NavigableMap implementation. The map is sorted "
    "according to the natural ordering of its keys, or by a comparator that is given when the map is made.\n",
)
_BALANCE_PAGES = {
    "https://en.wikipedia.org/wiki/Self-balancing_binary_search_tree": (
        "Self-balancing binary search tree - Wikipedia",
        "A self-balancing binary search tree keeps its height small when items are added or removed. "
        "After a change, a rotation moves a child up and its parent down, and the order of the items stays.",
    )
}
_DATABASE_PAGES = {
    "https://www.postgresql.org/docs/current/indexes-types.html": _POSTGRES,
    "https://btrfs.readthedocs.io/en/latest/Introduction.html": _BTRFS,
}
_LIBRARY_PAGES = {"https://docs.oracle.com/en/java/javase/21/docs/api/java.base/java/util/TreeMap.html": _TREEMAP}

PROBLEM = "A train travels 150 km in 2.5 hours. How long does it take for 240 km at the same speed?"
_WAYS = ["Find the speed first, then the time.", "Compare the two distances."]
_STEPS = {
    _WAYS[0]: [("The speed is distance over time.", "150/2.5"), ("Then the time for 240 km.", "240/s1")],
    _WAYS[1]: [("The second distance is longer by this factor.", "240/150"), ("The time grows alike.", "2.5*s1")],
}

_SHORT_ANSWERS = {
    BALANCED: "All paths from the root are about equally long.",
    ROTATE: "It rotates nodes.",
    DATABASES: ["B-trees.", "Hash tables.", "Red-black trees."],
    LIBRARIES: ["Red-black trees.", "AVL trees.", "Skip lists."],
}
_KNOWN = {
    BALANCED: "A search tree is balanced when no path from the root to a leaf is much longer than the others. "
    "Its height then stays small, so finding, adding and removing stay fast even with very many items.",
    ROTATE: "After a change the tree looks at the nodes on the way back to the root. Where one side has grown "
    "too tall, a **rotation** moves a child up and its parent down, which keeps the order of the items.",
}
_CHECKED = {
    BALANCED: ("A balanced search tree keeps its height small.", "keeps its height small when items are added or removed"),
    ROTATE: ("A rotation moves a child up and its parent down.", "a rotation moves a child up and its parent down"),
}
_FACTS = (
    (
        "PostgreSQL creates B-tree indexes by default.",
        "the CREATE INDEX command creates B-tree indexes",
    ),
    ("Btrfs stores all of its metadata in B-trees.", "Btrfs stores all of its metadata in B-trees"),
    ("Every database uses AVL trees.", "every database uses AVL trees"),  # not on the page: it gets dropped
    ("TreeMap is a Red-Black tree.", "TreeMap is a Red-Black tree based NavigableMap implementation"),
)


def _asked(prompt: str) -> str:
    return next((q for q in _SHORT_ANSWERS if q in prompt), "")


def research_answer(request: ProviderRequest) -> str | None:
    """Answer one small job of a research, or nothing if the request is not one."""
    prompt = request.messages[-1]["content"]
    if not isinstance(prompt, str):  # a chat message with pictures is a list
        return None
    kind = kind_of(request)
    if kind == "chat":
        return None
    part = _asked(prompt)
    if kind in ("gaps", "ideas", "closest", "judge"):
        return json.dumps(_idea_step(kind, prompt))
    if kind == "problem":
        given = [("distance", "150", "km"), ("time", "2.5", "hours"), ("new distance", "240", "km")]
        given = [{"name": n, "value": v, "unit": u} for n, v, u in given]
        return json.dumps({"given": given, "wanted": "the time", "unit": "hours", "needs": []})
    if kind == "ways":
        return json.dumps({"ways": _WAYS})
    if kind == "work":
        way = next(w for w in _WAYS if f"The way: {w}" in prompt)
        return json.dumps({"steps": [{"say": s, "calc": c} for s, c in _STEPS[way]], "answer": ""})
    if kind == "split":
        return json.dumps({"parts": [BALANCED, ROTATE, DATABASES, LIBRARIES]})
    if kind == "answer":
        short = _SHORT_ANSWERS.get(part, "I don't know")
        if isinstance(short, list):
            short = short[int(request.extra_body.get("seed", 1)) - 1]
        return json.dumps({"answer": short})
    if kind == "queries":
        words = {LIBRARIES: "java library balanced tree", DATABASES: "database file system B-tree"}
        return json.dumps({"queries": [words.get(part, "balanced tree rotation")]})
    if kind == "facts":
        shown = " ".join(prompt.split())
        about = [(f, q) for f, q in _FACTS if q in shown or (part == DATABASES and q.startswith("every"))]
        if part in _CHECKED:
            about = [_CHECKED[part]]
        return json.dumps(quoting(*about)(request))
    if kind == "compare":
        return json.dumps({"result": "same"})
    if kind == "knows":
        return json.dumps({"text": _KNOWN.get(part, "A rotation keeps the tree low.")})
    if kind == "write":
        lines = re.findall(r"^- (.+?)\.? (\[\d+\])$", prompt, re.MULTILINE)
        return json.dumps({"text": " ".join(f"{fact} {mark}." for fact, mark in lines)})
    lines = re.findall(r"((?:A balanced|A rotation|PostgreSQL creates|TreeMap is)[^.]*?) (\[\d+\])", prompt)
    return json.dumps({"text": " ".join(f"{said} {mark}." for said, mark in dict.fromkeys(lines))})


IDEA_QUESTION = "Find new ideas for a project about balanced search trees"
_SEEN = "Show how a rotation keeps a balanced search tree low, with a picture of each step."
_OPEN = "Count the rotations of balanced search trees while words of a book are added."


def _idea_step(kind: str, prompt: str) -> dict[str, Any]:
    if kind == "gaps":
        passage = prompt.split("<<<PASSAGE 1", 1)[1].split("\n", 1)[1]
        quote = " ".join(passage.split()[:8])
        gap = "Few pages say how often a balanced tree has to rotate in real use."
        return {"gaps": [{"gap": gap, "passage": 1, "quote": quote}]}
    if kind == "ideas":
        return {"ideas": [{"idea": _SEEN, "gap": 1}, {"idea": _OPEN, "gap": 1}]}
    if kind == "closest":
        quote = "a rotation moves a child up and its parent down"
        if f"Idea: {_SEEN}" in prompt and quote in prompt:
            return {"verdict": "similar", "result": 1, "quote": quote}
        return {"verdict": "different", "result": 1, "quote": ""}
    return {
        "for": "It needs only one program and a free book.",
        "against": "The order of the words may matter more than their number.",
        "do": "Add the words of one book to an AVL tree and a red-black tree.",
        "measure": "The number of rotations in each.",
        "wrong_if": "Both trees rotate equally often.",
    }


class DemoWeb(FakeWeb):
    """Three pages. Reading one takes a moment, so that a research can be watched and stopped."""

    def __init__(self) -> None:
        super().__init__({**_BALANCE_PAGES, **_DATABASE_PAGES, **_LIBRARY_PAGES})
        self._begun: set[str] = set()

    def search(self, query: str, max_results: int) -> list[dict[str, Any]]:
        words = query.lower()
        wanted = _BALANCE_PAGES
        if "librar" in words or "java" in words:
            wanted = _LIBRARY_PAGES
        elif "database" in words or "file system" in words:
            wanted = _DATABASE_PAGES
        return [{"href": url, "title": title, "body": text[:200]} for url, (title, text) in wanted.items()]

    async def fetch(self, url: str) -> tuple[str, str]:
        # The part about databases is stopped while it reads, so there is time for that on a slow computer, too
        first = url in _DATABASE_PAGES and url not in self._begun
        self._begun.add(url)
        await asyncio.sleep(6 if first else 2)
        return await super().fetch(url)
