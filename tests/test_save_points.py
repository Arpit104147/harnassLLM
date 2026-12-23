"""Save points of a long job: everything comes back, and nothing else is destroyed."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from harnass.storage import WorkspaceLayout
from harnass.tools import save_points
from harnass.tools.save_points import SavePointError, SavePoints
from harnass.tools.snapshots import SnapshotManager

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="needs git")
posix_only = pytest.mark.skipif(os.name == "nt", reason="links and file modes")


@pytest.fixture(autouse=True)
def own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Keep the computer's own Git settings and ignore rules out of the tests."""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return home


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


def saves(project: Path, session_id: str = "s_1") -> SavePoints:
    return SavePoints(WorkspaceLayout(project, project.parent / "config"), session_id)


def put(project: Path, name: str, content: str | bytes = "text\n") -> Path:
    path = project / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    return path


def state(project: Path) -> dict[str, tuple[str, bytes]]:
    """Every file and link of the project, without what the app and Git keep."""
    found: dict[str, tuple[str, bytes]] = {}
    for folder, dirs, files in os.walk(project):
        dirs[:] = [d for d in dirs if d not in (".harness", ".git")]
        for name in files + [d for d in dirs if os.path.islink(os.path.join(folder, d))]:
            path = Path(folder, name)
            relative = path.relative_to(project).as_posix()
            if path.is_symlink():
                found[relative] = ("link", os.fsencode(os.readlink(path)))
            else:
                executable = os.name != "nt" and bool(path.stat().st_mode & 0o100)
                found[relative] = ("exec" if executable else "file", path.read_bytes())
    return found


async def test_changed_new_deleted_renamed_and_moved_files_come_back(project: Path) -> None:
    put(project, "changed.txt", "one\n")
    put(project, "deleted.txt", "bye\n")
    put(project, "old name.txt", "renamed\n")
    put(project, "src/deep/moved.py", "x = 1\n")
    put(project, "Größe und Maß.txt", "ü\n")
    put(project, "empty", b"")
    if os.name != "nt":
        put(project, "two\nlines.txt", "break\n")
    before = state(project)
    points = saves(project)
    point = await points.make("Task 1")
    assert (point.kind, point.step_id, point.label) == ("git", 0, "Task 1")

    put(project, "changed.txt", "two\n")
    (project / "deleted.txt").unlink()
    (project / "old name.txt").rename(project / "new name.txt")
    (project / "lib").mkdir()
    shutil.move(project / "src/deep/moved.py", project / "lib/moved.py")
    shutil.rmtree(project / "src")
    put(project, "Größe und Maß.txt", "changed\n")
    put(project, "empty", "not any more\n")
    put(project, "made/by/a command.log", "new\n")
    if os.name != "nt":
        (project / "two\nlines.txt").unlink()
    after = state(project)

    back = await points.go_back(point)

    assert state(project) == before
    assert not (project / "made").exists() and not (project / "lib").exists()
    assert "made/by/a command.log" in back.deleted and "new name.txt" in back.deleted
    assert {"changed.txt", "deleted.txt", "old name.txt", "src/deep/moved.py"} <= set(back.restored)
    assert back.note == ""

    again = await points.go_back(back.undo)
    assert state(project) == after
    assert "changed.txt" in again.restored


async def test_a_file_and_a_folder_that_swapped_places(project: Path) -> None:
    put(project, "was file", "f\n")
    put(project, "was folder/:odd [1]/x.txt", "x\n")
    if os.name != "nt":
        (project / os.fsdecode(b"latin-\xe9.txt")).write_bytes(b"e\n")
    put(project, ".gitignore", "*.tmp\n")
    put(project, ":colon/a.tmp", "ignored\n")
    before = state(project)
    points = saves(project)
    point = await points.make("Task 1")

    (project / "was file").unlink()
    put(project, "was file/inside.txt", "i\n")
    shutil.rmtree(project / "was folder")
    put(project, "was folder", "now a file\n")
    if os.name != "nt":
        (project / os.fsdecode(b"latin-\xe9.txt")).unlink()
    back = await points.go_back(point)

    assert state(project) == before
    back.model_dump_json()  # names that are not UTF-8 can still be sent
    # A folder that holds something ignored is not replaced by a file
    put(project, "was file.new", "n\n")
    (project / "was file").unlink()
    put(project, "was file/keep.tmp", "ignored\n")
    back = await points.go_back(point)
    assert (project / "was file/keep.tmp").read_text() == "ignored\n"
    assert "was file" in back.note


