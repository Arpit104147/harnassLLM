"""Packs the backend with its own Python, so that an installed app needs nothing else.

GitHub's servers run this with PyInstaller, see .github/workflows/release.yml.
"""

import pkgutil
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

from harnass.tools.data_sandbox import USUAL_MODULES


# These are loaded by name while the program runs, so PyInstaller cannot see that they are needed
LOADED_BY_NAME = [
    *(module.name for module in pkgutil.iter_modules() if module.name.startswith("tree_sitter")),
    *collect_submodules("uvicorn"),
    *collect_submodules("ddgs"),
    *collect_submodules("dateparser.data"),
    *USUAL_MODULES,
]

BACKEND = Path(SPECPATH).parent / "backend"  # noqa: F821

parts = Analysis(  # noqa: F821
    [str(BACKEND / "harnass" / "__main__.py")],
    pathex=[str(BACKEND)],
    hiddenimports=LOADED_BY_NAME,
    datas=[
        *collect_data_files("harnass"),
        *collect_data_files("trafilatura"),
        *collect_data_files("dateparser"),
        *copy_metadata("harnassllm", recursive=True),
    ],
    excludes=["evals", "tkinter"],
)
program = EXE(  # noqa: F821
    PYZ(parts.pure),  # noqa: F821
    parts.scripts,
    name="harnassllm",
    exclude_binaries=True,
    # As a file of its own, because the AppImage tools rewrite programs and would damage it
    append_pkg=False,
)
COLLECT(program, parts.binaries, parts.datas, name="harnassllm")  # noqa: F821
