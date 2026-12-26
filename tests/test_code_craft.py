"""Unit tests for deterministic code-craft nudges, repo style hints, and craft-review config."""

from __future__ import annotations

from pathlib import Path

import pytest

from harnass.config import HarnessConfig
from harnass.engine import code_craft, project_facts, prompt


def test_detects_oversized_python_function(tmp_path: Path) -> None:
    body = "\n".join(f"    x{i} = {i}" for i in range(90))
    code = f"def giant():\n{body}\n    return x0\n"
    note = code_craft.note_for(tmp_path / "app.py", None, code)
    assert "giant" in note and "smaller helpers" in note


def test_detects_bare_except_todo_and_stub_without_hard_blocking(tmp_path: Path) -> None:
    old = "def existing():\n    return 1\n"
    new = (
        old
        + "\ndef placeholder():\n    pass\n"
        + "\ndef risky():\n    try:\n        return 1\n    except:\n        return 0\n"
        + "# TODO: clean this up\n"
    )
    note = code_craft.note_for(tmp_path / "mod.py", old, new)
    assert note.startswith("Craft note (optional):")
    assert "stub" in note or "bare `except:`" in note or "TODO" in note


def test_detects_deep_nesting_and_duplicate_block(tmp_path: Path) -> None:
    dup = "\n".join(f"    result_val_{i} = compute_step(data, {i})" for i in range(6))
    code = f"def a(data):\n{dup}\n\ndef b(data):\n{dup}\n"
    note = code_craft.note_for(tmp_path / "dup.py", None, code)
    assert "duplicate" in note

    nested = (
        "def deep(x):\n"
        "    if x:\n"
        "        for i in x:\n"
        "            if i > 0:\n"
        "                while i > 1:\n"
        "                    if i % 2 == 0:\n"
        "                        return i\n"
    )
    nest_note = code_craft.note_for(tmp_path / "nest.py", None, nested)
    assert "deep nesting" in nest_note


def test_ignores_preexisting_issues_and_respects_off_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = "def stub():\n    pass\n"
    new = old + "\ndef clean(x: int) -> int:\n    return x + 1\n"
    assert code_craft.note_for(tmp_path / "ok.py", old, new) == ""

    monkeypatch.setenv(code_craft.OFF_ENV, "1")
    assert code_craft.note_for(tmp_path / "bad.py", None, "def stub():\n    pass\n") == ""


def test_ignores_prose_and_unchanged_code(tmp_path: Path) -> None:
    assert code_craft.note_for(tmp_path / "README.md", None, "# TODO fix\n") == ""
    assert code_craft.note_for(tmp_path / "a.py", "x = 1\n", "x = 1\n") == ""


def test_find_style_tools_and_config_default(tmp_path: Path) -> None:
    assert project_facts.find_style_tools(tmp_path) == ""
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\nline-length = 100\n")
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "eslint").write_text("")
    hint = project_facts.find_style_tools(tmp_path)
    assert hint == "Style tools: ruff, eslint."

    cfg = HarnessConfig(workspace_root=tmp_path, global_config_dir=tmp_path / "cfg", model_folders=[])
    assert cfg.code_craft_review is False
    # System prompt itself stays untouched and compact
    assert "Style tools" not in prompt.SYSTEM_PROMPT
    assert "Code craft review" not in prompt.SYSTEM_PROMPT
