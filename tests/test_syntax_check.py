"""After a change, the app reads the file and names only what the change broke."""

from pathlib import Path

import pytest

from harnass.engine import syntax_check

# suffix: (good, broken)
SAMPLES = {
    ".py": ("def f():\n    return 1\n", "def f()\n    return 1\n"),
    ".json": ('{"a": 1}\n', '{"a": 1,}\n'),
    ".toml": ('a = 1\n[b]\nc = "d"\n', "a = \n"),
    ".yaml": ("a: 1\nb: !Ref x\n---\nc: 2\n", "a: [1\nb: 2\n"),
    ".js": ("export const f = (a) => a + 1;\n", "export const f = (a) => { a + 1;\n"),
    ".ts": ("const a: number = 1;\n", "const a: number = ;\n"),
    ".tsx": ("export const A = () => <div>hi</div>;\n", "export const A = () => <div>{hi(</div>;\n"),
    ".c": ("int f(void) { return 1; }\n", "int f(void) { return 1 }\n"),
    ".cpp": ("class A { public: int f() { return 1; } };\n", "class A { int f() { return (1; } };\n"),
    ".m": ("int f(void) { return 1; }\n", "int f(void) { return (1; }\n"),
    ".cs": ("class A { int F() { return 1; } }\n", "class A { int F() { return 1 } \n"),
    ".go": ("package main\n\nfunc f() int { return 1 }\n", "package main\n\nfunc f() int { return (1 }\n"),
    ".rs": ("fn f() -> i32 { 1 }\n", "fn f() -> i32 { let x = ; 1 }\n"),
    ".java": ("class A { int f() { return 1; } }\n", "class A { int f() { return 1 } }\n"),
    ".kt": ("fun f(): Int { return 1 }\n", "fun f(): Int { return (1 }\n"),
    ".swift": ("func f() -> Int { return 1 }\n", "func f() -> Int { return (1 }\n"),
    ".rb": ("def f\n  1\nend\n", "def f\n  (1\nend\n"),
    ".php": ("<?php\nfunction f() { return 1; }\n", "<?php\nfunction f() { return (1; }\n"),
    ".lua": ("local function f() return 1 end\n", "local function f( return 1 end\n"),
    ".sh": ("if true; then\n  echo hi\nfi\n", "if true; then\n  echo hi\n"),
    ".scala": ("object A { def f = 1 }\n", "object A { def f = (1 }\n"),
    ".ex": ("defmodule A do\n  def f, do: 1\nend\n", "defmodule A do\n  def f, do: (1\nend\n"),
    ".jl": ("function f()\n    1\nend\n", "function f()\n    (1\nend\n"),
    ".f90": ("program a\n  print *, 1\nend program a\n", "program a\n  print *, (1\nend program a\n"),
    ".ps1": ("function f { return 1 }\n", "function f { return (1 }\n"),
    ".v": ("module a; endmodule\n", "module a; assign = ; endmodule\n"),
    ".zig": ("fn f() u8 { return 1; }\n", "fn f() u8 { return (1; }\n"),
}


def _note(tmp_path: Path, name: str, old: str | None, new: str) -> str:
    return syntax_check.note_for(tmp_path / name, tmp_path, old, new)


@pytest.mark.parametrize("suffix", SAMPLES)
def test_good_broken_and_broken_before(tmp_path: Path, suffix: str) -> None:
    good, broken = SAMPLES[suffix]
    name = f"a{suffix}"
    assert _note(tmp_path, name, None, good) == ""
    assert _note(tmp_path, name, good, good + "\n") == ""
    told = _note(tmp_path, name, good, broken)
    assert told.startswith("The file is saved, but line ") and "Repair it now." in told, told
    assert _note(tmp_path, name, broken, broken + "\n") == ""


def test_the_message_names_the_line(tmp_path: Path) -> None:
    told = _note(tmp_path, "a.py", "x = 1\n", "x = 1\n\ndef f()\n    pass\n")
    assert told == "The file is saved, but line 3 is not valid Python: expected ':'. Repair it now.\n3: def f()"


def test_two_places_at_most(tmp_path: Path) -> None:
    bad = "const a = ;\nconst ok = 1;\nconst b = ;\nconst ok2 = 2;\nconst c = ;\n"
    told = _note(tmp_path, "a.ts", "const ok = 1;\n", bad)
    assert told.count("\n") == 2 and "1: const a = ;" in told and "5:" not in told


def test_c_with_macros_and_new_c_files_are_left_alone(tmp_path: Path) -> None:
    macro = "DECLARE(x) {\n  int y = (1;\n}\n"
    assert _note(tmp_path, "a.c", None, macro) == ""
    assert _note(tmp_path, "a.c", macro, macro + "int f( { }\n") == ""


def test_huge_binary_and_unknown_files_and_failures_are_silent(tmp_path: Path, monkeypatch) -> None:
    assert _note(tmp_path, "a.py", None, "def f(\n" + "#" * 2_000_000) == ""
    assert _note(tmp_path, "a.py", None, "def f(\0") == ""
    assert _note(tmp_path, "a.txt", None, "(((") == ""
    monkeypatch.setattr(syntax_check, "_syntax", lambda *a: 1 / 0)
    assert _note(tmp_path, "a.py", None, "def f(") == ""


def test_the_projects_own_ruff_and_tsc(tmp_path: Path, monkeypatch) -> None:
    ruff = tmp_path / ".venv" / "bin" / "ruff"
    ruff.parent.mkdir(parents=True)
    ruff.write_text('#!/bin/sh\nif grep -q "print(y)"; then echo "a.py:1:7: F821 Undefined name y"; fi\n')
    ruff.chmod(0o755)
    told = _note(tmp_path, "a.py", "x = 1\n", "print(y)\n")
    assert told == "The file is saved, but line 1 has a mistake (ruff F821: Undefined name y). Repair it now.\n1: print(y)"
    assert _note(tmp_path, "a.py", "print(y)\n", "print(y)\n\n") == ""

    tsc = tmp_path / "node_modules" / ".bin" / "tsc"
    tsc.parent.mkdir(parents=True)
    tsc.write_text("#!/bin/sh\necho 'a.ts(2,1): error TS2304: Cannot find name q.'\necho 'b.ts(1,1): error TS1: other'\n")
    tsc.chmod(0o755)
    (tmp_path / "tsconfig.json").write_text("{}")
    assert "line 2 has a mistake (tsc TS2304" in _note(tmp_path, "a.ts", "let a = 1\n", "let a = 1\nq()\n")
    # Said before about the old text, so it is not new
    assert _note(tmp_path, "a.ts", "let a = 1\nq()\n", "let a = 2\nq()\n") == ""

    monkeypatch.setattr(syntax_check, "_TSC_SECONDS", 0.2)
    tsc.write_text("#!/bin/sh\nsleep 1\n")
    assert syntax_check.note_for(tmp_path / "a.ts", tmp_path, "", "let b\n", "slow") == ""
    assert "slow" in syntax_check._SKIP_TSC