@posix_only
async def test_modes_and_links_come_back(project: Path) -> None:
    put(project, "run.sh", "#!/bin/sh\n").chmod(0o755)
    put(project, "plain.sh", "#!/bin/sh\n")
    put(project, "a.txt", "a\n")
    (project / "link").symlink_to("a.txt")
    (project / "dangling").symlink_to("nowhere")
    before = state(project)
    points = saves(project)
    point = await points.make("Task 1")

    (project / "run.sh").chmod(0o644)
    (project / "plain.sh").chmod(0o755)
    (project / "link").unlink()
    put(project, "link", "now a file\n")
    (project / "dangling").unlink()
    (project / "new link").symlink_to("a.txt")

    await points.go_back(point)

    assert state(project) == before
    assert (project / "a.txt").read_text() == "a\n"


async def test_bytes_come_back_whatever_gitattributes_says(project: Path) -> None:
    put(project, ".gitattributes", "*.txt text eol=lf\n*.bin text working-tree-encoding=UTF-16\n")
    put(project, "windows.txt", b"one\r\ntwo\r\n")
    put(project, "data.bin", b"\x00\r\n\xff")
    put(project, "$Id$.c", "/* $Id$ */\n")
    before = state(project)
    points = saves(project)
    point = await points.make("Task 1")
    for name in ("windows.txt", "data.bin", "$Id$.c"):
        put(project, name, "changed")

    await points.go_back(point)

    assert state(project) == before


async def test_env_that_the_job_stopped_ignoring_stays(project: Path) -> None:
    put(project, ".gitignore", ".env\n")
    put(project, ".env", "KEY=mine\n")
    points = saves(project)
    point = await points.make("Task 1")

    put(project, ".gitignore", "")
    put(project, ".env", "KEY=changed by the job\n")
    back = await points.go_back(point)

    assert (project / ".env").read_text() == "KEY=changed by the job\n"
    assert (project / ".gitignore").read_text() == ".env\n"
    assert ".env" not in back.deleted
    # Ignored again, so a later point leaves it alone once more
    later = await points.make("Task 2")
    put(project, ".env", "KEY=newer\n")
    await points.go_back(later)
    assert (project / ".env").read_text() == "KEY=newer\n"


async def test_ignored_files_are_never_touched(project: Path) -> None:
    put(project, ".gitignore", "secret.txt\nbuild/\n*.log\n")
    put(project, "secret.txt", "s\n")
    put(project, "build/out.o", "o\n")
    put(project, "logs/old.log", "old\n")
    put(project, "node_modules/pkg/index.js", "js\n")
    points = saves(project)
    point = await points.make("Task 1")

    put(project, "secret.txt", "s2\n")
    put(project, "node_modules/pkg/index.js", "js2\n")
    put(project, "node_modules/added/x.js", "x\n")
    put(project, "logs/made.txt", "made by the job\n")
    put(project, ".gitignore", "")  # now nothing is ignored
    back = await points.go_back(point)

    assert (project / "secret.txt").read_text() == "s2\n"
    assert (project / "build/out.o").read_text() == "o\n"
    assert (project / "logs/old.log").read_text() == "old\n"
    assert (project / "node_modules/pkg/index.js").read_text() == "js2\n"
    assert (project / "node_modules/added/x.js").exists()
    # A folder that only happens to hold ignored files does not protect new files
    assert back.deleted == ["logs/made.txt"]


async def test_a_file_the_job_ignored_and_changed_comes_back(project: Path) -> None:
    put(project, "config.ini", "a\n")
    points = saves(project)
    point = await points.make("Task 1")
    put(project, ".gitignore", "config.ini\n")
    put(project, "config.ini", "b\n")

    back = await points.go_back(point)
    assert (project / "config.ini").read_text() == "a\n"
    await points.go_back(back.undo)
    assert (project / "config.ini").read_text() == "b\n"


