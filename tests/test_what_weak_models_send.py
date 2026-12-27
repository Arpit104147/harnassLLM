"""Steps of Sarvam 105B that the app refused although it was clear what they meant (27 December 2026)."""

import json
from pathlib import Path

import pytest

from harnass.engine.parser import parse_model_output
from harnass.tools.exit_codes import what_went_wrong
from tests.fakes.project import Project


def _call(name: str, arguments: dict) -> dict:
    sent = [{"index": 0, "id": "a", "function": {"name": name, "arguments": json.dumps(arguments)}}]
    return parse_model_output("", api_tool_call_deltas=sent).tool_calls[0].arguments


@pytest.mark.parametrize(
    ("sent", "meant"),
    [
        (
            {"path": "js/world.js</arg_value>\n<arg_key>limit</arg_key>\n<arg_value>20"},
            {"path": "js/world.js", "limit": 20},
        ),
        (
            {"path": "a.py</parameter>\n<parameter=old>\n x = 1\n</parameter>\n<parameter=new>\n x = 2\n</parameter></function>"},
            {"path": "a.py", "old": " x = 1", "new": " x = 2"},
        ),
        ({"path": "a.html", "content": "<p>hi</p>\n</arg_value></tool_call>"}, {"path": "a.html", "content": "<p>hi</p>\n"}),
        # What was sent as an argument of its own is never replaced
        ({"path": "a.js</arg_value><arg_key>start</arg_key><arg_value>9", "start": 1}, {"path": "a.js", "start": 1}),
    ],
)
def test_tags_of_another_way_to_write_a_call(sent: dict, meant: dict) -> None:
    assert _call("edit", sent) == meant


@pytest.mark.parametrize(
    "text",
    [
        '<parameter name="speed">9</parameter>',
        "<arg_key>x</arg_key><arg_value>1</arg_value>",
        'assert "</arg_value>" in text\nprint(1)',
        "</arg_value> is a tag, and more follows",
        "<div></div>",
    ],
)
def test_a_file_about_such_tags_stays_as_it_is(text: str) -> None:
    assert _call("write", {"path": "a.txt", "content": text}) == {"path": "a.txt", "content": text}


async def test_reading_a_number_of_lines(shop: Project) -> None:
    shop.write("a.txt", "".join(f"line {n}\n" for n in range(1, 31)))
    first = await shop.call("read", path="a.txt", limit=2)
    assert first.output == "[a.txt, lines 1-2 of 30]\nline 1\nline 2"
    middle = await shop.call("read", path="a.txt", offset=10, limit="3")
    assert middle.output == "[a.txt, lines 10-12 of 30]\nline 10\nline 11\nline 12"


_WORLD = "// world.js\nimport { clamp } from './physics.js';\nimport { GAME } from './game.js';\n\nfunction createWorld() {\n\n  return 1;\n}\n"


async def test_an_empty_line_that_was_left_out(shop: Project) -> None:
    path = shop.write("world.txt", _WORLD)
    old = "import { GAME } from './game.js';\nfunction createWorld() {\n  return 1;"
    res = await shop.call("edit", path="world.txt", old=old, new=old.replace("return 1", "return 2"))
    assert res.ok, res.error
    assert path.read_text() == _WORLD.replace("return 1", "return 2")  # the empty lines are still there
    # With another number of lines, only those between the same neighbours are certain
    more = "import { GAME } from './game.js';\nimport { CAM } from './camera.js';\nfunction createWorld() {\n  return 2;"
    assert (await shop.call("edit", path="world.txt", old=old.replace("return 1", "return 2"), new=more)).ok
    assert path.read_text() == f"// world.js\nimport {{ clamp }} from './physics.js';\n{more}\n}}\n".replace("{\n  return", "{\n\n  return")


async def test_empty_lines_do_not_make_an_unclear_edit_clear(shop: Project) -> None:
    path = shop.write("a.txt", "a\n\nb\nc\na\nb\n\nd\na\n\n\nb\n")
    res = await shop.call("edit", path="a.txt", old="a\n\n\n\nb", new="x")
    assert not res.ok and path.read_text().count("a") == 3
    one = await shop.call("edit", path="a.txt", old="\n\nc\n\n", new="x")
    assert one.ok and path.read_text() == "a\n\nb\nx\na\nb\n\nd\na\n\n\nb\n"


async def test_the_line_that_was_copied_wrongly_is_named(shop: Project) -> None:
    shop.write("a.txt", "one\ngl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_COMPONENT24, 1024);\nthree\n")
    res = await shop.call("edit", path="a.txt", old="one\ngl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_COMPONENT, 1024);\nthree", new="x")
    said = "You sent the line `gl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_COMPONENT, 1024);`, but the file has `gl.texImage2D(gl.TEXTURE_2D, 0, gl.DEPTH_COMPONENT24, 1024);`."
    assert not res.ok and said in (res.error or "")


async def test_only_the_new_text_has_its_line_breaks_escaped_twice(shop: Project) -> None:
    before = "const vs = `#version 300 es\n  in vec2 aPos;\n  void main() {}\n`;\nconst a = 1;\n"
    path = shop.write("r.py", 'vs = """\n in vec2 aPos;\n"""\na = 1\n')
    res = await shop.call("edit", path="r.py", old='vs = """\n in vec2 aPos;\n"""\na = 1', new='vs = \\"\\"\\"\\n in vec3 aPos;\\n\\"\\"\\"\\na = 2')
    assert res.ok, res.error
    assert path.read_text() == 'vs = """\n in vec3 aPos;\n"""\na = 2\n'
    # In a file whose code nobody checks, several lines never become a single one
    page = shop.write("a.html", "<ul>\n  <li>1</li>\n  <li>2</li>\n</ul>\n")
    assert (await shop.call("edit", path="a.html", old="<ul>\n  <li>1</li>\n  <li>2</li>\n</ul>", new="<ul>\\n  <li>3</li>\\n</ul>")).ok
    assert page.read_text() == "<ul>\n  <li>3</li>\n</ul>\n"
    # Here the two letters belong to the code
    text = shop.write("b.go", "a()\nb()\nc()\n")
    assert (await shop.call("edit", path="b.go", old="a()\nb()\nc()", new='print("a\\nb\\nc")')).ok
    assert text.read_text() == 'print("a\\nb\\nc")\n' and before


async def test_a_slip_in_the_long_way_to_the_project(shop: Project) -> None:
    wrong = Path("/", f"{shop.root.parts[1]}.x", *shop.root.parts[2:], "js", "camera.js")
    res = await shop.call("edit", path=wrong.as_posix(), new="var CAM = 1;\n")
    assert res.ok, res.error
    assert (shop.root / "js/camera.js").read_text() == "var CAM = 1;\n"


def test_the_line_that_names_the_error() -> None:
    node = "testGame passed\n/a/mower.js:23\n      ^\n\nTypeError: Assignment to constant variable.\n    at f (/a/mower.js:23:17)\nNode.js v22\n✖ tests.js (88ms)\n'test failed'"
    assert what_went_wrong(node) == "TypeError: Assignment to constant variable."
    assert what_went_wrong("  File 'a.py', line 1\nNameError: name 'fs' is not defined") == "NameError: name 'fs' is not defined"
    assert what_went_wrong("FAILED tests/test_a.py::test_x - assert 1 == 2\n1 failed in 0.1s") == "FAILED tests/test_a.py::test_x - assert 1 == 2 | 1 failed in 0.1s"
    assert what_went_wrong("\n") == "no output"
