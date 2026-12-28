"""A file of the user is never half written, and an undo loses nothing that came after the edit."""

import os
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harnass.config import HarnessConfig
from harnass.in_place import write_whole
from harnass.server import create_app
from harnass.storage import WorkspaceLayout
from harnass.tools.snapshots import SnapshotManager
from tests.fakes.project import Project

no_windows = pytest.mark.skipif(sys.platform == "win32", reason="rights, links and pipes are different there")


@no_windows
def test_the_rights_and_links_of_a_file_stay(tmp_path: Path) -> None:
    script, link = tmp_path / "run.sh", tmp_path / "link.sh"
    script.write_text("old\n")
    script.chmod(0o750)
    write_whole(script, b"new\n")
    assert script.read_text() == "new\n" and script.stat().st_mode & 0o777 == 0o750
    link.symlink_to("run.sh")
    write_whole(link.resolve(), b"newer\n")
    assert link.is_symlink() and script.read_text() == "newer\n" and len(list(tmp_path.iterdir())) == 2


@no_windows
def test_a_protected_file_stays_and_a_protected_folder_is_no_problem(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root may write everywhere")
    file = tmp_path / "sub/a.txt"
    file.parent.mkdir()
    file.write_text("old")
    file.chmod(0o444)
    with pytest.raises(PermissionError):
        write_whole(file, b"new")
    assert file.read_text() == "old"
    file.chmod(0o644)
    file.parent.chmod(0o555)  # nothing new can be made there, so the file is written where it is
    try:
        write_whole(file, b"new")
    finally:
        file.parent.chmod(0o755)
    assert file.read_text() == "new"


@no_windows
async def test_a_full_disk_leaves_the_old_file(shop: Project) -> None:
    import resource
    import signal

    text = "line of my thesis\n" * 3000
    shop.write("thesis.txt", text)
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    before = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    snapshots = shop.bundle.for_workspace(shop.root).snapshots
    save = snapshots.save_before_write

    def then_the_disk_is_full(*args: object) -> object:
        entry = save(*args)
        resource.setrlimit(resource.RLIMIT_FSIZE, (4096, hard))
        return entry

    snapshots.save_before_write = then_the_disk_is_full
    try:
        res = await shop.call("edit", path="thesis.txt", old="my thesis\nline", new="x", all=True)
        new = await shop.call("edit", path="new.txt", old="", new="y\n" * 9000)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        signal.signal(signal.SIGXFSZ, before)
    assert not res.ok and "could not be written: File too large. The file is as it was before." in (res.error or "")
    assert (shop.root / "thesis.txt").read_text() == text
    assert not new.ok and "Nothing was written." in (new.error or "") and not (shop.root / "new.txt").exists()


async def test_an_undo_keeps_what_was_written_after_the_edit(shop: Project) -> None:
    await shop.call("edit", path="notes.py", old="", new="a = 1\n")
    snapshots, session = shop.bundle.for_workspace(shop.root).snapshots, shop.session.id
    [made] = snapshots.list_snapshots(session)
    file = shop.root / "notes.py"
    file.write_text("a = 1\n# two hours of my own work\n")
    undone = snapshots.restore_snapshot(session, made.step_id)
    assert not file.exists() and "two hours" in Path(undone.kept_copy or "").read_text()

    shop.write("b.py", "b = 1\n")
    await shop.call("read", path="b.py")
    await shop.call("edit", path="b.py", old="b = 1", new="b = 2")
    changed = snapshots.list_snapshots(session)[-1]
    assert snapshots.restore_snapshot(session, changed.step_id).kept_copy is None  # nothing came after it
    assert (shop.root / "b.py").read_text() == "b = 1\n"
    assert snapshots.restore_snapshot(session, changed.step_id).kept_copy is None  # and a second undo changes nothing


@no_windows
def test_an_undo_that_is_not_possible_says_why(tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root may write everywhere")
    root = tmp_path / "ws"
    root.mkdir()
    file = root / "a.py"
    file.write_text("a = 1\n")
    config = HarnessConfig(workspace_root=root, global_config_dir=tmp_path / "cfg", auto_index_graph=False)
    with TestClient(create_app(config), raise_server_exceptions=False) as page:
        session = page.post("/sessions", json={"workspace_root": str(root), "active_model_id": "x", "provider": "openai_compat"}).json()["id"]
        SnapshotManager(WorkspaceLayout(root, config.global_config_dir)).save_before_write(session, 1, file)
        file.write_text("a = 2\n")
        file.chmod(0o444)
        answer = page.post(f"/sessions/{session}/snapshots/1/restore")
    assert answer.status_code == 409 and "Permission denied. It is unchanged." in answer.text and file.read_text() == "a = 2\n"


@no_windows
async def test_a_pipe_in_the_project_does_not_stop_the_app(shop: Project) -> None:
    """Reading one waits until somebody writes into it, and the whole app waited with it."""
    os.mkfifo(shop.root / "pipe.log")
    shop.write("a.log", "needle\n")

    def in_the_end_somebody_writes() -> None:  # so that a failing test ends, too
        time.sleep(8)
        try:
            os.close(os.open(shop.root / "pipe.log", os.O_WRONLY | os.O_NONBLOCK))
        except OSError:
            pass

    threading.Thread(target=in_the_end_somebody_writes, daemon=True).start()
    began = time.monotonic()
    for tool, words in (("read", {}), ("edit", {"old": "a", "new": "b"}), ("edit", {"old": "", "new": "b"})):
        res = await shop.call(tool, path="pipe.log", **words)
        assert not res.ok and "no ordinary file" in (res.error or "")
    assert "needle" in (await shop.call("search", pattern="needle", path=".")).output
    assert time.monotonic() - began < 4
