"""What is done on each of the twelve pages: about a hundred calls of the app's `browser` tool, as a model would make them.

`about` names what a step is about, for the judgement on Lightpanda. `proof` is a question to the page that has to be true
afterwards, so that a click that says "Clicked" and did nothing is found out. The full Chrome has to pass every proof. Where
it does not, the page or the step is wrong, and the report says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

TOPICS = ("text", "forms", "links", "console", "requests")


@dataclass(frozen=True)
class Step:
    action: str
    args: dict[str, Any] = field(default_factory=dict)
    about: str = ""  # one of TOPICS, or nothing for what Lightpanda does not claim
    proof: str = ""
    vision: bool = False  # as for a model that can see: the picture itself comes back
    limit: float = 30.0
    wrong: bool = False  # the call is wrong on purpose, and the right answer is a refusal or FAILED

    def as_expected(self, done: dict[str, Any]) -> bool:
        """Whether the full Chrome did what this step is made for. Only then does it say something about another engine."""
        if self.action == "assert":
            return done["ok"] and done["text"].startswith("FAILED" if self.wrong else "PASSED")
        return done["ok"] is not self.wrong and done.get("proof", True) is True


@dataclass(frozen=True)
class Page:
    """One of the twelve pages. `claimed` says whether Lightpanda's makers say that it can do this kind of page."""

    title: str
    steps: tuple[Step, ...]
    claimed: bool = True


def _said(node: str, text: str) -> str:
    return f"document.querySelector({node!r}).textContent.includes({text!r})"


def _s(action: str, about: str = "", proof: str = "", *, vision: bool = False, limit: float = 30.0, wrong: bool = False, **args: Any) -> Step:
    return Step(action, args, about, proof, vision, limit, wrong)


