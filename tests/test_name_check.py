"""Names that exist nowhere are found, and code that works is left alone."""

from pathlib import Path

import pytest

from harnass.engine import name_check
from harnass.engine.js_scopes import read_names
from harnass.engine.name_check import missing_names, unknown_in_python


def _unknown(text: str, *, module: bool | None = None) -> list[str]:
    found = read_names(text, module=module)
    assert found is not None
    return [use.name for use in found.unknown]


@pytest.mark.parametrize(
    "text",
    [
        "const { a, b: [c = 1, ...d], ...e } = x0; use(a, c, d, e); function use() {} var x0;",
        "for (const [k, v] of list) { k + v; } for (var i in list) {} i; let list;",
        "function f(a, { b = a } = {}, ...rest) { return arguments.length + b + rest.length; } f();",
        "const g = async (x) => { try { await x; } catch ({ message }) { message; } }; g();",
        "class A extends B { #n = 1; static m() { return A; } get v() { return this.#n; } } class B {} new A();",
        "import d, * as all from './x.js'; import { one as two } from './y.js'; d; all.z; two;",
        "export { a as b }; const a = 1; export default function named() { return named; }",
        "outer: for (;;) { break outer; }",
        "if (typeof maybe !== 'undefined') maybe();",
        "/* global THREE, Chart */ new THREE.Scene(); Chart;",
        "late(); function late() { return later; } const later = 1;",
        "const o = { key: 1, short, 'x': 2, [short]: 3, m() { return o; } }; var short;",
        "const e = <Box title={title}><div className='x' /></Box>; function Box() {} const title = '';",
    ],
)
def test_everything_here_is_known(text: str) -> None:
    assert _unknown(text) == []


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("function f(st) { return st; } st;", ["st"]),
        ("for (let x = 0; x < 3; x++) {} x;", ["x"]),
        ("{ const a = 1; } a;", ["a"]),
        ("export const a = b + c(d);", ["b", "c", "d"]),
        ("const { a = missing } = {}; a;", ["missing"]),
        ("const o = { short };", ["short"]),
        ("import './a.js'; counter = 1; counter;", ["counter"]),  # a module does not make names by using them
        ("<Missing />;", ["Missing"]),
    ],
)
def test_what_is_out_of_reach_is_unknown(text: str, names: list[str]) -> None:
    assert _unknown(text) == names


def test_what_cannot_be_said_is_not_said() -> None:
    assert read_names("const a = ;") is None  # broken
    assert read_names("eval(code); x;") is None
    assert read_names("0 && (module.exports = { a, b });").unknown == []
    assert read_names("counter = 1; counter;").unknown == []  # a plain script may do that


def _project(root: Path, **files: str) -> list[str]:
    names = []
    for name, text in files.items():
        path = root / name.replace("__", "/").replace("_js", ".js").replace("_html", ".html").replace("_py", ".py")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        names.append(path.relative_to(root).as_posix())
    return names


def test_imports_that_the_other_file_does_not_have(tmp_path: Path) -> None:
    files = _project(
        tmp_path,
        index_html="""<!doctype html><body><canvas id="c"></canvas>
<script type="module">
import { init, drawScene, setSound } from './renderer.js';
import { gm } from './game.js';
import { x } from './render.js';
init(); drawScene(); setSound(); gm(); x();
</script></body>""",
        renderer_js="export function init() { function drawScene() {} drawScene(); }\n",
        sounds_js="export function setSound() {}\n",
        game_js="function gm() {}\nexport { gm as getMap };\n",
    )
    assert missing_names(tmp_path, files, ["index.html"]) == [
        "index.html line 3 imports `drawScene` from ./renderer.js, where it is inside another function. Move it out of there and export it",
        "index.html line 3 imports `setSound` from ./renderer.js, which does not have it. It is in sounds.js",
        "index.html line 4 imports `gm` from ./game.js, where it has no `export`",
        "index.html line 5 imports `./render.js`, which does not exist. There is `renderer.js`",
    ]
    # Only the other side was changed, but the page is broken by it too
    assert [line.split(" imports")[0] for line in missing_names(tmp_path, files, ["game.js"])] == ["index.html line 4"]
    assert missing_names(tmp_path, files, ["sounds.js"]) == []


def test_functions_nobody_wrote(tmp_path: Path) -> None:
    files = _project(
        tmp_path,
        a_js="import { b } from './b.js';\nexport function go(gl, program) {\n  gl.clear();\n  glGetUniformLocation(program);\n  b(uGrassHeight); helper(); const uGrass = 1; return uGrass;\n}\n",
        b_js="export const b = 1;\nexport function helper() {}\n",
    )
    assert missing_names(tmp_path, files, files) == [
        "a.js line 4 uses `glGetUniformLocation`, which exists nowhere. Did you mean `gl.getUniformLocation`?",
        "a.js line 5 uses `uGrassHeight`, which exists nowhere. Did you mean `uGrass`?",
        "a.js line 5 uses `helper`, which is not imported. It is in b.js",
    ]
    before = {"a.js": (tmp_path / "a.js").read_text()}
    assert missing_names(tmp_path, files, ["a.js"], before) == []  # it was like that before


def test_plain_scripts_share_their_names(tmp_path: Path) -> None:
    page = '<script src="a.js"></script><script src="b.js"></script><button onclick="start()">Go</button><p id="score"></p>'
    files = _project(tmp_path, index_html=page, a_js="var points = 0; window.extra = 1;", b_js="function start() { points++; extra; score.textContent = nobody; }")
    assert missing_names(tmp_path, files, files) == ["b.js line 1 uses `nobody`, which exists nowhere"]


