"""Getting a new version of the app and putting it in the place of this one. Nothing real is installed."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from harnass.config import HarnessConfig
from harnass.runtime import app_installer
from harnass.runtime.app_installer import AppInstaller, InstallError, own_helper
from harnass.runtime.app_updates import AppUpdates
from harnass.server import create_app
from tests.fakes.github import FakeGitHub


ROOT = Path(__file__).parents[1]
PACKAGE = "harnassLLM_0.10.0_amd64.deb"
APPIMAGE = "harnassLLM_0.10.0_amd64.AppImage"
FILES = {PACKAGE: b"new package " * 9000, APPIMAGE: b"new appimage " * 9000, "SHA256SUMS.txt": b"sums"}


@pytest.fixture
def github() -> Iterator[FakeGitHub]:
    github = FakeGitHub()
    github.publish_app("0.10.0", FILES)
    yield github
    github.close()


@pytest.fixture
def config(tmp_path: Path, github: FakeGitHub) -> HarnessConfig:
    return HarnessConfig(
        workspace_root=tmp_path, global_config_dir=tmp_path / "data", app_releases_url=f"{github.address}/app/latest"
    )


@pytest.fixture
def running(tmp_path: Path) -> Path:
    """The AppImage that runs."""
    file = tmp_path / "Apps" / "my harnassLLM.AppImage"
    file.parent.mkdir()
    file.write_bytes(b"old")
    file.chmod(0o750)
    return file


@pytest.fixture
async def package(tmp_path: Path, config: HarnessConfig) -> AsyncIterator[AppInstaller]:
    """An app that was installed as a package."""
    installer = AppInstaller(config, AppUpdates(config, current="0.9.0"), current="0.9.0", helper=tmp_path / "helper")
    yield installer
    await installer.close()


async def done(installer: AppInstaller) -> app_installer.AppInstall:
    assert installer._task is not None
    await asyncio.wait_for(asyncio.shield(installer._task), 10)
    return installer.status


def pkexec(folder: Path, monkeypatch: pytest.MonkeyPatch, *, code: int, says: str = "") -> Path:
    """Stands in for the system's password window. Returns the file with what it was asked to run."""
    asked = folder / "asked.json"
    program = folder / "bin" / "pkexec"
    program.parent.mkdir()
    program.write_text(
        f"#!{sys.executable}\nimport json, sys\n"
        f"json.dump(sys.argv[1:], open({str(asked)!r}, 'w'))\nprint({says!r})\nsys.exit({code})\n"
    )
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{program.parent}:{os.environ['PATH']}")
    return asked


async def test_an_appimage_is_replaced_in_one_step(config: HarnessConfig, running: Path) -> None:
    updates = AppUpdates(config, current="0.9.0")
    installer = AppInstaller(config, updates, current="0.9.0", appimage=running)
    opened = running.open("rb")  # the running app has its own file open
    installer.start()
    installer.start()  # a second click changes nothing
    status = await done(installer)
    size = len(FILES[APPIMAGE])
    assert (status.state, status.version, status.received, status.size) == ("ready", "0.10.0", size, size)
    assert running.read_bytes() == b"old" and not status.asks_password

    installer.install()
    assert (await done(installer)).state == "installed"
    assert running.read_bytes() == FILES[APPIMAGE] and opened.read() == b"old"
    assert running.stat().st_mode & 0o777 == 0o750
    assert [p.name for p in running.parent.iterdir()] == [running.name]
    assert not (config.global_config_dir / "runtime" / "update").exists()
    async with httpx.AsyncClient() as client:
        assert (await AppUpdates(config, current="0.10.0").get(client)).just_installed