_TEXT = (
    _s("open", "text", "document.title === 'Plain text'", url="text.html"),
    _s("wait", "text", text="This line came a moment later.", ms=3000),
    _s("dom", "text"),
    _s("dom", "text", target="main"),
    _s("assert", "text", code="getComputedStyle(document.querySelector('.hidden')).display === 'none'"),
    _s("assert", code="1 + 1 === 3", wrong=True),
    _s("assert", code="nobody.home()", wrong=True),
    _s("styles", target="h1", value="color,font-size,display"),
    _s("scroll", "", "scrollY > 300", y=500),
    _s("scroll", "", "document.getElementById('end').getBoundingClientRect().top < innerHeight", target="#end"),
    _s("screenshot"),
    _s("screenshot", vision=True),
    _s("resize", "", "innerWidth === 390", width=390, height=800),
    _s("resize", "", "innerWidth === 1280", width=1280, height=720),
    _s("click", "links", "document.title === 'Second page'", target="Read the second page"),
    _s("back", "links", "document.title === 'Plain text'"),
    _s("forward", "links", "document.title === 'Second page'"),
    _s("reload", "links", "document.title === 'Second page'"),
    _s("click", "links", "location.pathname.endsWith('/text.html')", target="Back to the first page"),
    _s("click", "links", "location.hash === '#end'", target="To the end"),
    _s("new_tab", "links", "document.title === 'Second page'", url="text-2.html"),
    _s("tabs", "links"),
    _s("switch", "links", "document.title === 'Plain text'", value="1"),
    _s("close", "links", value="2"),
    _s("console", "console"),
    _s("network", "requests"),
    _s("close"),
)
_FORM = (
    _s("open", "forms", "document.title === 'Order tea'", url="form.html"),
    _s("dom", "forms"),
    _s("type", "forms", "document.getElementById('name').value === 'Ada'", target="#name", text="Ada"),
    _s("type", "forms", "document.getElementById('name').value === 'Grace' && document.activeElement.id === 'secret'", target="#name", text="Grace", key="Tab"),
    _s("type", "forms", "document.getElementById('secret').value === 'not shown'", target="#secret", text="not shown"),
    _s("type", "forms", "document.getElementById('count').value === '3'", target="#count", text="3"),
    _s("type", "forms", "document.getElementById('note').value === 'two cups'", target="#note", text="two cups"),
    _s("press", "forms", "document.getElementById('note').value === 'two cup'", key="Backspace"),
    _s("press", "forms", "document.getElementById('note').value === 'two cups'", key="s"),
    _s("press", "forms", "document.getElementById('note').value === 'two cups\\n'", key="Enter"),
    _s("click", "forms", "document.getElementById('gift').checked", target="It is a gift"),
    _s("click", "forms", "document.getElementById('green').checked && !document.getElementById('black').checked", target="#green"),
    _s("select", "forms", "document.getElementById('size').value === 'l'", target="#size", value="Large"),
    _s("select", "forms", target="#size", value="Giant", wrong=True),
    _s("dom", "forms", target="#order"),
    _s("click", "forms", _said("#said", "Order 1: name=Grace, secret=not shown, count=3, note=two cups"), target="Send the order"),
    _s("press", "forms", _said("#said", "Order 2:"), target="#name", key="Enter"),
    _s("type", "forms", target="#word", text="green tea & more"),
    _s("click", "forms", _said("#word", "You looked for: green tea & more"), target="#look"),
    _s("back", "links", "document.title === 'Order tea'"),
    _s("click", "", target="There is no such button", wrong=True),
    _s("console", "console"),
)
_TABLE = (
    _s("open", "text", "document.querySelectorAll('#stock tbody tr').length === 1000", url="table.html"),
    _s("dom", "text"),
    _s("dom", "text", full=True),
    _s("click", "text", "document.querySelector('#stock tbody td').textContent === '1000'", target="Largest first"),
    _s("dom", "text"),
    _s("scroll", "", "document.querySelector('#stock tbody tr:nth-child(700)').getBoundingClientRect().top < innerHeight", target="#stock tbody tr:nth-child(700)"),
    _s("wait", "text", target="#count"),
    _s("measure", ms=1000),
)
_DIALOGS = (
    _s("open", "", "document.title === 'Dialogs'", url="dialogs.html"),
    _s("dialog"),
    _s("click", target="Ask me"),
    _s("dialog", "", _said("#said", "Yes, delete it."), value="accept"),
    _s("click", target="Ask me"),
    _s("dialog", "", _said("#said", "No, keep it."), value="dismiss"),
    _s("click", target="Ask for a name"),
    _s("dialog", "", _said("#said", "The name is Ada."), value="accept", text="Ada"),
    _s("click", target="Tell me"),
    _s("dom"),
    _s("dialog", "", _said("#said", "Told."), value="accept"),
)
_MENU = (
    _s("open", "text", "document.title === 'Hover menu'", url="menu.html"),
    _s("mouse", "", "getComputedStyle(document.getElementById('items')).display === 'block'", target="#menu"),
    _s("assert", code=_said("#over", "The pointer came to the menu.")),
    _s("dom"),
    _s("click", "", _said("#said", "Chosen: Cups"), target="#cups"),
    _s("mouse", "", "getComputedStyle(document.getElementById('items')).display === 'none'", x=900, y=500),
)
_HEADER = (
    _s("open", "text", "document.title === 'Fixed header'", url="header.html"),
    _s("click", "", _said("#cart", "Cart 1"), target="#add"),
    _s("click", "", _said("#said", "A letter was begun."), target="Write to us"),
    _s("assert", code="document.querySelector('header').getBoundingClientRect().top === 0 && scrollY > 500"),
    _s("click", "", _said("#said", "The cart was opened with 1."), target="#cart"),
    _s("click", "links", "location.hash === '#two'", target="Prices"),
    _s("click", x=300, y=20),
    _s("screenshot", target="#two"),
    _s("dom", "text"),
)
_GAME = (
    _s("open", "", "game.frames > 0", url="game.html"),
    _s("click", "", "game.running", target="Start"),
    _s("press", "", "game.x > 100", key="ArrowRight", ms=500),
    _s("drag", "", "game.box.x < 300", target="430,280", to="230,180"),
    _s("assert", code="new Set(document.getElementById('board').getContext('2d').getImageData(0, 330, 640, 1).data).size > 3"),
    _s("screenshot", target="#board"),
    _s("measure", ms=2000),
    _s("console"),
)
_WEBGL = (
    _s("open", "", "window.scene && scene.frames > 0", url="webgl.html"),
    _s("assert", code="scene.colours() > 5"),
    _s("screenshot"),
    _s("measure", ms=2000),
    _s("console"),
)
_APP = (
    _s("open", "text", "document.querySelector('h1')?.textContent === 'Tea list'", url="{app}"),
    _s("wait", "text", text="Sencha", ms=5000),
    _s("dom", "text"),
    _s("click", "forms", target="#more"),
    _s("click", "forms", _said("#more", "Cups: 2"), target="#more"),
    _s("type", "forms", "!document.getElementById('add').disabled", target="#tea", text="Oolong"),
    _s("click", "forms", _said("#teas", "Oolong"), target="Add"),
    _s("type", "forms", _said("#sum", "4 teas") + " && document.getElementById('tea').value === ''", target="#tea", text="Mint", key="Enter"),
    _s("styles", target="#more", value="background-color,color"),
    _s("console", "console"),
    _s("network", "requests"),
)
_HANGS = (
    _s("open", url="hangs.html", limit=45),
    _s("dom", limit=45, wrong=True),  # no answer is the right answer here
    _s("open", "", "document.title === 'Plain text'", url="text.html", limit=45),
)
_ERRORS = (
    _s("open", "console", "document.title === 'A page with 2 mistakes'", url="errors.html"),
    _s("wait", "requests", text="The list answered 404.", ms=3000),
    _s("console", "console"),
    _s("network", "requests"),
    _s("dom", "text"),
    _s("reload", "console"),
    _s("console", "console"),
    _s("network", "requests", full=True),
)
_SOCKET = (
    _s("open", "requests", "document.title === 'WebSocket'", url="socket.html?port={sockets}"),
    _s("wait", "requests", text="echo: hello", ms=5000),
    _s("click", "requests", target="Send it"),
    _s("wait", "requests", text="echo: again", ms=5000),
    _s("dom", "text", target="#said"),
    _s("network", "requests"),
)

PAGES: dict[str, Page] = {
    "text": Page("plain text", _TEXT),
    "form": Page("a form", _FORM),
    "table": Page("a long table", _TABLE),
    "dialogs": Page("dialogs", _DIALOGS),
    "menu": Page("a hover menu", _MENU),
    "header": Page("a fixed header", _HEADER),
    "game": Page("a canvas game", _GAME, claimed=False),
    "webgl": Page("a WebGL scene, for three.js", _WEBGL, claimed=False),
    "app": Page("a React app on a dev server", _APP),
    "hangs": Page("a page that hangs", _HANGS, claimed=False),
    "errors": Page("a page with mistakes", _ERRORS),
    "socket": Page("a page with a WebSocket", _SOCKET),
}
