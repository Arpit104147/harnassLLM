"""No browser of the app stays behind, and none is ended that is not the app's own. Small programs stand in for browsers."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from harnass import end_program
from harnass.runtime import browser_leftovers as leftovers
from harnass.runtime.browser_leftovers import Unclear, check_profile, end_leftovers, kept, look_at
from tests.real_browser import missing

APP = str(Path(__file__).parent / "fakes" / "killed_app.py")
WINDOWS = sys.platform == "win32"
ENDED_FROM_OUTSIDE = WINDOWS or bool(end_program.ends_with_app())


@pytest.fixture(autouse=True)
def own_folder_for_temporary_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The profiles of these tests lie beside nobody else's."""
    folder = tmp_path / "temporary"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    for name in ("TMPDIR", "TEMP", "TMP"):  # for the programs that a test starts
        monkeypatch.setenv(name, str(folder))
    return folder


@pytest.fixture
def config(tmp_path: Path) -> Path:
    return tmp_path / "config"


class App:
    def __init__(self, config: Path, *how: str) -> None:
        self.process = subprocess.Popen([sys.executable, APP, str(config), *how], stdout=subprocess.PIPE)
        assert self.process.stdout
        said = json.loads(self.process.stdout.readline())
        self.profile = Path(said["profile"])
        self.browser, self.numbers = said["started"], {said["started"], said["browser"], said["page"]}

    def kill(self) -> None:
        """As the system or a person does it: the app runs no line of code any more."""
        self.process.kill()
        self.process.wait()
        if self.process.stdout:
            self.process.stdout.close()

    def still_there(self) -> list[int]:
        return [number for number in self.numbers if look_at(number) is not None]


@pytest.fixture
def start(config: Path) -> Iterator[Callable[..., App]]:
    apps: list[App] = []

    def go(*how: str) -> App:
        apps.append(App(config, *how))
        return apps[-1]

    yield go
    for app in apps:
        app.kill()
    end_leftovers(config)


def _wait(is_so: Callable[[], Any], seconds: float = 10.0) -> bool:
    limit = time.monotonic() + seconds
    while not is_so():
        if time.monotonic() > limit:
            return False
        time.sleep(0.02)
    return True


def _notes(config: Path) -> list[Path]:
    folder = config / "browsers" / "running"
    return list(folder.iterdir()) if folder.is_dir() else []


# ---------------------------------------------------------------- the app is killed


@pytest.mark.parametrize("manner", ["listens", "hangs"])
def test_a_killed_app_leaves_no_browser(start: Callable[..., App], config: Path, manner: str) -> None:
    app = start(manner)
    assert len(app.still_there()) >= 2 and app.profile.is_dir()
    app.kill()
    if manner == "listens" or ENDED_FROM_OUTSIDE:
        assert _wait(lambda: not app.still_there()), "nobody has ended it"  # and no code of the app has run for that
    assert end_leftovers(config) == (0 if manner == "listens" or ENDED_FROM_OUTSIDE else 1)
    assert _wait(lambda: not app.still_there())
    assert not app.profile.exists() and not _notes(config)


def test_what_nobody_has_ended_ends_at_the_next_start(start: Callable[..., App], config: Path) -> None:
    app = start("hangs", "alone")  # as on macOS, where the system does nothing
    app.kill()
    assert not _wait(lambda: app.browser not in app.still_there(), 0.5)
    assert end_leftovers(config) == 1 and look_at(app.browser) is None
    assert _wait(lambda: not app.still_there()), "what the browser has started must end too"
    assert not app.profile.exists() and not _notes(config)
    assert end_leftovers(config) == 0


def test_a_second_window_keeps_its_browser(start: Callable[..., App], config: Path) -> None:
    killed, other = start("hangs", "alone"), start("hangs", "alone")
    killed.kill()
    assert end_leftovers(config) == 1
    assert not killed.still_there() or _wait(lambda: not killed.still_there())
    assert len(other.still_there()) == len(other.numbers)
    assert (other.profile / "Cookies").is_file() and [n.stem for n in _notes(config)] == [other.profile.name]


