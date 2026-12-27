"""A finished file gets its real name on every system. Windows refuses that for a file that is still open."""

import os
from pathlib import Path
from typing import Any

import pytest

from harnass import in_place
from harnass.engine.name_check import NameCheck  # noqa: F401  (loads the tools in the right order)
from harnass.runtime import downloads
from harnass.runtime.downloads import _PartFile


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Pretend to be Windows. Returns the pauses that were made."""
    pauses: list[float] = []
    monkeypatch.setattr(in_place.sys, "platform", "win32")
    monkeypatch.setattr(in_place.time, "sleep", pauses.append)
    return pauses


def _held_by_a_scanner(monkeypatch: pytest.MonkeyPatch, times: int) -> None:
    real, left = os.replace, [times]

    def replace(draft: Any, target: Any) -> None:
        if left[0]:
            left[0] -= 1
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        real(draft, target)

    monkeypatch.setattr(in_place.os, "replace", replace)


def test_a_file_that_a_scanner_reads_for_a_moment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: list[float]) -> None:
    (tmp_path / "a.part").write_text("new")
    (tmp_path / "a").write_text("old")
    _held_by_a_scanner(monkeypatch, 3)
    in_place.put_in_place(tmp_path / "a.part", tmp_path / "a")
    assert (tmp_path / "a").read_text() == "new" and len(windows) == 3


def test_a_file_that_stays_in_use_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: list[float]) -> None:
    (tmp_path / "a.part").write_text("new")
    _held_by_a_scanner(monkeypatch, 99)
    with pytest.raises(PermissionError):
        in_place.put_in_place(tmp_path / "a.part", tmp_path / "a")
    assert 4 < sum(windows) < 10 and (tmp_path / "a.part").exists()


def test_other_systems_do_not_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(in_place.sys, "platform", "linux")
    monkeypatch.setattr(in_place.time, "sleep", lambda _s: pytest.fail("nothing to wait for"))
    _held_by_a_scanner(monkeypatch, 1)
    (tmp_path / "a.part").write_text("new")
    with pytest.raises(PermissionError):
        in_place.put_in_place(tmp_path / "a.part", tmp_path / "a")
    in_place.delete(tmp_path / "a.part")
    in_place.delete(tmp_path / "a.part")  # it is gone already
    assert not (tmp_path / "a.part").exists()


@pytest.mark.parametrize("right", [True, False])
def test_a_download_is_closed_before_it_is_renamed_or_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, right: bool) -> None:
    part = _PartFile(tmp_path / "m.gguf.1234.part")
    part.write(b"model")
    seen: list[str] = []

    def closed(name: str, real: Any) -> Any:
        def do(*paths: Path) -> None:
            assert part._file.closed, "Windows refuses this while the file is open"
            seen.append(name)
            real(*paths)

        return do

    monkeypatch.setattr(downloads, "put_in_place", closed("rename", in_place.put_in_place))
    monkeypatch.setattr(downloads, "delete", closed("delete", in_place.delete))
    assert part.finish(part._sum.hexdigest() if right else "0" * 64, tmp_path / "m.gguf") is right
    part.close()  # twice does no harm
    assert seen == (["rename"] if right else ["delete"])
    assert [p.name for p in tmp_path.iterdir()] == (["m.gguf"] if right else [])
