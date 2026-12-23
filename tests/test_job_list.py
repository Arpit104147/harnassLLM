"""The list of a long job: how it is read, changed and saved, and what the model reads of it."""

import asyncio
import os
import signal
import sys
from pathlib import Path

import pytest

from harnass.engine.checks import CheckResult
from harnass.engine.job import Job, JobError, JobTask, SavedJob, TaskChange
from harnass.engine.job_texts import first_sentence, read_tasks, task_text
from harnass.runtime.awake import keep_awake
from harnass.storage import WorkspaceLayout
from harnass.tools.save_points import SavePoint

POINT = SavePoint(id="1", label="", created_at="", kind="git", step_id=0)
GOOD_RUN = CheckResult(command="pytest", ran=True, ok=True)


def _saved(*states: str, **job: object) -> SavedJob:
    """A job with one task for each state. What has begun has a save point."""
    begun = {"save_point": POINT, "started_at": "2026-01-01"}
    tasks = [
        JobTask(id=str(n), title=f"T{n}", status=state, **({} if state == "open" else begun))
        for n, state in enumerate(states, start=1)
    ]
    saved = SavedJob(job=Job(session_id="s", goal="A goal", tasks=tasks, **job), before=GOOD_RUN)
    saved.job.settle()
    return saved


def _order(saved: SavedJob) -> str:
    return " ".join(f"{t.id}:{t.status}" for t in saved.job.tasks)


def _wanted(*ids: str) -> list[TaskChange]:
    return [TaskChange(id=i, title=f"T{i}") for i in ids]


# --------------------------------------------------------------------------- reading a list


@pytest.mark.parametrize(
    ("answer", "tasks"),
    [
        ('{"tasks": [{"title": "One", "details": "a"}, {"title": "Two"}]}', [("One", "a"), ("Two", "")]),
        ('Here it is:\n```json\n{"tasks": [{"title": "One", "details": "a"}]}\n```', [("One", "a")]),
        ('{"tasks": [{"title": "One", "details": "a"}, {"title": "Two", "det', [("One", "a")]),
        ('{"tasks": ["One", "Two"]}', [("One", ""), ("Two", "")]),
        ('{"tasks": [{"title": "Task 1: **One**.", "details": "`a.py`"}]}', [("One", "`a.py`")]),
        ('{"tasks": [{"title": 5}, {"title": " "}, 7]}', []),
        ("1. One\n2. Two\n3. Three", [("One", ""), ("Two", ""), ("Three", "")]),
        ("1) **One**: do a\n   - and b\n2) **Two** - do c", [("One", "do a\n- and b"), ("Two", "do c")]),
        ("### Step 1: One\nDo a.\n\n### Step 2: Two\nDo b.\n\n## Risks\nNone.", [("One", "Do a."), ("Two", "Do b.")]),
        ("1. One\n   1. inside\n   2. inside too\n2. Two", [("One", "1. inside\n2. inside too"), ("Two", "")]),
        ("Files:\n1. a.py\n\nSteps:\n1. One\n2. Two\n\nRisks:\n1. slow", [("One", ""), ("Two", "")]),
        ("Version 3.5 is out.\n2. Two", []),
        ("I am not sure.", []),
        ("", []),
    ],
)
def test_read_a_list(answer: str, tasks: list[tuple[str, str]]) -> None:
    assert [(t.title, t.details) for t in read_tasks(answer)] == tasks


def test_a_long_title_is_cut_and_kept_in_the_details() -> None:
    task = read_tasks('{"tasks": [{"title": "' + "word " * 50 + '", "details": "a"}]}')[0]
    assert len(task.title) <= 120 and task.title.endswith("word...")
    assert task.details == "word " * 49 + "word\na"


@pytest.mark.parametrize(
    ("answer", "sentence"),
    [
        ("I added `mul` to `calc.py`. All tests pass.", "I added mul to calc.py."),
        ("## Summary\n\n**Done.** I wrote store.py and its test.", "I wrote store.py and its test."),
        ("What I did:\n- Created store.py with load and save", "Created store.py with load and save"),
        ("```python\nx = 1\n```\nI wrote it down.", "I wrote it down."),
        ("Done.", "Done."),
        ("", ""),
    ],
)
def test_the_result_of_a_task_is_one_sentence(answer: str, sentence: str) -> None:
    assert first_sentence(answer) == sentence
    assert len(first_sentence("word " * 100)) <= 160


