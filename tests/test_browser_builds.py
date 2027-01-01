"""The app's own browser: getting it, trying it, what its system lacks, and going back to the version before."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import io
import json
import shutil
import stat
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from harnass.runtime import browser_builds, cdp
from harnass.runtime.browser_builds import BrowserBuilds, Build, BuildError, Pin, install_command, missing_libraries, read_pins, this_system
from harnass.runtime.cdp import StartError
from tests.fakes.github import FakeGitHub


OLD, NEW = "158.0.1.2", "159.0.8154.112"
FAKE = Path(__file__).parent / "fakes" / "cdp_flat.py"


@pytest.fixture
def server() -> Iterator[FakeGitHub]:
    """Only its files are used: what `app_files` holds, sent damaged or cut when asked to."""
    fake = FakeGitHub()
    yield fake
    fake.close()


def _archive(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            info = zipfile.ZipInfo(name)
            info.create_system, info.external_attr = 3, (stat.S_IFREG | 0o755) << 16
            zf.writestr(info, text)
    return buffer.getvalue()


def _pin(server: FakeGitHub, version: str, text: str = "", **files: str) -> dict[str, Pin]:
    """Publish a build whose program holds this text, and pin it."""
    data = _archive(files or {"shell/browser": text or f"Fake/{version}", "shell/icudtl.dat": "x" * 5000})
    server.app_files[f"{version}.zip"] = data
    build = Build(
        url=f"{server.address}/files/{version}.zip", size=len(data), sha256=hashlib.sha256(data).hexdigest(), program="shell/browser"
    )
    return {"chromium": Pin(version=version, builds={this_system(): build})}


async def _start(program: Path) -> str:
    """Instead of starting a browser: read what would come of it."""
    text = program.read_text()
    if not text.startswith("Fake/"):
        raise StartError("the browser ended with code 1", f"first line\n{text}")
    return text


def _builds(folder: Path, pins: dict[str, Pin]) -> BrowserBuilds:
    return BrowserBuilds(folder, start=_start, pins=pins)


def _here(folder: Path) -> list[str]:
    place = folder / "browsers" / "chromium"
    return sorted(p.name for p in place.iterdir()) if place.exists() else []


# ---------------------------------------------------------------- the pins


def test_the_pins_name_real_builds_and_invent_no_checksum() -> None:
    pin = read_pins()["chromium"]
    assert set(pin.builds) == {"linux-x64", "linux-arm64", "windows-x64", "macos-arm64", "macos-x64"}
    for system, build in pin.builds.items():
        name = Path(build.url).name
        assert build.url.startswith(f"https://storage.googleapis.com/chrome-for-testing-public/{pin.version}/") and name.startswith("chrome-headless-shell-")
        assert build.program == f"{name.removesuffix('.zip')}/chrome-headless-shell" + ".exe" * system.startswith("windows")
        assert 50_000_000 < build.size < 400_000_000
        assert build.sha256 == "" or len(bytes.fromhex(build.sha256)) == 32
    sums = [build.sha256 for build in pin.builds.values() if build.sha256]
    assert len(set(sums)) == len(sums)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda pins: pins["chromium"].builds[this_system()].__setattr__("sha256", ""), "checksum"),
        (lambda pins: pins["chromium"].builds.clear(), "no build of this browser for this kind of computer"),
        (lambda pins: pins.clear(), "no such browser"),
    ],
)
async def test_what_is_not_ready_is_never_downloaded(tmp_path: Path, server: FakeGitHub, change: Any, reason: str) -> None:
    pins = _pin(server, NEW)
    change(pins)
    builds = _builds(tmp_path, pins)
    assert reason in builds.state().why_not and builds.program() is None
    with pytest.raises(BuildError, match=reason):
        await builds.fetch()
    assert server.asked == [] and _here(tmp_path) == []


# ---------------------------------------------------------------- getting one


async def test_a_good_download_is_tried_and_used(tmp_path: Path, server: FakeGitHub) -> None:
    pins = _pin(server, NEW)
    builds = _builds(tmp_path, pins)
    size = pins["chromium"].builds[this_system()].size
    before = builds.state()
    assert (before.version, before.newest, before.size, before.update, before.problem) == ("", NEW, size, False, "")
    seen: list[int] = []
    steps: list[str] = []

    def progress(received: int) -> None:
        seen.append(received)
        steps.append(builds.state().step)
        assert builds.state().received == received and builds.program() is None  # not before it has started

    program = await builds.fetch(on_progress=progress)
    assert seen == sorted(seen) and seen[-1] == size and set(steps) == {"downloading"}
    assert program == builds.program() == tmp_path.resolve() / "browsers" / "chromium" / NEW / "shell" / "browser"
    assert _here(tmp_path) == [NEW]  # nothing left over
    after = builds.state()
    assert (after.version, after.step, after.error, after.problem, after.update) == (NEW, "", "", "", False)
    assert _builds(tmp_path, pins).program() == program  # the next start of the app knows it
    await builds.fetch()
    assert len(server.asked) == 1  # it is here and starts, so it is not downloaded again


@pytest.mark.parametrize(
    ("trouble", "reason"), [("damaged", "damaged"), ("cut", "interrupted|damaged"), ("gone", "interrupted")]
)
async def test_a_bad_download_leaves_nothing_and_the_old_one_stays(
    tmp_path: Path, server: FakeGitHub, trouble: str, reason: str
) -> None:
    old = await _builds(tmp_path, _pin(server, OLD)).fetch()
    builds = _builds(tmp_path, _pin(server, NEW))
    if trouble == "gone":
        server.app_files.clear()
    else:
        getattr(server, trouble).add(f"{NEW}.zip")
    with pytest.raises(BuildError, match=reason):
        await builds.fetch()
    state = builds.state()
    assert _here(tmp_path) == [OLD] and builds.program() == old and state.error and state.update and state.version == OLD
    server.damaged.clear()
    server.cut.clear()
    _pin(server, NEW)
    await builds.fetch()
    assert builds.state().version == NEW and not builds.state().error


async def test_a_download_that_is_larger_than_pinned_stops(tmp_path: Path, server: FakeGitHub) -> None:
    pins = _pin(server, NEW)
    server.app_files[f"{NEW}.zip"] += b"x" * 1_000_000
    with pytest.raises(BuildError, match="larger than expected"):
        await _builds(tmp_path, pins).fetch()
    assert _here(tmp_path) == []


@pytest.mark.parametrize("name", ["../../escaped", "/escaped"])
async def test_an_archive_that_wants_out_of_its_folder(tmp_path: Path, server: FakeGitHub, name: str) -> None:
    pins = _pin(server, NEW, **{"shell/browser": "Fake/1", name: "x"})
    with pytest.raises(BuildError, match="cannot be unpacked"):
        await _builds(tmp_path, pins).fetch()
    assert _here(tmp_path) == [] and not list(tmp_path.rglob("escaped")) and not Path("/escaped").exists()


async def test_no_room_is_said_before_and_during(tmp_path: Path, server: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    builds = _builds(tmp_path, _pin(server, NEW))
    with monkeypatch.context() as patch:
        patch.setattr(browser_builds.shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(1, 1, 0))
        with pytest.raises(BuildError, match="not enough free disk space"):
            await builds.fetch()
        assert server.asked == []
    real = Path.open

    class Full(io.BytesIO):
        def write(self, data: Any) -> int:
            raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", lambda self, *a, **k: Full() if self.name == "build.zip" else real(self, *a, **k))
        with pytest.raises(BuildError, match="The disk is full"):
            await builds.fetch()

    def full(*_: Any, **__: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(zipfile.ZipFile, "extract", full)
        with pytest.raises(BuildError, match="The disk is full"):
            await builds.fetch()
    assert _here(tmp_path) == [] and "disk is full" in builds.state().error


async def test_stopping_a_download_leaves_nothing_behind(tmp_path: Path, server: FakeGitHub) -> None:
    server.delay = 0.2
    builds = _builds(tmp_path, _pin(server, NEW))
    going = asyncio.Event()
    job = asyncio.create_task(builds.fetch(on_progress=lambda _: going.set()))
    await asyncio.wait_for(going.wait(), 5)
    with pytest.raises(BuildError, match="at the moment"):  # only one at a time
        await builds.fetch()
    with pytest.raises(BuildError, match="at the moment"):
        builds.remove()
    job.cancel()
    await asyncio.wait({job})
    assert job.cancelled() and builds.state().step == "" and _here(tmp_path) == []


async def test_what_a_power_cut_left_is_cleaned(tmp_path: Path, server: FakeGitHub) -> None:
    for name in (".download-abc/new", f".old-{OLD}/shell"):
        (tmp_path / "browsers/chromium" / name).mkdir(parents=True)
    builds = _builds(tmp_path, _pin(server, NEW))
    assert builds.state().version == ""
    await builds.fetch()
    assert _here(tmp_path) == [NEW]


# ---------------------------------------------------------------- which one is used


async def test_a_new_one_that_does_not_start_leaves_the_old_one_in_use(tmp_path: Path, server: FakeGitHub) -> None:
    old = await _builds(tmp_path, _pin(server, OLD)).fetch()
    builds = _builds(tmp_path, _pin(server, NEW, "No usable sandbox!"))
    with pytest.raises(BuildError) as caught:
        await builds.fetch()
    assert str(caught.value) == (
        f"It does not start: the browser ended with code 1. It said: No usable sandbox! Version {OLD} is used as before."
    )
    state = builds.state()
    assert builds.program() == old and state.version == OLD and state.problem == state.error == str(caught.value) and state.update
    assert _here(tmp_path) == [OLD, NEW]
    again = _builds(tmp_path, _pin(server, NEW))  # the app was started anew, and what was wrong is repaired
    assert again.state().problem == "It is here, but it has not started yet." and again.program() == old
    (tmp_path / "browsers/chromium" / NEW / "shell/browser").write_text("Fake/now it does")
    asked = len(server.asked)
    assert await again.try_out() == "" and again.state().version == NEW and again.state().previous == OLD
    assert again.state().problem == "" and len(server.asked) == asked


async def test_a_copy_that_broke_is_found_and_fetched_again(tmp_path: Path, server: FakeGitHub) -> None:
    builds = _builds(tmp_path, _pin(server, NEW))
    program = await builds.fetch()
    program.write_text("half of it is gone")
    assert "half of it is gone" in await builds.try_out()
    assert builds.program() is None and builds.state().problem
    assert await builds.fetch() == program and program.read_text() == f"Fake/{NEW}" and len(server.asked) == 2
    program.unlink()
    assert builds.program() is None and builds.state().version == ""
    assert "its program is missing" in await builds.try_out()
    await builds.fetch()
    assert builds.program() == program and builds.state().problem == ""


async def test_going_back_to_the_version_before(tmp_path: Path, server: FakeGitHub) -> None:
    for version in ("99.0.1.1", OLD):  # 99 is older than 158
        await _builds(tmp_path, _pin(server, version)).fetch()
    builds = _builds(tmp_path, _pin(server, NEW))
    await builds.fetch()
    assert _here(tmp_path) == [OLD, NEW] and builds.state().previous == OLD  # one to go back to is enough
    builds.go_back()
    state = builds.state()
    assert (state.version, state.previous, state.update) == (OLD, "", True) and builds.program().read_text() == f"Fake/{OLD}"
    with pytest.raises(BuildError, match="no earlier version"):
        builds.go_back()
    await builds.fetch()
    builds.remove()
    assert _here(tmp_path) == [] and builds.program() is None and await builds.try_out() == "It is not on this computer."


async def test_a_running_browser_is_not_deleted_on_windows(tmp_path: Path, server: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    builds = _builds(tmp_path, _pin(server, NEW))
    program = await builds.fetch()

    def held(*_: Any) -> None:
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(browser_builds, "put_in_place", held)
    with pytest.raises(BuildError, match="is running"):
        builds.remove()
    assert builds.program() == program


async def test_a_folder_copied_from_another_computer(tmp_path: Path, server: FakeGitHub) -> None:
    """For people without internet: the folder is put there by hand, and is used once it has started here."""
    folder = tmp_path / "browsers/chromium" / NEW / "shell"
    folder.mkdir(parents=True)
    (folder / "browser").write_text("Fake/copied")
    builds = _builds(tmp_path, _pin(server, NEW))
    assert builds.program() is None
    assert await builds.fetch() == builds.program() == folder.resolve() / "browser" and server.asked == []


@pytest.mark.skipif(sys.platform == "win32", reason="a script is no program there")
async def test_a_program_out_of_an_archive_really_starts(tmp_path: Path, server: FakeGitHub) -> None:
    """With the connection that the app will use. Before, it lost the mark that it may run."""

    async def start(program: Path) -> str:
        connection = await cdp.start(str(program), profile=tmp_path)
        await connection.close()
        return str(connection.version["product"])

    pins = _pin(server, NEW, f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
    builds = BrowserBuilds(tmp_path, start=start, pins=pins)
    await builds.fetch()
    note = json.loads((tmp_path / "browsers/chromium" / NEW / ".works").read_text())
    assert note == {"program": "shell/browser", "said": "HeadlessChrome/159.0.0.0"}


# ---------------------------------------------------------------- what the system lacks


LDD = """\tlinux-vdso.so.1 (0x00007ffd)
\tlibc.so.6 => /lib/x86_64-linux-gnu/libc.so.6 (0x00007f)
\tlibnss3.so => not found
\tlibasound.so.2 => not found
\tlibnss3.so => not found
\tlibstrange.so.7 => not found
"""


def _tools(folder: Path, monkeypatch: pytest.MonkeyPatch, *names: str, ldd: str = "") -> None:
    """A system with these programs only."""
    folder.mkdir()
    (folder / "said").write_text(ldd)
    for name in names:
        (folder / name).write_text(f'#!/bin/sh\nexec /bin/cat "{folder / "said"}"\n')
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(folder))


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux leaves libraries to the system")
async def test_missing_libraries_are_named_with_the_command(tmp_path: Path, server: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_builds, "_DPKG", tmp_path)
    _tools(tmp_path / "bin", monkeypatch, "ldd", "apt-get", ldd=LDD)
    builds = _builds(tmp_path, _pin(server, NEW, "error while loading shared libraries"))
    with pytest.raises(BuildError) as caught:
        await builds.fetch()
    assert str(caught.value) == "It needs libraries that this system does not have: libnss3.so, libasound.so.2, libstrange.so.7."
    assert caught.value.command == builds.state().command == "sudo apt install libnss3 libasound2"
    with pytest.raises(BuildError, match="libnss3"):  # the download is good, so it is not repeated
        await builds.fetch()
    assert len(server.asked) == 1
    (tmp_path / "browsers/chromium" / NEW / "shell/browser").write_text("Fake/with the libraries")
    await builds.fetch()
    assert builds.state().version == NEW and builds.state().command == "" and len(server.asked) == 1


@pytest.mark.parametrize(
    ("tool", "command"),
    [
        ("apt-get", "sudo apt install libnss3 libasound2"),
        ("dnf", "sudo dnf install 'libnss3.so()(64bit)' 'libnssutil3.so()(64bit)' 'libasound.so.2()(64bit)' 'libstrange.so.7()(64bit)'"),
        ("zypper", "sudo zypper install 'libnss3.so()(64bit)' 'libnssutil3.so()(64bit)' 'libasound.so.2()(64bit)' 'libstrange.so.7()(64bit)'"),
        ("pacman", "sudo pacman -S --needed nss alsa-lib"),
        ("emerge", ""),
    ],
)
def test_the_command_for_each_kind_of_linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str, command: str) -> None:
    monkeypatch.setattr(browser_builds.shutil, "which", lambda name: name if name == tool else None)
    monkeypatch.setattr(browser_builds, "_DPKG", tmp_path)
    missing = ["libnss3.so", "libnssutil3.so", "libasound.so.2", "libstrange.so.7"]
    assert install_command(missing) == command
    assert install_command(["libstrange.so.7"]) == ("" if tool in ("apt-get", "pacman", "emerge") else f"sudo {tool} install 'libstrange.so.7()(64bit)'")
    (tmp_path / "libapt-pkg6.0t64:amd64.list").touch()  # Ubuntu 24.04 and Debian 13 have new names
    assert install_command(missing) == command.replace("libasound2", "libasound2t64")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux leaves libraries to the system")
def test_a_system_that_is_too_old_and_one_without_ldd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    program = tmp_path / "browser"
    program.touch()
    old = f"{program}: /lib/libc.so.6: version `GLIBC_2.9' not found (required by x)\n{program}: version `GLIBC_2.38' not found (required by x)\n"
    _tools(tmp_path / "old", monkeypatch, "ldd", ldd=old + LDD)
    assert missing_libraries(program)[1] == "GLIBC 2.38"
    assert str(browser_builds._explain(program, StartError("x"))) == "This system is too old for it: it needs GLIBC 2.38 or newer."
    _tools(tmp_path / "none", monkeypatch)
    assert missing_libraries(program) == ([], "")
    assert str(browser_builds._explain(program, StartError("the browser did not start in time"))) == "It does not start: the browser did not start in time."


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux leaves libraries to the system")
def test_ldd_of_this_computer() -> None:
    if shutil.which("ldd"):
        assert missing_libraries(Path(sys.executable).resolve()) == ([], "")