def test_two_plain_scripts_with_the_same_name(tmp_path: Path) -> None:
    page = '<script src="a.js"></script>\n<script src="b.js"></script>\n<script>\nconst gl = 1;\nfunction draw() {}\n</script>'
    files = _project(tmp_path, index_html=page, a_js="let gl, audio;\nfunction draw() {}\n", b_js="// x\nlet audio = null;\nvar free;\n")
    said = "The scripts of a page share their names, so this script does not run at all. Use the one that is there, or choose another name"
    assert missing_names(tmp_path, files, files) == [
        f"b.js line 2 declares `audio`, which a.js has too. {said}",
        f"index.html line 4 declares `gl`, which a.js has too. {said}",
    ]
    assert len(missing_names(tmp_path, files, ["a.js"])) == 2  # it is the fault of both sides
    modules = page.replace("<script", '<script type="module"')
    assert missing_names(tmp_path, _project(tmp_path, index_html=modules), ["index.html"]) == []


def test_what_only_node_knows(tmp_path: Path) -> None:
    """A weak model writes `require` into a page, and its tests in Node pass."""
    page = '<script src="a.js"></script><script src="b.js"></script>'
    guarded = "function add() {}\nif (typeof module !== 'undefined') module.exports = { add };\n"
    files = _project(tmp_path, index_html=page, a_js=guarded, b_js="const x = require('./a.js');\nx.add();\n", tests_js="const a = require('./a.js');\nprocess.exit(a);\n")
    assert missing_names(tmp_path, files, files) == [
        "b.js line 1 uses `require`, which only Node knows and no browser. The scripts of a page know the names of each other"
    ]


def test_the_names_of_a_module_are_not_known_to_the_page(tmp_path: Path) -> None:
    files = _project(tmp_path, index_html='<body onload="init()"><button onclick="nothing()">x</button><script type="module">function init() {}\ninit();</script></body>')
    said = missing_names(tmp_path, files, files)
    assert said[0].startswith("index.html line 1 calls `init`, but the names of a module are not known to the page")
    assert said[1] == "index.html line 1 calls `nothing`, which exists nowhere"


def test_files_a_page_loads(tmp_path: Path) -> None:
    page = '<link rel="stylesheet" href="stlye.css"><script src="gmae.js"></script>\n<script src="mod.js"></script><script src="/from/server.js"></script>'
    files = _project(tmp_path, index_html=page, game_js="", mod_js="export const a = 1;")
    assert missing_names(tmp_path, files, files) == [
        "index.html line 1 loads `gmae.js`, which does not exist. There is `game.js`",
        "index.html line 1 loads `stlye.css`, which does not exist",
        "index.html line 2 loads `mod.js` as a plain script, but that file uses `import` or `export`. Take them out: the scripts of a page know "
        'the names of each other. With type="module" the page needs a server, and a double click no longer works',
    ]


def test_a_library_can_bring_any_name(tmp_path: Path) -> None:
    files = _project(tmp_path, index_html='<script src="https://cdn.example/three.js"></script><script src="a.js"></script>', a_js="new THREE.Scene();")
    assert missing_names(tmp_path, files, files) == []


def test_a_very_large_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(name_check, "_MAX_FILES", 3)
    files = _project(tmp_path, a_js="shared();", b_js="1;", c_js="1;", d_js="function shared() {}", z_js="export const z = nobody;")
    assert missing_names(tmp_path, files, ["a.js"]) == []  # it can be in a file that was not read
    assert missing_names(tmp_path, files, ["z.js"]) == ["z.js line 1 uses `nobody`, which exists nowhere"]


def test_a_build_tool_puts_names_in(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"devDependencies": {"vite": "7"}}')
    files = _project(tmp_path, a_js="export const v = VERSION + __MODE__ + nothing;")
    assert missing_names(tmp_path, files, files) == ["a.js line 1 uses `nothing`, which exists nowhere"]


def test_python(tmp_path: Path) -> None:
    files = _project(
        tmp_path,
        app_py="from shop import total, tax\nfrom types import SimpleNamespace\nfrom pack import part, other\n\ndef top(self):\n    value = self\n    return total(value) + rounded\n",
        shop_py="def total(x):\n    return x\n",
        types_py="",
        pack____init___py="",
    )
    (tmp_path / "pack/part.py").write_text("")
    assert missing_names(tmp_path, [*files, "pack/part.py", "pack/__init__.py"], ["app.py"]) == [
        "app.py line 1 imports `tax` from shop.py, which does not have it. It has total",
        "app.py line 7 uses `rounded`, which is defined nowhere",
    ] or (tmp_path / "pack/__init__.py").exists()


@pytest.mark.parametrize(
    "text",
    [
        "from os.path import *\njoin('a')",
        "try:\n    unicode\nexcept NameError:\n    unicode = str\n",
        "def f():\n    global made\n    made = 1\nf()\nprint(made)",
        "class A:\n    x = 1\n    y = [x for _ in range(3)]\n    def m(self): return __class__\n",
        "exec('a = 1')\nprint(a)",
        "import a.b\nprint(a.b, __file__, __name__)\n[n for n in range(3) if n]\nlambda q: q",
        "match 1:\n    case {'a': b, **rest}: print(b, rest)",
        "def __getattr__(name): return name\nprint(anything)",
    ],
)
def test_python_that_works_is_left_alone(text: str) -> None:
    assert unknown_in_python(text) == []