async def test_big_files_are_left_out_and_stay(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(save_points, "MAX_FILE_BYTES", 100)
    put(project, "big.dat", "b" * 200)
    put(project, "grows.txt", "small\n")
    points = saves(project)
    point = await points.make("Task 1")

    put(project, "big.dat", "tiny\n")  # small now, but it was never saved
    put(project, "grows.txt", "g" * 200)
    back = await points.go_back(point)

    assert (project / "big.dat").read_text() == "tiny\n"
    assert (project / "grows.txt").read_text() == "g" * 200
    assert "big.dat" in back.note and "grows.txt" in back.note
    assert back.deleted == []


@posix_only
async def test_nothing_is_written_through_a_link_that_leads_out(project: Path) -> None:
    outside = project.parent / "outside"
    put(outside, "a.txt", "outside a\n")
    put(outside, "other.txt", "outside other\n")
    put(project, "folder/a.txt", "inside\n")
    put(project, "folder/b.txt", "inside b\n")
    points = saves(project)
    point = await points.make("Task 1")

    shutil.rmtree(project / "folder")
    (project / "folder").symlink_to(outside)
    back = await points.go_back(point)

    assert (project / "folder/a.txt").read_text() == "inside\n"
    assert not (project / "folder").is_symlink()
    assert (outside / "a.txt").read_text() == "outside a\n"
    assert sorted(os.listdir(outside)) == ["a.txt", "other.txt"]
    await points.go_back(back.undo)
    assert (project / "folder").is_symlink()
    assert (outside / "a.txt").read_text() == "outside a\n"


@posix_only
async def test_an_ignored_link_in_the_way_is_left_alone(project: Path) -> None:
    outside = project.parent / "outside"
    put(outside, "a.txt", "outside\n")
    put(project, "folder/a.txt", "inside\n")
    points = saves(project)
    point = await points.make("Task 1")

    shutil.rmtree(project / "folder")
    (project / "folder").symlink_to(outside)
    put(project, ".gitignore", "folder\n")
    back = await points.go_back(point)

    assert (project / "folder").is_symlink()
    assert (outside / "a.txt").read_text() == "outside\n"
    assert "folder/a.txt" in back.note and back.restored == []


def git(folder: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    who = ["-c", "user.name=t", "-c", "user.email=t@localhost"]
    done = subprocess.run(
        ["git", *who, *args], cwd=folder, env=env, check=True, capture_output=True, text=True
    )
    return done.stdout


async def test_nested_repository_is_not_touched(project: Path) -> None:
    put(project, "sub/own.txt", "own\n")
    git(project / "sub", "init", "-q")
    put(project, "empty repo/x.txt", "x\n")
    git(project / "empty repo", "init", "-q")
    put(project, "top.txt", "top\n")
    put(project, "later/a.txt", "a\n")
    points = saves(project)
    point = await points.make("Task 1")

    put(project, "sub/own.txt", "changed\n")
    put(project, "sub/new.txt", "new\n")
    put(project, "top.txt", "changed\n")
    git(project / "later", "init", "-q")  # becomes a repository after the save point
    put(project, "later/a.txt", "changed\n")
    back = await points.go_back(point)

    assert (project / "top.txt").read_text() == "top\n"
    assert (project / "sub/own.txt").read_text() == "changed\n"
    assert (project / "sub/new.txt").exists()
    assert (project / "later/a.txt").read_text() == "changed\n"
    assert "sub" in back.note and "empty repo" in back.note
    assert back.deleted == []
    # A repository that loses its Git folder was there before, so its files stay
    point = await points.make("Task 2")
    shutil.rmtree(project / "sub/.git")
    await points.go_back(point)
    assert (project / "sub/new.txt").exists()


async def test_two_points_go_back_to_the_first_then_undo(project: Path) -> None:
    put(project, "a.txt", "1\n")
    points = saves(project)
    first = await points.make("Task 1")
    put(project, "a.txt", "2\n")
    put(project, "two.txt", "2\n")
    second = await points.make("Task 2")
    put(project, "a.txt", "3\n")
    assert first.id != second.id

    back = await points.go_back(first)
    assert state(project) == {"a.txt": ("file", b"1\n")}
    await points.go_back(back.undo)
    assert state(project) == {"a.txt": ("file", b"3\n"), "two.txt": ("file", b"2\n")}
    await points.go_back(second)
    assert (project / "a.txt").read_text() == "2\n"


async def test_the_users_git_is_left_as_it_is(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    git(project, "init", "-q")
    put(project, ".gitignore", "*.env\n")
    put(project, "tracked.env", "tracked although ignored\n")
    put(project, "a.txt", "a\n")
    put(project, "hidden.local", "mine\n")
    put(project, ".git/info/exclude", "*.local\n")
    git(project, "add", ".gitignore", "a.txt")
    git(project, "add", "-f", "tracked.env")
    git(project, "commit", "-q", "-m", "start")
    hook = put(project, ".git/hooks/post-index-change", "#!/bin/sh\ntouch hook-ran\n")
    hook.chmod(0o755)
    put(project, "a.txt", "not committed\n")
    put(project, "new.txt", "untracked\n")
    monkeypatch.setenv("GIT_DIR", str(project / ".git"))  # inherited ones must not count
    monkeypatch.setenv("GIT_INDEX_FILE", str(project / ".git/index"))

    def look() -> tuple[object, ...]:
        with pytest.MonkeyPatch.context() as patch:
            patch.delenv("GIT_DIR")
            patch.delenv("GIT_INDEX_FILE")
            status = git(project, "-c", f"core.hooksPath={os.devnull}", "--no-optional-locks",
                         "status", "--porcelain=v2")
        return (
            (project / ".git/HEAD").read_bytes(),
            (project / ".git/index").read_bytes(),
            sorted(p.relative_to(project).as_posix() for p in (project / ".git").rglob("*")),
            status,
        )

    before = look()
    points = saves(project)
    point = await points.make("Task 1")
    put(project, "a.txt", "job\n")
    put(project, "tracked.env", "job\n")
    put(project, "hidden.local", "job\n")
    await points.go_back(point)

    assert look() == before
    assert not (project / "hook-ran").exists()
    assert (project / "a.txt").read_text() == "not committed\n"
    assert (project / "tracked.env").read_text() == "tracked although ignored\n"
    assert (project / "hidden.local").read_text() == "job\n"


async def test_commits_carry_a_neutral_name(project: Path) -> None:
    put(project, "a.txt")
    points = saves(project)
    point = await points.make("Task 1")
    log = git(project, f"--git-dir={points.git_dir}", "log", "--format=%an <%ae> %cn <%ce>",
              f"refs/points/s_1/{point.id}")
    assert log.strip() == "harnassLLM <app@localhost> harnassLLM <app@localhost>"


async def test_a_left_behind_index_lock_does_not_block(project: Path) -> None:
    put(project, "a.txt")
    points = saves(project)
    await points.make("Task 1")
    (points.git_dir / "index.lock").write_bytes(b"")
    await points.make("Task 2")


def edit(project: Path, step: int, name: str, content: str) -> None:
    """One edit of the model, saved for undo the way the edit tool does it."""
    layout = WorkspaceLayout(project, project.parent / "config")
    SnapshotManager(layout).save_before_write("s_1", step, project / name)
    put(project, name, content)


@pytest.mark.parametrize("why", ["no git", "too many files", "too many bytes"])
async def test_without_a_git_point_single_edits_are_taken_back(
    project: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    if why == "no git":
        monkeypatch.setattr(save_points.shutil, "which", lambda name: None)
    elif why == "too many files":
        monkeypatch.setattr(save_points, "MAX_FILES", 1)
    else:
        monkeypatch.setattr(save_points, "MAX_TOTAL_BYTES", 1)
    put(project, "a.txt", "0\n")
    put(project, "other.txt", "o\n")
    edit(project, 1, "a.txt", "1\n")
    points = saves(project)
    point = await points.make("Task 1")
    assert (point.kind, point.step_id) == ("edits", 1)

    edit(project, 2, "a.txt", "2\n")
    edit(project, 3, "new.txt", "n\n")
    edit(project, 4, "a.txt", "3\n")
    put(project, "by-command.txt", "c\n")
    back = await points.go_back(point)

    assert (project / "a.txt").read_text() == "1\n"
    assert not (project / "new.txt").exists()
    assert (project / "by-command.txt").exists()
    assert (back.restored, back.deleted) == (["a.txt"], ["new.txt"])
    assert "commands" in back.note

    await points.go_back(back.undo)
    assert (project / "a.txt").read_text() == "3\n"
    assert (project / "new.txt").read_text() == "n\n"
    await points.go_back(point)
    assert (project / "a.txt").read_text() == "1\n"
    assert not (project / "new.txt").exists()


@posix_only
async def test_taking_back_edits_does_not_follow_a_link_out(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(save_points, "MAX_FILES", 0)
    outside = project.parent / "outside"
    put(outside, "a.txt", "outside\n")
    put(project, "folder/a.txt", "0\n")
    points = saves(project)
    point = await points.make("Task 1")
    edit(project, 1, "folder/a.txt", "1\n")
    shutil.rmtree(project / "folder")
    (project / "folder").symlink_to(outside)

    back = await points.go_back(point)

    assert (outside / "a.txt").read_text() == "outside\n"
    assert "folder/a.txt" in back.note


async def test_forget_drops_only_this_session(project: Path) -> None:
    put(project, "a.txt", "1\n")
    mine, other = saves(project), saves(project, "s_2")
    point = await mine.make("Task 1")
    put(project, "a.txt", "2\n")
    theirs = await other.make("Task 1")

    await mine.forget()
    with pytest.raises(SavePointError, match="not there"):
        await mine.go_back(point)
    put(project, "a.txt", "3\n")
    await other.go_back(theirs)
    assert (project / "a.txt").read_text() == "2\n"

    await other.forget()
    assert not other.git_dir.exists()
    await other.forget()  # nothing to drop is fine


async def test_plain_errors(project: Path) -> None:
    with pytest.raises(ValueError):
        saves(project, "../x")
    with pytest.raises(SavePointError, match="is not there"):
        await saves(project / "missing").make("Task 1")


async def check_preview(points: SavePoints, point: object) -> tuple[list[str], list[str], str]:
    """The preview changes nothing and names exactly what going back then does."""
    before = state(points.root)
    preview = await points.preview(point)  # type: ignore[arg-type]
    assert state(points.root) == before
    back = await points.go_back(point)  # type: ignore[arg-type]
    assert (preview.restores, preview.deletes, preview.note) == (
        back.restored,
        back.deleted,
        back.note,
    )
    return back.restored, back.deleted, back.note


async def test_preview_names_exactly_what_going_back_does(project: Path) -> None:
    put(project, ".gitignore", "*.env\n")
    put(project, "a.env", "mine\n")
    for name in ("changed", "deleted", "was file", "was folder/x", "sub/keep", "blocked"):
        put(project, name, "old\n")
    points = saves(project)
    point = await points.make("Task 1")
    count = len(list(points.meta_dir.glob("*.json")))

    put(project, "changed", "new\n")
    (project / "deleted").unlink()
    put(project, "made/deep/file", "new\n")
    (project / "was file").unlink()
    put(project, "was file/inside", "new\n")
    shutil.rmtree(project / "was folder")
    put(project, "was folder", "new\n")
    (project / "blocked").unlink()
    put(project, "blocked/node_modules/m.js", "stays\n")
    put(project, ".gitignore", "")

    await points.preview(point)
    assert len(list(points.meta_dir.glob("*.json"))) == count  # no undo point for a look
    restored, deleted, note = await check_preview(points, point)
    assert {"changed", "deleted", "was file", "was folder/x", ".gitignore"} <= set(restored)
    assert deleted == ["made/deep/file", "was file/inside", "was folder"]
    assert "blocked" not in restored and "blocked" in note
    assert (project / "a.env").read_text() == "mine\n"


async def test_preview_without_a_git_point(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(save_points, "MAX_FILES", 0)
    put(project, "a.txt", "0\n")
    points = saves(project)
    point = await points.make("Task 1")
    edit(project, 1, "new.txt", "n\n")
    edit(project, 2, "a.txt", "1\n")
    edit(project, 3, "new.txt", "n2\n")

    restored, deleted, note = await check_preview(points, point)
    assert (restored, deleted) == (["a.txt"], ["new.txt"])
    assert "commands" in note


@pytest.mark.parametrize("rule_in", ["parent .gitignore", "info/exclude", "global file"])
async def test_rules_from_outside_the_project_count(
    tmp_path: Path, own_home: Path, rule_in: str
) -> None:
    repo = tmp_path / "repo"
    project = repo / "backend"
    put(project, "app.py", "0\n")
    git(repo, "init", "-q")
    if rule_in == "parent .gitignore":
        put(repo, ".gitignore", ".env\nsecrets/\n")
    elif rule_in == "info/exclude":
        put(repo, ".git/info/exclude", ".env\nsecrets/\n")
    else:
        put(own_home, "my-ignores", ".env\nsecrets/\n")
        put(own_home, ".gitconfig", f"[core]\n\texcludesFile = {(own_home / 'my-ignores').as_posix()}\n")
    put(project, ".env", "KEY=mine\n")
    put(project, "secrets/key", "k\n")
    points = saves(project)
    point = await points.make("Task 1")
    assert point.kind == "git"
    saved = git(project, f"--git-dir={points.git_dir}", "ls-tree", "-r", "--name-only",
                f"refs/points/s_1/{point.id}")
    assert saved.split() == ["app.py"]

    put(project, "app.py", "1\n")
    put(project, ".env", "KEY=changed\n")
    put(project, "secrets/new", "n\n")
    put(project, "made.py", "m\n")
    restored, deleted, _ = await check_preview(points, point)

    assert (restored, deleted) == (["app.py"], ["made.py"])
    assert (project / ".env").read_text() == "KEY=changed\n"
    assert (project / "secrets/new").exists()


async def test_a_file_ignored_from_outside_after_the_point_is_not_written(
    project: Path, own_home: Path
) -> None:
    put(project, "notes.txt", "0\n")
    points = saves(project)
    point = await points.make("Task 1")
    put(own_home, ".config/git/ignore", "notes.txt\n")  # the default global ignore file
    put(project, "notes.txt", "1\n")

    back = await points.go_back(point)

    assert (project / "notes.txt").read_text() == "1\n"
    assert back.restored == [] and "notes.txt" in back.note


async def test_a_global_ignore_file_counts_without_a_repository(
    project: Path, own_home: Path
) -> None:
    put(own_home, ".config/git/ignore", "*.env\n")
    put(project, "a.env", "mine\n")
    put(project, "a.txt", "0\n")
    points = saves(project)
    point = await points.make("Task 1")
    put(project, "a.env", "changed\n")
    put(project, "a.txt", "1\n")

    restored, deleted, _ = await check_preview(points, point)

    assert (restored, deleted) == (["a.txt"], [])
    assert (project / "a.env").read_text() == "changed\n"


async def test_a_parent_repository_that_ignores_the_project_is_left_aside(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    put(repo, "scratch/try/a.txt", "0\n")
    put(repo, ".gitignore", "scratch/\n")
    git(repo, "init", "-q")
    points = saves(repo / "scratch/try")
    point = await points.make("Task 1")
    put(repo, "scratch/try/a.txt", "1\n")
    await points.go_back(point)
    assert (repo / "scratch/try/a.txt").read_text() == "0\n"


async def test_a_repository_that_git_will_not_read(project: Path) -> None:
    put(project, ".git/HEAD", "not a repository\n")
    put(project, "a.txt")
    assert (await saves(project).make("Task 1")).kind == "edits"


@posix_only
async def test_the_repository_cannot_start_a_program(project: Path) -> None:
    git(project, "init", "-q")
    put(project, "a.txt", "0\n")
    git(project, "add", "a.txt")
    marker = project.parent / "started"
    script = put(project.parent, "watch.sh", f"#!/bin/sh\ntouch '{marker}'\n")
    script.chmod(0o755)
    git(project, "config", "core.fsmonitor", str(script))
    git(project, "status")
    assert marker.exists()  # an ordinary Git command does start it
    marker.unlink()

    points = saves(project)
    point = await points.make("Task 1")
    put(project, "a.txt", "1\n")
    await check_preview(points, point)

    assert not marker.exists()


@pytest.mark.parametrize("limit", ["MAX_FILES", "MAX_TOTAL_BYTES"])
async def test_a_very_large_folder_is_not_listed_to_the_end(
    project: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setattr(save_points, limit, 20)
    for number in range(50):
        put(project, f"data/{number}/file", "x\n")

    def never(self: SavePoints, also: set[str]) -> None:
        raise AssertionError("the whole folder was listed")

    monkeypatch.setattr(SavePoints, "_look", never)
    assert (await saves(project).make("Task 1")).kind == "edits"


async def test_ignored_folders_do_not_count_as_large(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(save_points, "MAX_FILES", 3)
    put(project, ".gitignore", "build/\n")
    for number in range(20):
        put(project, f"build/{number}.o")
        put(project, f"node_modules/{number}.js")
    put(project, "src/a.py")
    assert (await saves(project).make("Task 1")).kind == "git"


async def test_in_a_subfolder_the_jobs_own_ignore_rule_does_not_hide_a_change(
    tmp_path: Path,
) -> None:
    project = tmp_path / "repo" / "backend"
    put(project, "config.ini", "a\n")
    git(tmp_path / "repo", "init", "-q")
    points = saves(project)
    point = await points.make("Task 1")
    put(project, ".gitignore", "config.ini\n")
    put(project, "config.ini", "b\n")

    await check_preview(points, point)

    assert (project / "config.ini").read_text() == "a\n"