# --------------------------------------------------------------------------- changing it


def test_what_is_finished_stays_in_front() -> None:
    saved = _saved("done", "skipped", "open", "open")
    saved.change([TaskChange(title="New"), *_wanted("4", "2"), TaskChange(id="1", title="Changed")], "")
    assert _order(saved).startswith("1:done 2:skipped ")
    assert [t.title for t in saved.job.tasks] == ["T1", "T2", "New", "T4"]
    assert saved.job.status == "paused"


def test_only_the_next_task_can_go_on_where_it_stopped() -> None:
    saved = _saved("done", "failed", "open")
    saved.job.note = "Why it failed."
    saved.change([TaskChange(id="2", title="T2", details="Try sqlite"), *_wanted("3")], "")
    assert (saved.job.status, saved.job.note) == ("failed", "Why it failed.")
    assert saved.job.tasks[1].save_point == POINT and saved.before == GOOD_RUN

    saved.change(_wanted("3", "2"), "")
    assert (saved.job.status, saved.job.note, _order(saved)) == ("paused", "", "1:done 3:open 2:open")
    assert saved.job.tasks[2].save_point is None


def test_the_same_id_twice_and_an_unknown_one_are_new_tasks() -> None:
    saved = _saved("open")
    saved.change(_wanted("1", "1", "x"), "pytest")
    ids = [t.id for t in saved.job.tasks]
    assert ids[0] == "1" and len(set(ids)) == 3 and "x" not in ids


def test_what_cannot_be_changed() -> None:
    saved = _saved("done", "open")
    too_long = [TaskChange(title="x" * 121)], [TaskChange(title="x", details="x" * 1_001)]
    for wanted in (_wanted(*map(str, range(2, 22))), [TaskChange(title=" ")], *too_long):
        with pytest.raises(JobError):
            saved.change(wanted, "")
    assert _order(saved) == "1:done 2:open"
    with pytest.raises(JobError):
        saved.skip(saved.job.tasks[0])


def test_the_app_looks_for_tests_until_the_user_decides() -> None:
    saved = _saved("open")
    saved.looks_for_tests = True
    saved.change(_wanted("1"), " ")
    assert saved.looks_for_tests and saved.before == GOOD_RUN
    saved.change(_wanted("1"), " pytest -x ")
    assert (saved.job.check_command, saved.looks_for_tests, saved.before) == ("pytest -x", False, None)
    saved.change(_wanted("1"), "")
    assert (saved.job.check_command, saved.looks_for_tests) == ("", False)


def test_skipping_the_last_task_ends_the_job() -> None:
    saved = _saved("done", "failed")
    saved.skip(saved.job.tasks[1])
    assert saved.job.status == "done"


def test_go_back_and_undo() -> None:
    saved = _saved("done", "done", "skipped", "failed")
    saved.job.note = "Why it failed."
    was = saved.job.model_copy(deep=True)
    saved.go_back(saved.job.tasks[1], POINT)
    assert (_order(saved), saved.job.status, saved.job.can_undo) == (
        "1:done 2:open 3:open 4:open", "paused", True,
    )  # fmt: skip
    assert not any(t.save_point or t.started_at for t in saved.job.tasks[1:])

    again = SavedJob.model_validate_json(saved.model_dump_json())
    again.undo_going_back()
    assert again.job == was

    saved.skip(saved.job.tasks[1])
    assert not saved.job.can_undo and saved.undo is None


# --------------------------------------------------------------------------- on disk


def test_what_was_cut_short_is_read_as_something_that_can_go_on(tmp_path: Path) -> None:
    layout = WorkspaceLayout(tmp_path, tmp_path / ".global")
    for states, status, read in [
        (["done", "running"], "running", "paused"),
        (["open", "open"], "running", "ready"),
        (["open"], "planning", "ready"),
        ([], "planning", "paused"),
        (["done", "done"], "running", "done"),
        (["done", "failed"], "failed", "failed"),
        ([], "ready", "ready"),
    ]:
        saved = _saved(*states)
        saved.job.status, saved.job.note = status, "A note."
        saved.save(layout)
        running = SavedJob.load(layout, "s", running=True)
        assert running is not None and running.job.status == status
        loaded = SavedJob.load(layout, "s")
        assert loaded is not None and loaded.job.status == read, (states, status)
        assert "running" not in _order(loaded)
        assert (loaded.job.note == "A note.") == (status == read)
    assert [p.name for p in SavedJob.path(layout, "s").parent.iterdir()] == ["job.json"]


