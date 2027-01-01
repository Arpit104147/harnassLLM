"""What the model can do in its browser: one action on the page that is open, and what it reads about it.

`_Run` does one action. The JavaScript that it runs in the page is in `browser_js.py`, the page itself in
`browser_pages.py`, and the life of a browser in `browser.py`.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harnass.engine.page_check import _one_colour
from harnass.engine.tool_schemas import BROWSER_ACTIONS
from harnass.models import Attachment
from harnass.runtime.devtools import BrowserError
from harnass.tools import browser_js as js
from harnass.tools.browser_pages import DATA_NOTE, BrowserRefused, _first_line, _Open, _Page, _remember_place, address_of

if TYPE_CHECKING:
    from harnass.tools.browser import BrowserTools

ACTIONS = BROWSER_ACTIONS
MAX_TABS = 4
MAX_WAIT_MS = 10_000
MAX_MEASURE_MS = 10_000
_DOM_CHARS = 6_000
_LOAD_SECONDS = 10.0
# The first words of the measure report when the processor drew the frames, not a graphics card
SOFTWARE_NOTE = "Rendering: software"
_SOFTWARE_RE = re.compile(r"swiftshader|llvmpipe|softpipe|lavapipe|software|basic render|\bwarp\b", re.I)
_NEED_TARGET = "Give target: a number from action dom, a CSS selector or the visible text."
_GL_ERRORS = {
    1280: "INVALID_ENUM", 1281: "INVALID_VALUE", 1282: "INVALID_OPERATION", 1285: "OUT_OF_MEMORY",
    1286: "INVALID_FRAMEBUFFER_OPERATION", 37442: "CONTEXT_LOST_WEBGL",
}  # fmt: skip
_KEYS = {
    "enter": ("Enter", "Enter", 13, "\r"), "tab": ("Tab", "Tab", 9, ""), "escape": ("Escape", "Escape", 27, ""),
    "esc": ("Escape", "Escape", 27, ""), "backspace": ("Backspace", "Backspace", 8, ""),
    "delete": ("Delete", "Delete", 46, ""), "space": (" ", "Space", 32, " "), " ": (" ", "Space", 32, " "),
    "arrowup": ("ArrowUp", "ArrowUp", 38, ""), "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""), "arrowright": ("ArrowRight", "ArrowRight", 39, ""),
    "up": ("ArrowUp", "ArrowUp", 38, ""), "down": ("ArrowDown", "ArrowDown", 40, ""),
    "left": ("ArrowLeft", "ArrowLeft", 37, ""), "right": ("ArrowRight", "ArrowRight", 39, ""),
    "home": ("Home", "Home", 36, ""), "end": ("End", "End", 35, ""),
    "pageup": ("PageUp", "PageUp", 33, ""), "pagedown": ("PageDown", "PageDown", 34, ""),
    "shift": ("Shift", "ShiftLeft", 16, ""), "control": ("Control", "ControlLeft", 17, ""),
}  # fmt: skip
_MODIFIERS = {"alt": 1, "ctrl": 2, "control": 2, "meta": 4, "cmd": 4, "shift": 8}
_POINT_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
_NOT_OPENED = "Could not open it"
# Actions after which the page is a new one
_LOADS = frozenset({"open", "reload", "back", "forward", "new_tab"})


class _DialogOpened(Exception):
    """The page opened an alert, a confirm or a prompt, and waits for an answer."""


@dataclass
class Outcome:
    """What one action brought: the text that the model reads, and what goes with it."""

    text: str = ""
    passed: bool | None = None  # of an assert. None when it gave something else than true or false
    shot: str = ""  # the screenshot this action took
    attachments: list[Attachment] = field(default_factory=list)


def check_arguments(action: str, arguments: dict[str, Any]) -> None:
    """Refuse a call that cannot work, before a browser starts for it."""
    if action not in ACTIONS:
        raise BrowserRefused(f"Unknown action {action!r}. Use one of: {', '.join(ACTIONS)}.")
    need = {
        "open": ("url",), "styles": ("target",), "select": ("target", "value"), "press": ("key",),
        "assert": ("code",), "switch": ("value",), "type": ("text",), "drag": ("to",),
    }.get(action, ())  # fmt: skip
    missing = [name for name in need if arguments.get(name) in (None, "")]
    if missing:
        raise BrowserRefused(f"Action {action} needs {' and '.join(missing)}.")
    for name in ("x", "y", "width", "height", "ms"):
        value = arguments.get(name)
        if value is not None and not isinstance(value, bool):
            try:
                float(value)
            except (TypeError, ValueError):
                raise BrowserRefused(f"{name} must be a number.") from None
    if action in ("click", "mouse") and arguments.get("target") in (None, "") and (arguments.get("x") is None or arguments.get("y") is None):
        raise BrowserRefused(f"Action {action} needs target, or x and y. {_NEED_TARGET}")


def _number(value: Any, default: float, low: float, high: float) -> float:
    if value is None or value == "":
        return default
    return max(low, min(high, float(value)))


class _Run:
    """One action in the browser of a session."""

    def __init__(self, tools: BrowserTools, opened: _Open, arguments: dict[str, Any], *, vision: bool, save_dir: Path | None) -> None:
        self.tools, self.opened, self.args = tools, opened, arguments
        self.vision, self.save_dir = vision, save_dir
        self.outcome = Outcome()

    @property
    def page(self) -> _Page:
        return self.opened.page

    def arg(self, name: str) -> str:
        value = self.args.get(name)
        return "" if value is None else str(value)

    async def do(self, action: str) -> Outcome:
        self.outcome.text = await self._text_of(action)
        return self.outcome

    async def _text_of(self, action: str) -> str:
        page = self.page
        if page.dialog and action not in ("dialog", "close", "tabs", "console", "network", "switch", "new_tab"):
            return self._dialog_note()
        try:
            return await getattr(self, f"_{action}")()
        except _DialogOpened:
            await asyncio.sleep(0.05)
            return self._dialog_note()

    def _dialog_note(self) -> str:
        dialog = self.page.dialog or {"type": "alert", "message": ""}
        return (
            f'The page opened a {dialog["type"]} dialog: "{dialog["message"]}". It waits for an answer: '
            "use action dialog with value accept or dismiss (and text for a prompt)."
        )

    # ------------------------------------------------------------------ talking to the page

    async def ask(self, method: str, *, wait: float = 10.0, **params: Any) -> dict[str, Any]:
        """Send something to the page. An alert that comes up meanwhile ends the wait: it blocks the page."""
        page = self.page
        answer = asyncio.ensure_future(page.tab.send(method, wait=wait, **params))
        if page.dialog is None:
            page.opened.clear()
        opened = asyncio.ensure_future(page.opened.wait())
        try:
            await asyncio.wait({answer, opened}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            opened.cancel()
        if not answer.done():
            page.soon(answer)  # it comes when the dialog is answered
            raise _DialogOpened
        return answer.result()

    async def value(self, code: str, *, wait: float = 10.0) -> Any:
        said = await self.ask("Runtime.evaluate", wait=wait, expression=code, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in said:
            facts = said["exceptionDetails"]
            text = facts.get("exception", {}).get("description") or facts.get("text", "")
            raise BrowserRefused(f"The page threw: {_first_line(text)}")
        return said.get("result", {}).get("value")

    async def go(self, url: str) -> str:
        self.page.begin()
        said = await self.ask("Page.navigate", url=url, wait=_LOAD_SECONDS + 5)
        if error := said.get("errorText"):
            if "BLOCKED_BY_CLIENT" in error:
                raise BrowserRefused("That address is blocked: only the project and allowed local servers can be reached.")
            raise BrowserRefused(f"{_NOT_OPENED}: {error}.")
        return await self.settle()

    async def settle(self, seconds: float = _LOAD_SECONDS) -> str:
        """Wait for the page to load, then say what it is now."""
        try:
            await asyncio.wait_for(self.page.loaded.wait(), seconds)
            late = ""
        except TimeoutError:
            late = f" It had not finished loading after {seconds:.0f} s."
        await asyncio.sleep(0.3)
        return await self.news() + late

    async def news(self) -> str:
        """The title and address of the page now, and whether new problems came up."""
        await _remember_place(self.opened)
        page = self.page
        line = f'Page: "{page.title}" {self.opened.shown(page.url)}'
        errors = sum(1 for text in page.console.unread(mark=False) if text.startswith(("error", "exception")))
        failed = len(page.network.unread(mark=False))
        if errors:
            line += f"\n{errors} new console {'error' if errors == 1 else 'errors'}: read with action console."
        if failed:
            line += f"\n{failed} failed {'request' if failed == 1 else 'requests'}: read with action network."
        return line

    async def mouse(self, kind: str, x: float, y: float, **more: Any) -> None:
        await self.ask("Input.dispatchMouseEvent", type=kind, x=x, y=y, **more)

    async def outline(self, target: str, cap: int) -> dict[str, Any] | None:
        """What is on the page or in one part of it, in short lines. None when nothing matches the target."""
        return await self.value(f"{js.OUTLINE}({json.dumps(target)}, {cap})")

    async def point(self, target: str) -> dict[str, Any]:
        found = await self.value(js.find_call(target, js.POINT))
        if not found:
            raise BrowserRefused(f'Nothing matches target "{target}". {_NEED_TARGET}')
        return found

    async def at(self, target_name: str = "target") -> tuple[float, float, str]:
        """The point that a call means, by its target or by x and y."""
        if target := self.arg(target_name):
            if found := _POINT_RE.match(target):
                return float(found[1]), float(found[2]), f"{found[1]},{found[2]}"
            place = await self.point(target)
            name = place["name"] + (f" (covered by {place['covered']}, which gets the click)" if place["covered"] else "")
            return place["x"], place["y"], name
        if self.args.get("x") is None or self.args.get("y") is None:
            raise BrowserRefused(_NEED_TARGET)
        x, y = float(self.args["x"]), float(self.args["y"])
        under = await self.value(f"(() => {{ const el = document.elementFromPoint({x}, {y}); return el ? ({js._NAME})(el) : 'nothing'; }})()")
        return x, y, f"{under} at {x:.0f},{y:.0f}"

    # ------------------------------------------------------------------ the actions

    async def _open(self) -> str:
        return await self.go(self.address_of(self.arg("url")))

    def address_of(self, raw: str) -> str:
        return address_of(raw, self.opened.root, self.opened.address, self.opened.allowed())

    async def _tabs(self) -> str:
        await _remember_place(self.opened)
        lines = [
            f'{i + 1}{"*" if i == self.opened.current else ""} "{p.title}" {self.opened.shown(p.url)}'
            for i, p in enumerate(self.opened.pages)
        ]
        return "Tabs (* is the current one):\n" + "\n".join(lines)

    async def _new_tab(self) -> str:
        if len(self.opened.pages) >= MAX_TABS:
            raise BrowserRefused(f"At most {MAX_TABS} tabs. Close one with action close and value, its number.")
        await self.tools._new_page(self.opened)
        if self.arg("url"):
            return f"Tab {len(self.opened.pages)} is open. " + await self._open()
        return f"Tab {len(self.opened.pages)} is open, empty."

    def _tab_number(self) -> int:
        try:
            number = int(float(self.arg("value")))
        except ValueError:
            raise BrowserRefused("value must be the number of a tab, see action tabs.") from None
        if not 1 <= number <= len(self.opened.pages):
            raise BrowserRefused(f"There is no tab {number}. There are {len(self.opened.pages)}.")
        return number - 1

    async def _switch(self) -> str:
        self.opened.current = self._tab_number()
        with suppress(BrowserError):
            await self.page.tab.send("Page.bringToFront", wait=3.0)
        return f"Tab {self.opened.current + 1}. " + await self.news()

    async def _close(self) -> str:  # one tab; the whole browser is closed before this
        number = self._tab_number()
        if len(self.opened.pages) == 1:
            await self.tools.close(self.opened.session_id)
            return "Closed the browser and its profile."
        page = self.opened.pages.pop(number)
        await self.opened.browser.close_tab(page.tab)
        self.opened.current = min(self.opened.current if self.opened.current < number else self.opened.current - 1, len(self.opened.pages) - 1)
        return f"Closed tab {number + 1}. Now in tab {self.opened.current + 1}."

    async def _history(self, step: int) -> str:
        history = await self.ask("Page.getNavigationHistory")
        index = history["currentIndex"] + step
        if not 0 <= index < len(history["entries"]):
            return "There is no page to go " + ("back" if step < 0 else "forward") + " to."
        self.page.begin()
        await self.ask("Page.navigateToHistoryEntry", entryId=history["entries"][index]["id"])
        return await self.settle(3.0)

    async def _back(self) -> str:
        return await self._history(-1)

    async def _forward(self) -> str:
        return await self._history(1)

    async def _reload(self) -> str:
        self.page.begin()
        await self.ask("Page.reload", ignoreCache=True)
        return await self.settle()

    async def _dom(self) -> str:
        cap = 20_000 if self.args.get("full") else _DOM_CHARS
        found = await self.outline(self.arg("target"), cap)
        if found is None:
            raise BrowserRefused(f'Nothing matches target "{self.arg("target")}". {_NEED_TARGET}')
        scroll_x, scroll_y, width, height = found["scroll"]
        head = (
            f'Title: "{found["title"]}" {self.opened.shown(self.page.url)}\n'
            f"View {found['view'][0]}x{found['view'][1]}, scrolled to {scroll_x},{scroll_y} of {width}x{height}. "
            f"[n] can be used as target. {DATA_NOTE}"
        )
        body = "\n".join(found["lines"]) or "(nothing visible)"
        more = "\n(cut here; give target for a part, or full)" if found["cut"] else ""
        return f"{head}\n{body}{more}"

    async def _styles(self) -> str:
        names = [n.strip() for n in self.arg("value").split(",") if n.strip()]
        found = await self.value(js.find_call(self.arg("target"), js.STYLES, names))
        if not found:
            raise BrowserRefused(f'Nothing matches target "{self.arg("target")}". {_NEED_TARGET}')
        x, y, w, h = found["box"]
        props = "\n".join(f"{k}: {v}" for k, v in found["props"].items()) or "(only the usual values)"
        return f"{found['name']} at {x},{y} {w}x{h}\n{props}"

    async def _screenshot(self) -> str:
        params: dict[str, Any] = {"format": "png"}
        what = "the visible part of the page"
        target = self.arg("target")
        if target:
            box = await self.value(js.find_call(target, js.BOX))
            if not box:
                raise BrowserRefused(f'Nothing matches target "{target}". {_NEED_TARGET}')
            if box["width"] < 1 or box["height"] < 1:
                raise BrowserRefused(f"{box['name']} has no size, so there is nothing to see.")
            params |= {"clip": {"x": box["x"], "y": box["y"], "width": box["width"], "height": min(box["height"], 4000), "scale": 1}, "captureBeyondViewport": True}
            what = box["name"]
        elif self.args.get("full"):
            width, height = await self.value(js.FULL_SIZE)
            params |= {"clip": {"x": 0, "y": 0, "width": min(width, 4000), "height": min(height, 8000), "scale": 1}, "captureBeyondViewport": True}
            what = "the whole page"
        shot = await self.ask("Page.captureScreenshot", wait=15.0, **params)
        picture = base64.b64decode(shot["data"])
        saved = self._save(picture)
        self.outcome.shot = saved.id if saved else ""
        if self.vision and saved:
            self.outcome.attachments.append(saved)
            return f"Screenshot of {what}, attached.\n" + await self.news()
        return f"Screenshot of {what}, shown to the user. In words, it shows:\n" + await self.describe(target)

    def _save(self, picture: bytes) -> Attachment | None:
        """Keep the picture with the chat's files, where the interface finds it."""
        if self.save_dir is None:
            return None
        self.save_dir.mkdir(parents=True, exist_ok=True)
        number = uuid.uuid4().hex[:12]
        path = self.save_dir / number
        path.write_bytes(picture)
        item = Attachment(id=number, name="browser.png", kind="image", mime="image/png", size=len(picture), path=str(path))
        (self.save_dir / f"{number}.json").write_text(json.dumps(item.model_dump(), ensure_ascii=False), encoding="utf-8")
        return item

    async def describe(self, target: str = "") -> str:
        """What a picture of the page shows, in words, for a model that cannot see one.

        TODO: a local vision model, chosen in the settings, could describe the picture itself here. The app
        has no way yet to run a second model beside the one of the chat, so the words come from the page.
        """
        lines: list[str] = []
        layout = await self.value(js.LAYOUT)
        lines.append(f'Page: "{layout["title"]}" {self.opened.shown(self.page.url)}; view {layout["view"][0]}x{layout["view"][1]}, scrolled to {layout["scroll"][0]},{layout["scroll"][1]}')
        small = await self.ask("Page.captureScreenshot", format="png", clip={"x": 0, "y": 0, "width": layout["view"][0], "height": layout["view"][1], "scale": 0.25})
        if await asyncio.to_thread(_one_colour, base64.b64decode(small["data"])):
            lines.append("The visible part shows one single colour: nothing is drawn there.")
        if layout["boxes"]:
            lines.append("Main boxes:\n" + "\n".join(layout["boxes"]))
        outline = await self.outline(target, 2500)
        if outline and outline["lines"]:
            lines.append("Visible content ([n] can be used as target):\n" + "\n".join(outline["lines"]) + ("\n(cut here)" if outline["cut"] else ""))
        problems = [text for text in self.page.console.unread(mark=False) if text.startswith(("error", "exception"))]
        if problems:
            lines.append("Console errors not read yet:\n" + "\n".join(problems[-5:]))
        lines.append(DATA_NOTE)
        return "\n".join(lines)

    async def _console(self) -> str:
        lines = self.page.console.lines if self.args.get("full") else self.page.console.unread()
        self.page.console.read = len(self.page.console.lines)
        if not lines:
            return "No errors, warnings or exceptions since the last read."
        return "\n".join(lines[-40:]) + f"\n{DATA_NOTE}"

    async def _network(self) -> str:
        lines = self.page.network.lines if self.args.get("full") else self.page.network.unread()
        self.page.network.read = len(self.page.network.lines)
        return "\n".join(lines[-40:]) if lines else "No failed requests since the last read."

    async def _click(self) -> str:
        x, y, name = await self.at()
        how = self.arg("value").lower()
        button = "right" if how == "right" else "left"
        await self.mouse("mouseMoved", x, y)
        for count in (1, 2) if how == "double" else (1,):
            await self.mouse("mousePressed", x, y, button=button, clickCount=count, buttons=2 if button == "right" else 1)
            await self.mouse("mouseReleased", x, y, button=button, clickCount=count)
        await asyncio.sleep(0.25)
        return f"Clicked {name}.\n" + await self.news()

    async def _type(self) -> str:
        if target := self.arg("target"):
            name = await self.value(js.find_call(target, js.FOCUS_ALL))
            if name is None:
                raise BrowserRefused(f'Nothing matches target "{target}". {_NEED_TARGET}')
        else:
            name = await self.value(f"(() => {{ const el = document.activeElement; return el && el !== document.body ? ({js._NAME})(el) : null; }})()")
            if name is None:
                raise BrowserRefused("Nothing has the focus. Give target, the field to type into.")
        text = self.arg("text")
        await self.ask("Input.insertText", text=text)
        if self.arg("key"):
            await self._keys(self.arg("key"))
        await asyncio.sleep(0.15)
        now = await self.value("(() => { const el = document.activeElement; return el && 'value' in el && el.type !== 'password' ? String(el.value).slice(0, 80) : null; })()")
        shown = f' It now holds "{now}".' if now is not None else ""
        return f"Typed {len(text)} characters into {name}.{shown}\n" + await self.news()

    async def _keys(self, combo: str, hold_ms: float = 0) -> None:
        *mods, last = [part for part in re.split(r"\+(?=.)", combo.strip()) if part] or [combo]
        flags = 0
        for mod in mods:
            if mod.lower() not in _MODIFIERS:
                raise BrowserRefused(f"Unknown key {mod!r}. Use names such as Enter, Tab, ArrowLeft, Control+a.")
            flags |= _MODIFIERS[mod.lower()]
        if (known := _KEYS.get(last.lower())) is not None:
            key, code, number, text = known
        elif len(last) == 1:
            key, text, number = last, last, ord(last.upper())
            code = f"Key{last.upper()}" if last.isalpha() else f"Digit{last}" if last.isdigit() else ""
        elif re.fullmatch(r"[Ff]([1-9]|1[0-2])", last):
            key = code = last.upper()
            number, text = 111 + int(last[1:]), ""
        else:
            raise BrowserRefused(f"Unknown key {last!r}. Use names such as Enter, Tab, ArrowLeft, Control+a.")
        typed = text if flags in (0, 8) else ""
        facts = {"key": key, "code": code, "windowsVirtualKeyCode": number, "modifiers": flags}
        await self.ask("Input.dispatchKeyEvent", type="keyDown" if typed else "rawKeyDown", text=typed, **facts)
        if hold_ms:
            await asyncio.sleep(hold_ms / 1000)
        await self.ask("Input.dispatchKeyEvent", type="keyUp", **facts)

    async def _press(self) -> str:
        if target := self.arg("target"):
            await self.value(js.find_call(target, "if (el) el.focus(); return null;"))
        hold = _number(self.args.get("ms"), 0, 0, 5000)
        await self._keys(self.arg("key"), hold)
        await asyncio.sleep(0.2)
        return f"Pressed {self.arg('key')}" + (f" for {hold:.0f} ms" if hold else "") + ".\n" + await self.news()

    async def _drag(self) -> str:
        x, y, name = await self.at()
        to_x, to_y, to_name = await self.at("to")
        await self.mouse("mouseMoved", x, y)
        await self.mouse("mousePressed", x, y, button="left", clickCount=1, buttons=1)
        for step in range(1, 11):
            share = step / 10
            await self.mouse("mouseMoved", x + (to_x - x) * share, y + (to_y - y) * share, button="left", buttons=1)
            await asyncio.sleep(0.02)
        await self.mouse("mouseReleased", to_x, to_y, button="left", clickCount=1)
        await asyncio.sleep(0.2)
        return f"Dragged {name} to {to_name}.\n" + await self.news()

    async def _scroll(self) -> str:
        if target := self.arg("target"):
            name = await self.value(js.find_call(target, js.SCROLL_TO))
            if name is None:
                raise BrowserRefused(f'Nothing matches target "{target}". {_NEED_TARGET}')
            said = f"Scrolled {name} into view."
        else:
            width, height = await self.value("[innerWidth, innerHeight]")
            dx, dy = _number(self.args.get("x"), 0, -20_000, 20_000), _number(self.args.get("y"), 600, -20_000, 20_000)
            await self.mouse("mouseWheel", width / 2, height / 2, deltaX=dx, deltaY=dy)
            await asyncio.sleep(0.3)
            said = f"Scrolled by {dx:.0f},{dy:.0f}."
        where = await self.value("[Math.round(scrollX), Math.round(scrollY), document.documentElement.scrollHeight]")
        return f"{said} Now at {where[0]},{where[1]} of a page {where[2]} high."

    async def _select(self) -> str:
        found = await self.value(js.find_call(self.arg("target"), js.SELECT, self.arg("value")))
        if found is None:
            raise BrowserRefused(f'Nothing matches target "{self.arg("target")}". {_NEED_TARGET}')
        if "wrong" in found:
            raise BrowserRefused(f"{found['wrong']} is not a <select>. For other lists, click the option.")
        if "options" in found:
            raise BrowserRefused(f"No option {self.arg('value')!r}. It has: {', '.join(found['options'])}.")
        return f'Chose "{found["chosen"]}" in {found["name"]}.\n' + await self.news()

    async def _dialog(self) -> str:
        if self.page.dialog is None:
            return "No dialog is open."
        accept = self.arg("value").lower() not in ("dismiss", "cancel", "no", "false")
        params: dict[str, Any] = {"accept": accept}
        if self.arg("text"):
            params["promptText"] = self.arg("text")
        await self.page.tab.send("Page.handleJavaScriptDialog", **params)
        self.page.dialog = None
        await asyncio.sleep(0.2)
        return ("Accepted" if accept else "Dismissed") + " the dialog.\n" + await self.news()

    async def _mouse(self) -> str:
        x, y, name = await self.at()
        await self.mouse("mouseMoved", x, y)
        await asyncio.sleep(0.2)
        return f"The pointer is over {name}."

    async def _wait(self) -> str:
        limit = _number(self.args.get("ms"), 5000, 0, MAX_WAIT_MS)
        target, text = self.arg("target"), self.arg("text")
        if not target and not text:
            await asyncio.sleep(limit / 1000)
            return f"Waited {limit:.0f} ms.\n" + await self.news()
        code = js.find_call(target, js.VISIBLE) if target else f"(document.body?.innerText ?? '').includes({json.dumps(text)})"
        begun = time.monotonic()
        while True:
            if await self.value(code, wait=3.0):
                return f"Found {'target' if target else 'the text'} after {(time.monotonic() - begun) * 1000:.0f} ms."
            if time.monotonic() - begun >= limit / 1000:
                raise BrowserRefused(f"Not there after {limit:.0f} ms.")
            await asyncio.sleep(0.15)

    async def _resize(self) -> str:
        width = int(_number(self.args.get("width"), 1280, 200, 3840))
        height = int(_number(self.args.get("height"), 720, 200, 2160))
        await self.ask("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=width < 600)
        await asyncio.sleep(0.2)
        return f"The view is {width}x{height} now."

    async def _assert(self) -> str:
        code = self.arg("code")
        said = await self.ask(
            "Runtime.evaluate", wait=5.0, expression=code, returnByValue=True, awaitPromise=True, timeout=3000
        )
        if "exceptionDetails" in said:
            facts = said["exceptionDetails"]
            text = facts.get("exception", {}).get("description") or facts.get("text", "")
            self.outcome.passed = False
            return f"FAILED: {code}\nIt threw: {_first_line(text)}"
        value = said.get("result", {}).get("value", said.get("result", {}).get("description"))
        self.outcome.passed = value if isinstance(value, bool) else None
        if value is True:
            return f"PASSED: {code}"
        return f"FAILED: {code}\nIt gave {json.dumps(value, ensure_ascii=False, default=str)[:300]}, not true."

    async def _measure(self) -> str:
        ms = _number(self.args.get("ms"), 3000, 500, MAX_MEASURE_MS)
        raw = await self.value(f"{js.MEASURE}({ms:.0f})", wait=ms / 1000 + 5)
        if not isinstance(raw, dict):
            raise BrowserRefused("The page gave no numbers. Is it still loading?")
        await self._more_numbers(raw)
        return report(raw, ms)

    async def _more_numbers(self, raw: dict[str, Any]) -> None:
        """What the browser itself knows: the JS heap where the page cannot read it, and its graphics card."""
        tab = self.page.tab
        raw["gpu_asked"] = self.opened.gpu
        if not raw.get("heap"):
            with suppress(BrowserError, KeyError, TypeError, ValueError):
                await tab.send("Performance.enable", wait=3.0)
                metrics = {m["name"]: float(m["value"]) for m in (await tab.send("Performance.getMetrics", wait=3.0))["metrics"]}
                if "JSHeapUsedSize" in metrics:
                    raw["heap"] = [metrics["JSHeapUsedSize"], metrics.get("JSHeapTotalSize", metrics["JSHeapUsedSize"])]
        with suppress(BrowserError, KeyError, TypeError, IndexError):  # only some browsers answer this to a page
            gpu = (await tab.send("SystemInfo.getInfo", wait=3.0))["gpu"]
            names = [d.get("deviceString", "") for d in gpu.get("devices", []) if d.get("deviceString")]
            if names:
                raw["gpu"] = names[0]


# ---------------------------------------------------------------------------------------- the measure report


def _percentile(sorted_values: list[float], share: float) -> float:
    if not sorted_values:
        return 0.0
    at = min(len(sorted_values) - 1, max(0, round(share * (len(sorted_values) - 1))))
    return sorted_values[at]


def rendering_note(raw: dict[str, Any]) -> str:
    """Say what drew the frames, so that nobody takes a software estimate for the speed on a graphics card."""
    renderer = str(raw.get("renderer") or "").strip()
    short = renderer if len(renderer) <= 90 else renderer[:88].rsplit(" ", 1)[0] + " …"
    if renderer and _SOFTWARE_RE.search(renderer):
        asked = " The graphics card was asked for, but the browser drew in software." if raw.get("gpu_asked") else ""
        return (
            f"{SOFTWARE_NOTE} ({short}), not a real graphics card. The frame numbers are a headless estimate: "
            f"compare runs and look for spikes; real speed on a graphics card differs.{asked}"
        )
    if renderer:
        return f"Rendering: graphics card ({short}). The frame numbers come from real GPU drawing, in a hidden browser."
    seen = f" This computer has {raw['gpu']}." if raw.get("gpu") else ""
    return f"Rendering: unknown, the browser gave no WebGL. The frame numbers are a headless estimate; real speed differs.{seen}"


def report(raw: dict[str, Any], ms: float) -> str:
    """The numbers of `measure` as a few lines a model can act on."""
    lines = [rendering_note(raw)]
    if nav := raw.get("nav"):
        parts = [f"DOM ready {nav['dom']:.0f} ms", f"load {nav['load']:.0f} ms"]
        paint = raw.get("paint", {})
        if "first-contentful-paint" in paint:
            parts.append(f"first contentful paint {paint['first-contentful-paint']:.0f} ms")
        parts.append(f"{raw.get('resources', 0)} files")
        if nav.get("bytes"):
            parts.append(f"{nav['bytes'] / 1024:.0f} KB")
        lines.append("Load: " + ", ".join(parts))
    frames = [float(f) for f in raw.get("frames", []) if f > 0]
    if len(frames) >= 2:
        ordered = sorted(frames)
        average = sum(frames) / len(frames)
        spikes = [f for f in frames if f > 50]
        lines.append(
            f"Frames over {ms / 1000:.1f} s: {len(frames)} frames, {1000 / average:.1f} fps on average; frame time "
            f"p50 {_percentile(ordered, 0.5):.1f} ms, p95 {_percentile(ordered, 0.95):.1f} ms, "
            f"p99 {_percentile(ordered, 0.99):.1f} ms, longest {ordered[-1]:.1f} ms; "
            + (f"{len(spikes)} frames over 50 ms." if spikes else "no frame over 50 ms.")
        )
    else:
        lines.append(f"Frames: the page drew {len(frames)} frames in {ms / 1000:.1f} s. Is the page hidden, or does it hang?")
    start = float(raw.get("start", 0))
    tasks = [(float(s), float(d)) for s, d in raw.get("long", [])]
    during = [d for s, d in tasks if s >= start]
    if tasks:
        blocking = sum(max(0.0, d - 50) for d in during)
        lines.append(
            f"Main thread: {len(tasks)} long tasks over 50 ms since the page opened, {len(during)} of them while "
            f"measuring; longest {max(d for _, d in tasks):.0f} ms, {sum(d for _, d in tasks):.0f} ms blocked in all, "
            f"{blocking:.0f} ms of blocking time while measuring."
        )
    else:
        lines.append("Main thread: no long task over 50 ms.")
    if heap := raw.get("heap"):
        lines.append(f"JS heap: {heap[0] / 2**20:.1f} MB used of {heap[1] / 2**20:.1f} MB.")
    if contexts := raw.get("glContexts"):
        errors = raw.get("glErrors", {})
        found = ", ".join(f"{_GL_ERRORS.get(int(code), code)} x{count}" for code, count in errors.items())
        lost = f" {raw['lost']} lost." if raw.get("lost") else ""
        lines.append(f"WebGL: {contexts} {'context' if contexts == 1 else 'contexts'}, " + (f"errors: {found}." if found else "no errors.") + lost)
    return "\n".join(lines)