# ---------------------------------------------------------------- what a note says may be wrong by now


@pytest.fixture
def stranger() -> Iterator[subprocess.Popen[bytes]]:
    """A program that is none of the app's business."""
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=not WINDOWS)
    yield process
    process.kill()
    process.wait()


def _gone() -> int:
    """The number of a program that has ended."""
    process = subprocess.Popen([sys.executable, "-c", ""])
    process.wait()
    return process.pid


def _leave(config: Path, folder: Path, **other: Any) -> Path:
    """A note of an app that was killed, and the profile folder it names."""
    profile = folder / f"harnass-browser-{os.urandom(8).hex()}"
    profile.mkdir(mode=0o700)
    (profile / "Cookies").write_text("x", "utf-8")
    boot, names = leftovers._where()
    note = {
        "profile": str(profile), "program": sys.executable, "boot": boot, "names": names,
        "app": _gone(), "app_started": "1", "pid": 0, "started": "", "file": "", **other,
    }  # fmt: skip
    path = config / "browsers" / "running" / f"{Path(note['profile']).name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(note), "utf-8")
    return profile


def _facts(process: subprocess.Popen[bytes]) -> dict[str, Any]:
    assert _wait(lambda: (found := look_at(process.pid)) is not None and "python" in found.program.lower())
    found = look_at(process.pid)
    assert found
    return {"pid": process.pid, "started": found.started, "file": found.program}


def test_a_number_that_was_given_away_again(
    config: Path, stranger: subprocess.Popen[bytes], own_folder_for_temporary_files: Path
) -> None:
    profile = _leave(config, own_folder_for_temporary_files, **{**_facts(stranger), "started": "1"})
    assert end_leftovers(config) == 0
    assert stranger.poll() is None  # the same number and the same program, but another start
    assert not profile.exists() and not _notes(config)


def test_another_program_is_never_ended(
    config: Path, stranger: subprocess.Popen[bytes], own_folder_for_temporary_files: Path
) -> None:
    profile = _leave(config, own_folder_for_temporary_files, **{**_facts(stranger), "file": "/opt/chrome", "program": "/opt/chrome"})
    assert end_leftovers(config) == 0
    assert stranger.poll() is None
    assert profile.exists() and _notes(config)  # nobody knows what runs there, so nothing is touched


def test_the_same_name_says_nothing(config: Path, stranger: subprocess.Popen[bytes], own_folder_for_temporary_files: Path) -> None:
    _leave(config, own_folder_for_temporary_files, **{**_facts(stranger), "pid": _gone()})
    assert end_leftovers(config) == 0
    assert stranger.poll() is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="elsewhere, start times do not count from the start of the computer")
def test_numbers_of_an_earlier_start_of_the_computer_or_of_a_container_do_not_count(
    config: Path, stranger: subprocess.Popen[bytes], own_folder_for_temporary_files: Path
) -> None:
    profile = _leave(config, own_folder_for_temporary_files, **_facts(stranger), names="pid:[1]")
    assert end_leftovers(config) == 0
    assert stranger.poll() is None and profile.exists() and _notes(config)
    before = _leave(config, own_folder_for_temporary_files, **_facts(stranger), boot="another", names="pid:[1]")
    assert end_leftovers(config) == 0
    assert stranger.poll() is None and not before.exists() and len(_notes(config)) == 1


def test_an_app_that_could_not_be_asked_about_itself_still_counts(config: Path, own_folder_for_temporary_files: Path) -> None:
    profile = _leave(config, own_folder_for_temporary_files, app=os.getpid(), app_started="")
    assert end_leftovers(config) == 0 and profile.exists() and _notes(config)