@pytest.mark.parametrize("content", ["", "{", "[]", '{"job": {}}', "\x00\xff"])
def test_a_broken_file_counts_as_no_job(tmp_path: Path, content: str) -> None:
    layout = WorkspaceLayout(tmp_path, tmp_path / ".global")
    path = SavedJob.path(layout, "s")
    path.parent.mkdir(parents=True)
    path.write_text(content)
    assert SavedJob.load(layout, "s") is None


# --------------------------------------------------------------------------- the text of a task


def test_the_text_of_a_task() -> None:
    goal = "A to-do program for the terminal.\n- The file is called todo.json\n- Commands: add, list, done"
    job = Job(session_id="s", goal=goal)
    job.tasks = [
        JobTask(title=f"Part {n}", status="skipped" if n == 3 else "done", result=f"Wrote part{n}.py.")
        for n in range(1, 7)
    ]
    job.tasks.append(JobTask(title="Add the command list", details="In cli.py, one line for each task."))
    job.tasks.append(JobTask(title="Add the command done"))
    text, closing = task_text(job, job.tasks[6])
    assert text == (
        "Task 7 of 8: Add the command list\n"
        "In cli.py, one line for each task.\n\n"
        f"It is one part of this job:\n{goal}\n\n"
        "Done before:\n"
        "- Part 2: Wrote part2.py.\n- Part 4: Wrote part4.py.\n- Part 5: Wrote part5.py.\n- Part 6: Wrote part6.py."
    )
    assert closing == (
        "Do only task 7 now, the others come later. When it is done, say in one sentence what you did."
    )
    job.tasks[6].started_at, job.tasks[6].check = "2026-01-01", "1 test fails: test_list."
    text, _ = task_text(job, job.tasks[6])
    assert text.endswith(
        "A part of this task may be done already, so look first. The last check said: 1 test fails: test_list."
    )


# --------------------------------------------------------------------------- staying awake


def _stand_in(folder: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> Path:
    """Put a program in place of systemd-inhibit that writes down how it was started."""
    program = folder / "systemd-inhibit"
    program.write_text(f'#!/bin/sh\necho "$$ $@" > {folder}/started\n{script}\n')
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    return folder / "started"


async def _wait_for(path: Path) -> str:
    async with asyncio.timeout(10):
        while not path.exists() or not path.read_text().endswith("\n"):
            await asyncio.sleep(0.02)
    return path.read_text()


def _is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_the_computer_stays_awake_only_while_the_job_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _stand_in(tmp_path, monkeypatch, 'for last; do :; done; exec "$last"')
    async with keep_awake():
        pid, *options = (await _wait_for(started)).split()
        assert "--what=idle:sleep" in options and options[-1].endswith("/cat")
        assert _is_alive(int(pid))
    assert not _is_alive(int(pid))


async def test_a_helper_that_does_not_answer_holds_nothing_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _stand_in(tmp_path, monkeypatch, "exec sleep 60")
    monkeypatch.setattr("harnass.runtime.awake._END_S", 0.1)
    async with asyncio.timeout(5), keep_awake():
        pid = int((await _wait_for(started)).split()[0])


async def test_without_systemd_the_job_runs_all_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    async with keep_awake():
        pass


async def test_the_helper_ends_when_the_app_dies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started = _stand_in(tmp_path, monkeypatch, 'for last; do :; done; exec "$last"')
    code = (
        "import asyncio\nfrom harnass.runtime.awake import keep_awake\n"
        "async def main():\n    async with keep_awake():\n        await asyncio.sleep(60)\n"
        "asyncio.run(main())"
    )
    app = await asyncio.create_subprocess_exec(sys.executable, "-c", code)
    pid = int((await _wait_for(started)).split()[0])
    assert _is_alive(pid)
    app.send_signal(signal.SIGKILL)
    await app.wait()
    async with asyncio.timeout(5):
        while _is_alive(pid):
            await asyncio.sleep(0.02)