async def test_a_package_is_installed_by_its_helper(
    package: AppInstaller, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = pkexec(tmp_path, monkeypatch, code=0)
    package.start()
    status = await done(package)
    assert (status.state, status.asks_password) == ("ready", True)
    file = tmp_path / "data" / "runtime" / "update" / PACKAGE
    assert file.read_bytes() == FILES[PACKAGE]
    package.install()
    assert (await done(package)).state == "installed"
    assert json.loads(asked.read_text()) == [str(tmp_path / "helper"), str(file), "0.10.0"]


@pytest.mark.parametrize(
    ("code", "says", "problem", "in_terminal"),
    [
        (126, "Error executing command as another user: Request dismissed", "window was closed", False),
        (127, "Error executing command as another user: Not authorized", "password was not right", False),
        (127, "Error executing command as another user: No authentication agent found.", "no window for the", True),
        (10, "E: Download Failed", "could not be checked", False),
        (11, "FAILED", "not the file from GitHub", False),
        (100, "Reading package lists...\nE: Could not get lock\nE: Is it running?", ": Is it running? You", True),
        (1, "", "could not install it. You can", True),
    ],
)
async def test_what_did_not_work_is_said_and_can_be_tried_again(
    package: AppInstaller, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    code: int, says: str, problem: str, in_terminal: bool,
) -> None:  # fmt: skip
    pkexec(tmp_path, monkeypatch, code=code, says=says)
    package.start()
    await done(package)
    package.install()
    status = await done(package)
    assert status.state == "ready" and problem in status.problem
    file = tmp_path / "data" / "runtime" / "update" / PACKAGE
    assert file.is_file() and status.command == (f"sudo apt install {file}" if in_terminal else "")
    package.install()
    assert (package.status.problem, package.status.command) == ("", "")
    await done(package)


async def test_a_system_without_a_password_window(
    package: AppInstaller, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package.start()
    await done(package)
    monkeypatch.setenv("PATH", str(tmp_path))
    package.install()
    status = await done(package)
    assert "no window for the password" in status.problem and status.command.startswith("sudo apt install /")


@pytest.mark.parametrize(
    ("trouble", "problem"),
    [
        (lambda g: g.damaged.add(PACKAGE), "damaged"),
        (lambda g: g.cut.add(PACKAGE), "interrupted"),
        (lambda g: g.publish_app("0.10.0", {APPIMAGE: b"x"}), "no file for this computer"),
        (lambda g: g.publish_app("0.9.0", FILES), "have the newest version"),
        (lambda g: g.publish_app("0.10.0-rc1", FILES), "have the newest version"),
        (lambda g: setattr(g, "down", True), "could not be reached"),
    ],
)
async def test_a_download_that_does_not_work(package: AppInstaller, github: FakeGitHub, trouble, problem: str) -> None:
    trouble(github)
    package.start()
    status = await done(package)
    assert status.state == "" and problem in status.problem
    with pytest.raises(InstallError, match="no new version"):
        package.install()
    github.damaged.clear(), github.cut.clear(), github.publish_app("0.10.0", FILES)
    github.down = False
    package.start()
    assert package.status.problem == ""
    assert (await done(package)).state == "ready"


async def test_a_full_disk(package: AppInstaller, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_installer, "free_bytes", lambda _: 10_000_000)
    package.start()
    assert "not enough free disk space" in (await done(package)).problem


async def test_an_appimage_in_a_folder_of_the_system(
    config: HarnessConfig, running: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_installer.os, "access", lambda *_: False)
    installer = AppInstaller(config, AppUpdates(config, current="0.9.0"), current="0.9.0", appimage=running)
    installer.start()
    assert f"may not replace {running}" in (await done(installer)).problem
    assert github.asked == []  # it is said before anything is downloaded


async def test_a_download_can_be_stopped(package: AppInstaller, github: FakeGitHub, tmp_path: Path) -> None:
    github.delay = 0.2
    package.start()
    while not package.status.received:
        await asyncio.sleep(0.02)
    await package.cancel()
    assert package.status == app_installer.AppInstall()
    assert not (tmp_path / "data" / "runtime" / "update").exists()


def test_the_routes(config: HarnessConfig, running: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    github.publish_app("99.0.0", {name.replace("0.10.0", "99.0.0"): data for name, data in FILES.items()})
    with TestClient(create_app(config)) as client:  # from its source code
        assert client.get("/app/update").json()["can_install"] is False
        refused = client.post("/app/install/download")
        assert (refused.status_code, refused.json()["detail"]) == (409, "This copy of the app cannot update itself.")

    monkeypatch.setenv("HARNASS_APPIMAGE", str(running))
    with TestClient(create_app(config)) as client:

        def wait_for(state: str) -> None:
            for _ in range(500):
                if client.get("/app/install").json()["state"] == state:
                    return
            raise AssertionError(client.get("/app/install").json())

        assert client.get("/app/update").json()["can_install"] is True
        assert client.post("/app/install").status_code == 409
        assert client.post("/app/install/download").json()["state"] == "downloading"
        wait_for("ready")
        assert client.delete("/app/install").json()["state"] == ""
        client.post("/app/install/download")
        wait_for("ready")
        assert client.post("/app/install").json()["state"] == "installing"
        wait_for("installed")
    assert running.read_bytes() == FILES[APPIMAGE]


def test_only_an_installed_package_has_a_helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    program = tmp_path / "harnassLLM" / "backend" / "harnassllm"
    helper = tmp_path / "harnassLLM" / "install-update"
    helper.parent.mkdir()
    helper.touch()
    monkeypatch.setattr(app_installer.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(sys, "executable", str(program))
    assert own_helper() is None
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert own_helper() == helper
    monkeypatch.setattr(app_installer.shutil, "which", lambda _: None)  # another kind of Linux
    assert own_helper() is None


# ---------------------------------------------------------------- the helper that runs as root


@pytest.fixture
def helper(tmp_path: Path) -> Path:
    """The helper with stand-ins for apt. The sums it finds on "GitHub" are those of FILES."""
    sums = tmp_path / "sums"
    sums.write_text("".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in FILES.items()))
    text = (ROOT / "installer" / "install-update").read_text()
    for real, stand_in, does in (
        ("/usr/lib/apt/apt-helper", "apt-helper", f'echo "$2" > {tmp_path}/url; cp {sums} "$3"'),
        ("apt-get", "apt-get", f'echo "$@" > {tmp_path}/apt; cp *.deb {tmp_path}/installed; exit ${{FAIL:-0}}'),
    ):
        assert text.count(f"\n{real} ") == 1
        text = text.replace(f"\n{real} ", f"\n{tmp_path}/{stand_in} ")
        (tmp_path / stand_in).write_text(f"#!/bin/sh\n{does}\n")
        (tmp_path / stand_in).chmod(0o755)
    program = tmp_path / "install-update"
    program.write_text(text)
    return program


def run(helper: Path, *arguments: object, **environment: str) -> int:
    done = subprocess.run(["sh", helper, *map(str, arguments)], env={**os.environ, **environment}, capture_output=True)
    mine = [p for p in Path("/var/tmp").glob("harnassllm-update.*") if p.owner() == Path.home().owner()]
    assert mine == [], "it left something behind"
    return done.returncode


def test_the_helper_installs_what_is_on_github(helper: Path, tmp_path: Path) -> None:
    (tmp_path / "file").write_bytes(FILES[PACKAGE])
    assert run(helper, tmp_path / "file", "0.10.0") == 0
    assert (tmp_path / "installed").read_bytes() == FILES[PACKAGE]
    page = "https://github.com/Arpit104147/harnassLLM/releases/download/v0.10.0/SHA256SUMS.txt"
    assert (tmp_path / "url").read_text().strip() == page
    asked = (tmp_path / "apt").read_text().split()
    assert asked[0] == "install" and asked[-1] == f"./{PACKAGE}" and "--no-remove" in asked
    assert run(helper, tmp_path / "file", "0.10.0", FAIL="100") == 100


@pytest.mark.parametrize(
    ("content", "version", "code"),
    [
        (b"something else", "0.10.0", 11),
        (FILES[APPIMAGE], "0.10.0", 11),
        (FILES[PACKAGE], "0.10.1", 11),  # GitHub's list has no such file
        (FILES[PACKAGE], "", 2),
        (FILES[PACKAGE], "../../../evil/repo/releases/download/v1", 2),
        (FILES[PACKAGE], "0.10.0;id", 2),
    ],
)
def test_the_helper_installs_nothing_else(helper: Path, tmp_path: Path, content: bytes, version: str, code: int) -> None:
    (tmp_path / "file").write_bytes(content)
    assert run(helper, tmp_path / "file", version) == code
    assert not (tmp_path / "apt").exists()


def test_the_helper_needs_the_sums_and_a_whole_path(helper: Path, tmp_path: Path) -> None:
    (tmp_path / "file").write_bytes(FILES[PACKAGE])
    assert run(helper, "file", "0.10.0") == 2
    (tmp_path / "apt-helper").write_text("#!/bin/sh\nexit 100\n")
    assert run(helper, tmp_path / "file", "0.10.0") == 10
    assert not (tmp_path / "apt").exists()


def test_the_package_brings_the_helper_and_what_the_system_says_about_it() -> None:
    tauri = ROOT / "frontend" / "src-tauri"
    files = json.loads((tauri / "tauri.conf.json").read_text())["bundle"]["linux"]["deb"]["files"]
    helper, policy = "/usr/lib/harnassLLM/install-update", "/usr/share/polkit-1/actions/com.arpit104147.harnassllm.policy"
    assert files.keys() == {helper, policy}
    assert os.access(tauri / files[helper], os.X_OK)
    action = ElementTree.parse(tauri / files[policy]).find("action")
    assert action is not None and action.get("id") == "com.arpit104147.harnassllm.update"
    assert [a.text for a in action.findall("annotate")] == [helper]
    assert {rule.text for rule in action.iterfind("defaults/*")} == {"auth_admin"}  # always the password
    if shutil.which("dash"):
        assert subprocess.run(["dash", "-n", tauri / files[helper]]).returncode == 0
