"""Unpacking a .zip: programs may still run, and nothing lands or leads outside its folder."""

from __future__ import annotations

import os
import stat
import sys
import zipfile
from pathlib import Path

import pytest

from harnass.runtime.engines import EngineError
from harnass.runtime.official import unpack


LINK = stat.S_IFLNK | 0o755
only_with_links = pytest.mark.skipif(sys.platform == "win32", reason="Windows makes no links for everybody")


def _zip(path: Path, members: list[tuple[str, str, int]]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, text, mode in members:
            info = zipfile.ZipInfo(name)
            info.create_system, info.external_attr = 3, mode << 16
            zf.writestr(info, text)
    return path


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such mark")
def test_programs_keep_the_mark_that_they_may_run(tmp_path: Path) -> None:
    program, plain, old = stat.S_IFREG | 0o6777, stat.S_IFREG | 0o644, 0
    archive = _zip(tmp_path / "a.zip", [("b/", "", stat.S_IFDIR | 0o755), ("b/shell", "x", program), ("b/icudtl.dat", "x", plain), ("old.exe", "x", old)])
    unpack(archive, tmp_path / "out")
    modes = {name: stat.S_IMODE((tmp_path / "out" / name).stat().st_mode) for name in ("b/shell", "b/icudtl.dat", "old.exe")}
    # Nothing else of what the archive says counts: no rights of another user, and nobody else may change it
    assert modes["b/shell"] & 0o111 == 0o111 and modes["b/shell"] & ~0o111 == modes["b/icudtl.dat"]
    assert modes["b/icudtl.dat"] & 0o111 == 0 and modes["old.exe"] == modes["b/icudtl.dat"]


APP = [
    ("Chrome.app/Contents/Frameworks/F.framework/Versions/159.0/F", "code", stat.S_IFREG | 0o755),
    ("Chrome.app/Contents/Frameworks/F.framework/F", "Versions/Current/F", LINK),
    ("Chrome.app/Contents/Frameworks/F.framework/Versions/Current", "159.0", LINK),
]


@only_with_links
def test_the_links_of_a_macos_app(tmp_path: Path) -> None:
    archive = _zip(tmp_path / "a.zip", APP)
    with pytest.raises(EngineError, match="cannot be unpacked"):  # nobody said that links belong there
        unpack(archive, tmp_path / "no")
    unpack(archive, tmp_path / "out", links=True)
    framework = tmp_path / "out/Chrome.app/Contents/Frameworks/F.framework"
    assert os.readlink(framework / "F") == "Versions/Current/F" and (framework / "F").read_text() == "code"


@only_with_links
@pytest.mark.parametrize(
    "members",
    [
        [("a", "/etc/passwd", LINK)],
        [("a", "../secret", LINK)],
        [("d/a", "../../secret", LINK)],
        [("a", "", LINK)],
        [("a", "x" * 2000, LINK)],
        [("a", "b\0c", LINK)],
        # Each one looks harmless, but together they lead out
        [("p/q/up", "../..", LINK), ("p/q/out", "up/../secret", LINK)],
        # A link that is put down through another one
        [("d/up", "..", LINK), ("d/up/../../out", "d", LINK)],
        [("p/q/up", "../..", LINK), ("p/q/up/../out", "x", LINK)],
        # A file and a link with the same name
        [("a", "text", stat.S_IFREG | 0o644), ("a", "b", LINK)],
    ],
)
def test_links_that_lead_outside_are_refused(tmp_path: Path, members: list[tuple[str, str, int]]) -> None:
    (tmp_path / "secret").write_text("mine")
    archive = _zip(tmp_path / "a.zip", members)
    with pytest.raises(EngineError, match="cannot be unpacked"):
        unpack(archive, tmp_path / "out", links=True)
    assert not [p for p in (tmp_path / "out").rglob("*") if p.is_symlink()]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.zip", "out", "secret"] and (tmp_path / "secret").read_text() == "mine"


@only_with_links
def test_nothing_is_written_through_a_link(tmp_path: Path) -> None:
    """Files come first, whatever the order in the archive, so a link cannot send them elsewhere."""
    archive = _zip(tmp_path / "a.zip", [("here", "there", LINK), ("here/file", "x", stat.S_IFREG | 0o644)])
    with pytest.raises(EngineError, match="cannot be unpacked"):
        unpack(archive, tmp_path / "out", links=True)
    assert not (tmp_path / "out/there").exists()


@pytest.mark.parametrize("name", ["../outside", "d/../../outside", "/outside"])
def test_files_outside_are_still_refused(tmp_path: Path, name: str) -> None:
    archive = _zip(tmp_path / "a.zip", [("good", "x", stat.S_IFREG | 0o644), (name, "x", stat.S_IFREG | 0o644)])
    for links in (False, True):
        with pytest.raises(EngineError, match="cannot be unpacked"):
            unpack(archive, tmp_path / "out", links=links)
    assert list((tmp_path / "out").iterdir()) == [] and not (tmp_path / "outside").exists()
