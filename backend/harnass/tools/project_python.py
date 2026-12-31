"""Finds where the packages of a project's Python lie, for programs that read them. The Python itself is never started."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

_COMMENT_RE = re.compile(r'("(?:[^"\\\n]|\\.)*")|//[^\n]*|/\*[\s\S]*?\*/|,(?=\s*[}\]])')


def main_folder(root: Path) -> Path:
    """The project that a folder belongs to. A chat in a worktree of its own works in `.harness/worktrees/` of it."""
    above = root.parents
    return above[2] if len(above) > 2 and (above[1].name, above[0].name) == (".harness", "worktrees") else root


def package_folders(root: Path) -> list[str]:
    """The site-packages of the Python that a project uses. Nothing for one that lies elsewhere, unless it is active now."""
    from harnass.tools.pty_runner import find_python_environment  # here, because it loads the permissions

    folders = list(dict.fromkeys((root, main_folder(root))))
    active = [Path(place).resolve() for name in ("VIRTUAL_ENV", "CONDA_PREFIX") if (place := os.environ.get(name))]
    choices = [*(place for folder in folders for place in _named_in_settings(folder)), find_python_environment(*folders), *active]
    for environment in choices:
        if environment is None or not environment.is_dir():
            continue
        real = environment.resolve()
        if real in active or any(real.is_relative_to(folder) for folder in folders):
            if found := [str(place) for place in _packages(environment) if place.resolve().is_relative_to(real)]:
                return found
    return []


def _packages(environment: Path) -> list[Path]:
    places = [environment / "Lib" / "site-packages", *sorted(environment.glob("lib/python3*/site-packages"))]
    return [place for place in places if place.is_dir()]


def _named_in_settings(folder: Path) -> Iterator[Path]:
    """The Python that the project's settings for VS Code name, as the folder of its environment."""
    try:
        text = (folder / ".vscode" / "settings.json").read_text("utf-8")
        settings: Any = json.loads(_COMMENT_RE.sub(lambda found: found[1] or "", text))
    except (OSError, ValueError, RecursionError):
        return
    for name in ("python.defaultInterpreterPath", "python.pythonPath"):
        said = settings.get(name) if isinstance(settings, dict) else None
        if isinstance(said, str) and said:
            place = Path(re.sub(r"\$\{workspace(?:Folder|Root)\}", lambda _: str(folder), said))
            place = place if place.is_absolute() else folder / place
            # Either the folder itself or the program in its `bin` or `Scripts`
            yield place if place.is_dir() else place.parent.parent if place.parent.name.lower() in ("bin", "scripts") else place.parent
