"""Code of a page that is there and does nothing, found without a model."""

import pytest

from harnass.engine.unused_code import Unused, unused_code


def _found(script: str, page: str = "", **more: str) -> list[str]:
    return [item.what for item in unused_code({"a.js": script, **more}, {"index.html": page})]


# The way Sarvam 105B left its lawn mower: all of this was written, and none of it did anything
GAME = """// saveBest() is called at the end
var GAME = {
  best: null, time: 0,
  win() { this.state = "won"; },
  saveBest() { localStorage.setItem("best", JSON.stringify({ time: this.time })); },
};
var CAM = { mode: 0, yaw: 0 };
function setMode(mode) { CAM.mode = mode; }
function cycle() { CAM.mode = (CAM.mode + 1) % 3; }
function view() { return [CAM.yaw, GAME.time, GAME.best]; }
function blow(blades) { for (const g of blades) { g.windOffset += 0.1; if (GAME.state === "won") return; } }
const blades = [];
blades.push({ x: 1, windOffset: 2 });
addEventListener("keydown", (e) => { if (e.key === "m") dispatchEvent(new CustomEvent("toggleSound")); if (e.key === "c") cycle(); });
GAME.win(); blow(blades); view();
document.querySelector("canvas").getContext("webgl2", { alpha: false });
globalThis.setMode = setMode;
"""


def test_what_is_there_and_does_nothing() -> None:
    assert _found(GAME) == [
        "nothing calls `saveBest()`",
        "nothing calls `setMode()`",
        "`mode` changes, but nothing ever reads it",
        "`windOffset` changes, but nothing ever reads it",
        "nothing listens to the event `toggleSound`",
    ]
    first = unused_code({"a.js": GAME}, {})[0]
    assert first == Unused("a.js", 5, "saveBest", "nothing calls `saveBest()`", True) and str(first) == "a.js line 5: nothing calls `saveBest()`"


@pytest.mark.parametrize(
    ("script", "page"),
    [
        ("function go() {}", '<button onclick="go()">Start</button>'),
        ("const go = () => 1;\nsetTimeout(go, 5);", ""),
        ("const shop = { open() {} };\nshop['open']();", ""),
        ("class A { constructor() { this.speed = 1; } get fast() { return this.speed > 2; } }\nnew A().fast;", ""),
        ("const o = { mode: 1 };\nconst { mode } = o;\nalert(mode);", ""),
        ("const o = { mode: 1 };\no.mode = 2;\nalert(o['mode']);", ""),
        ("const o = { left: 1 };\nif (o.left === 1) alert(1);", ""),
        ("fetch('/x', { retries: 3 });", ""),
        ("window.addEventListener('done', f);\nfunction f() {}\nwindow.dispatchEvent(new CustomEvent('done'));", ""),
        ("export { load as read };\nfunction load() {}\nread();", ""),
        ("const s = `${render()}`;\nfunction render() { return s; }", ""),
        ("let hp = 3;\nconst o = { hp };\no.hp -= 1;\nalert(o.hp);", ""),
    ],
)
def test_what_is_used_is_not_named(script: str, page: str) -> None:
    assert _found(script, page) == []


def test_other_files_of_the_page_count_too() -> None:
    script = "export function load() {}\nexport const state = { level: 1 };"
    assert _found(script) == ["nothing calls `load()`", "`level` is set, but nothing ever reads it"]
    assert _found(script, **{"b.js": "import { load, state } from './a.js';\nload(state.level);"}) == []


def test_a_huge_page_is_left_alone() -> None:
    assert _found("function go() {}\n" * 100_000) == []