def test_what_the_system_does_not_say_is_left_alone(
    config: Path, own_folder_for_temporary_files: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = _leave(config, own_folder_for_temporary_files)

    def unclear(pid: int) -> None:
        raise Unclear(pid)

    monkeypatch.setattr(leftovers, "look_at", unclear)
    assert end_leftovers(config) == 0 and profile.exists() and _notes(config)


# ---------------------------------------------------------------- only folders that the app has made


def test_the_profile_of_a_person_is_never_touched(config: Path, tmp_path: Path, own_folder_for_temporary_files: Path) -> None:
    home = tmp_path / "home" / ".config" / "google-chrome"
    home.mkdir(parents=True)
    (home / "Cookies").write_text("logins", "utf-8")
    wrong_name = own_folder_for_temporary_files / "harnass-browser-notes"
    wrong_name.mkdir()
    right_name = home / "harnass-browser-0123456789abcdef"
    right_name.mkdir()
    file = own_folder_for_temporary_files / "harnass-browser-00000000000000aa"
    file.write_text("no folder", "utf-8")
    for profile in (home, wrong_name, right_name, file, own_folder_for_temporary_files, tmp_path / "missing"):
        with pytest.raises(PermissionError, match="did not make it"):
            check_profile(profile)
        _leave(config, own_folder_for_temporary_files, profile=str(profile))
    assert end_leftovers(config) == 0
    assert (home / "Cookies").read_text("utf-8") == "logins" and wrong_name.is_dir() and right_name.is_dir() and file.is_file()
    assert [n.stem for n in _notes(config)] == [right_name.name]  # perhaps the temporary files lie there at the next start


@pytest.mark.skipif(WINDOWS, reason="links need a right there")
def test_a_link_is_not_followed(config: Path, tmp_path: Path, own_folder_for_temporary_files: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "Cookies").write_text("logins", "utf-8")
    link = own_folder_for_temporary_files / "harnass-browser-00000000000000ab"
    link.symlink_to(home)
    with pytest.raises(PermissionError):
        check_profile(link)
    _leave(config, own_folder_for_temporary_files, profile=str(link))
    inside = _leave(config, own_folder_for_temporary_files)
    (inside / "out").symlink_to(home)
    end_leftovers(config)
    assert (home / "Cookies").is_file() and link.is_symlink() and not inside.exists()


@pytest.mark.skipif(not WINDOWS, reason="only Windows has them")
def test_a_junction_is_not_followed(config: Path, tmp_path: Path, own_folder_for_temporary_files: Path) -> None:
    import _winapi

    home = tmp_path / "home"
    home.mkdir()
    (home / "Cookies").write_text("logins", "utf-8")
    link = own_folder_for_temporary_files / "harnass-browser-00000000000000af"
    _winapi.CreateJunction(str(home), str(link))
    with pytest.raises(PermissionError):
        check_profile(link)
    _leave(config, own_folder_for_temporary_files, profile=str(link))
    end_leftovers(config)
    assert (home / "Cookies").is_file() and link.is_junction()


@pytest.mark.skipif(WINDOWS, reason="folders have owners in another way there")
def test_a_folder_of_somebody_else_is_refused(own_folder_for_temporary_files: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile = own_folder_for_temporary_files / "harnass-browser-00000000000000ac"
    profile.mkdir()
    check_profile(profile)
    monkeypatch.setattr(os, "getuid", lambda: 12_345)
    with pytest.raises(PermissionError):
        check_profile(profile)


def test_a_browser_of_the_snap_store_has_a_place_it_can_see(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    place = leftovers._place_for("/snap/bin/chromium")
    assert place == tmp_path / "snap" / "chromium" / "common" and place.is_dir()
    profile = place / "harnass-browser-00000000000000ad"
    profile.mkdir()
    check_profile(profile)
    assert leftovers._place_for(sys.executable) == Path(tempfile.gettempdir())


# ---------------------------------------------------------------- the usual life


async def test_each_browser_gets_a_new_empty_folder_that_goes_with_it(config: Path) -> None:
    async with kept(config, sys.executable) as one, kept(config, sys.executable) as two:
        assert one.profile != two.profile and not any(one.profile.iterdir())
        check_profile(one.profile)
        assert WINDOWS or one.profile.stat().st_mode & 0o777 == 0o700
        (one.profile / "Default").mkdir()
        (one.profile / "Default" / "Cookies").write_text("x", "utf-8")
        assert len(_notes(config)) == 2
        assert end_leftovers(config) == 0 and one.profile.is_dir() and two.profile.is_dir()  # its own are in use
    assert not one.profile.exists() and not two.profile.exists() and not _notes(config)


async def test_the_note_is_there_before_the_folder_and_goes_after_it(config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[bool, int]] = []
    make, delete = Path.mkdir, leftovers.delete_folder

    def making(path: Path, *args: Any, **kwargs: Any) -> None:
        if path.name.startswith("harnass-browser-"):
            seen.append((path.exists(), len(_notes(config))))
        make(path, *args, **kwargs)

    def deleting(path: Path) -> None:
        delete(path)
        seen.append((path.exists(), len(_notes(config))))

    monkeypatch.setattr(Path, "mkdir", making)
    monkeypatch.setattr(leftovers, "delete_folder", deleting)
    with pytest.raises(RuntimeError, match="a page"):
        async with kept(config, sys.executable):
            raise RuntimeError("a page went wrong")
    assert seen == [(False, 1), (False, 1)] and not _notes(config)


async def test_a_note_says_who_it_is_and_no_secret(config: Path, stranger: subprocess.Popen[bytes]) -> None:
    async with kept(config, sys.executable) as own:
        own.begun(stranger.pid)
        own.answered()
        note = json.loads(_notes(config)[0].read_text("utf-8"))
    assert set(note) == {"profile", "program", "boot", "names", "app", "app_started", "pid", "started", "file"}
    assert note["app"] == os.getpid() and note["pid"] == stranger.pid and note["started"] and note["file"]
    assert stranger.poll() is None or WINDOWS  # only the job of Windows ends programs here. Else whoever started it does


async def test_a_browser_works_without_a_note(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    config = tmp_path / "config"
    config.write_text("a file where a folder should be", "utf-8")
    async with kept(config, sys.executable) as own:
        own.begun(os.getpid() if not WINDOWS else 0)
        assert own.profile.is_dir()
    assert not own.profile.exists() and "No note about the browser" in caplog.text
    assert end_leftovers(config) == 0


async def test_a_folder_that_cannot_be_deleted_waits_for_the_next_start(config: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def held(path: Path) -> None:
        raise PermissionError(path)

    with monkeypatch.context() as patch:
        patch.setattr(leftovers, "delete_folder", held)
        patch.setattr(time, "sleep", lambda seconds: None)
        async with kept(config, sys.executable) as own:
            pass
    assert own.profile.exists()
    [path] = _notes(config)
    path.write_text(path.read_text("utf-8").replace(f'"app": {os.getpid()}', f'"app": {_gone()}'), "utf-8")
    assert end_leftovers(config) == 0
    assert not own.profile.exists() and not _notes(config)


@pytest.mark.parametrize("text", ["", "{", "[]", '{"pid": 1}', "null"])
def test_a_note_that_cannot_be_read_is_forgotten(config: Path, text: str) -> None:
    folder = config / "browsers" / "running"
    folder.mkdir(parents=True)
    (folder / "harnass-browser-00000000000000ae.json").write_text(text, "utf-8")
    (folder / "half.draft").write_text("{", "utf-8")
    os.utime(folder / "half.draft", (1, 1))
    (folder / "now.draft").write_text("{", "utf-8")
    (folder / "something else").write_text("x", "utf-8")
    assert end_leftovers(config) == 0
    assert {n.name for n in _notes(config)} == {"now.draft", "something else"}


def test_a_note_with_a_wrong_kind_of_number_is_no_note(config: Path, own_folder_for_temporary_files: Path) -> None:
    profile = _leave(config, own_folder_for_temporary_files, pid="1")
    assert end_leftovers(config) == 0 and profile.exists() and not _notes(config)


def test_without_any_note_nothing_happens(config: Path) -> None:
    assert end_leftovers(config) == 0 and not config.exists()


# ---------------------------------------------------------------- asking the system


def test_the_system_knows_its_programs(stranger: subprocess.Popen[bytes]) -> None:
    one, again = _facts(stranger), _facts(stranger)
    assert one == again and one["started"]
    stranger.kill()
    stranger.wait()
    assert look_at(stranger.pid) is None and look_at(0) is None and look_at(-1) is None


@pytest.mark.skipif(WINDOWS, reason="there is no ps")
def test_macos_is_asked_with_ps(stranger: subprocess.Popen[bytes]) -> None:
    _facts(stranger)
    one = leftovers._ask_ps(stranger.pid)
    assert one and one == leftovers._ask_ps(stranger.pid) and "python" in one.program.lower()
    time.strptime(one.started, "%a %b %d %H:%M:%S %Y")
    stranger.kill()
    stranger.wait()
    assert leftovers._ask_ps(stranger.pid) is None


def test_a_program_that_has_ended_but_that_nobody_has_asked_about_is_gone() -> None:
    process = subprocess.Popen([sys.executable, "-c", ""])
    assert _wait(lambda: look_at(process.pid) is None)  # on Linux and macOS it still has its number
    process.wait()


@pytest.mark.skipif(WINDOWS, reason="a small script stands in for the program")
def test_a_setpriv_that_does_not_know_the_option_is_not_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old = tmp_path / "setpriv"
    old.write_text("#!/bin/sh\necho 'unrecognized option' >&2\nexit 1\n", "utf-8")
    old.chmod(0o755)
    monkeypatch.setattr(end_program.sys, "platform", "linux")
    monkeypatch.setattr(end_program.shutil, "which", lambda name: str(old))
    assert end_program.ends_with_app.__wrapped__() == ()
    old.write_text("#!/bin/sh\nexit 0\n", "utf-8")
    assert end_program.ends_with_app.__wrapped__() == (str(old), "--pdeathsig", "KILL", "--")


@pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8, reason="the sizes for 64 bits")
def test_the_limits_of_a_job_are_as_large_as_windows_wants_them() -> None:
    assert ctypes.sizeof(end_program._BasicLimits) == 64 and ctypes.sizeof(end_program._Limits) == 144
    assert end_program._Limits.Basic.offset == 0 and end_program._BasicLimits.LimitFlags.offset == 16


def test_a_job_ends_what_is_in_it_on_windows_and_does_nothing_elsewhere(stranger: subprocess.Popen[bytes]) -> None:
    job = end_program.WindowsJob()
    assert job.take(stranger.pid) is WINDOWS
    job.end()
    job.end()
    assert _wait(lambda: stranger.poll() is not None, 10.0 if WINDOWS else 0.1) is WINDOWS


# ---------------------------------------------------------------- with a real browser


def test_a_killed_app_leaves_no_real_browser(real_browser: str, config: Path) -> None:
    """Also with a page that never stops working. Nothing of the app runs after the kill, until `end_leftovers`."""
    app = subprocess.Popen([sys.executable, APP, str(config), "real", real_browser], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert app.stdout and app.stderr
    line = app.stdout.readline()
    if not line:
        app.kill()
        missing(f"{real_browser} cannot be started hidden here: {app.stderr.read()[-800:].decode('utf-8', 'replace')}")
    said = json.loads(line)
    numbers = {said["started"], *said["numbers"]}
    assert "renderer" in said["kinds"] and len([n for n in numbers if look_at(n)]) >= 2
    began = time.monotonic()
    app.kill()
    app.communicate()
    try:
        assert _wait(lambda: not [n for n in numbers if look_at(n)]), said
        print(f"all of the browser was gone after {time.monotonic() - began:.1f} s, over the {said['way']}")
    finally:
        ended = end_leftovers(config)
    assert not ended and not Path(said["profile"]).exists() and not _notes(config)
