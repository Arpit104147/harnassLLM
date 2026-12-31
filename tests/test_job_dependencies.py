"""Tasks of a long job that wait for others: the order, what a failed task blocks, and what is refused."""

import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from harnass.engine import job_runner
from harnass.engine.job import Job, JobError, JobTask, SavedJob, TaskChange
from harnass.engine.job_texts import LIST_PROMPT, read_tasks, waits_for
from harnass.storage import WorkspaceLayout
from tests.fakes.jobs import QUICK, JobServer, call, edit

CALC = "def add(a, b):\n    return a + b\n"
TESTS = "from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"
MUL = CALC + "\ndef mul(a, b):\n    return a * b\n"
MUL_WRONG = CALC + "\ndef mul(a, b):\n    return a + b\n"
TEST_MUL = "from calc import mul\n\ndef test_mul():\n    assert mul(2, 3) == 6\n"


def _job(*waits: list[int], states: tuple[str, ...] = ()) -> Job:
    """A job with one task for each list of waits, by number. Task ids are "1", "2", ..."""
    tasks = [
        JobTask(id=str(n), title=f"T{n}", depends_on=[str(d) for d in deps], status=(states[n - 1] if states else "open"))
        for n, deps in enumerate(waits, start=1)
    ]
    return Job(session_id="s", goal="A goal", tasks=tasks)


def _states(job: Job | dict) -> list[str]:
    tasks = job["tasks"] if isinstance(job, dict) else [t.model_dump() for t in job.tasks]
    return [t["status"] for t in tasks]


# --------------------------------------------------------------------------- the order


def test_without_dependencies_the_order_is_as_before() -> None:
    job = _job([], [], [], states=("done", "failed", "open"))
    assert not job.has_dependencies
    assert job.next_task is job.tasks[1]
    assert [t.id for t in job.ready_tasks()] == ["3"]  # open, and waits for nothing


def test_the_next_task_is_the_first_that_is_ready() -> None:
    job = _job([3], [], [])  # the first waits for the third
    assert [t.id for t in job.ready_tasks()] == ["2", "3"]
    assert job.next_task.id == "2"
    job.tasks[1].status = job.tasks[2].status = "done"
    assert job.next_task.id == "1"


def test_a_skipped_task_counts_as_finished_for_those_that_wait() -> None:
    job = _job([], [1], states=("skipped", "open"))
    assert [t.id for t in job.ready_tasks()] == ["2"]


def test_a_failed_task_comes_first_so_that_it_is_tried_again() -> None:
    job = _job([], [], [1], states=("done", "failed", "open"))
    assert job.next_task.id == "2"


# --------------------------------------------------------------------------- blocked and free again


def test_a_failed_task_blocks_what_waits_for_it_also_through_others() -> None:
    job = _job([], [1], [2], [], states=("failed", "open", "open", "open"))
    job.update_blocked()
    assert _states(job) == ["failed", "blocked", "blocked", "open"]
    assert job.tasks[2].blocked_reason == "Waits for task 1, which failed."
    assert [t.id for t in job.ready_tasks()] == ["4"]

    job.tasks[0].status = "done"
    job.update_blocked()
    assert _states(job) == ["done", "open", "open", "open"]
    assert all(not t.blocked_reason for t in job.tasks)


def test_settle_blocks_and_says_failed() -> None:
    job = _job([], [1], states=("failed", "open"))
    job.status = "running"
    job.settle()
    assert (job.status, _states(job)) == ("failed", ["failed", "blocked"])


def test_skipping_a_failed_task_frees_the_others() -> None:
    saved = SavedJob(job=_job([], [1], states=("failed", "open")))
    saved.job.settle()
    saved.skip(saved.job.tasks[0])
    assert (saved.job.status, _states(saved.job)) == ("ready", ["skipped", "open"])


def test_a_blocked_task_can_be_skipped() -> None:
    saved = SavedJob(job=_job([], [1], [], states=("failed", "open", "open")))
    saved.job.settle()
    saved.skip(saved.job.tasks[1])
    assert _states(saved.job) == ["failed", "skipped", "open"]


# --------------------------------------------------------------------------- refused


@pytest.mark.parametrize(
    ("waits", "message"),
    [
        (([], [2]), "Task 2 cannot wait for itself."),
        (([], [7]), "Task 2 waits for a task that is not in the list."),
        (([2], [1]), "Tasks 1, 2 wait for each other in a circle, so none of them could start."),
        (([], [3], [4], [2]), "Tasks 2, 3, 4 wait for each other in a circle, so none of them could start."),
    ],
)
def test_what_cannot_work_is_refused(waits: tuple[list[int], ...], message: str) -> None:
    with pytest.raises(JobError) as refused:
        _job(*waits).check_dependencies()
    assert str(refused.value) == message


def test_a_change_with_a_circle_or_an_unknown_task_is_refused() -> None:
    saved = SavedJob(job=_job([], [1]))
    with pytest.raises(JobError, match="circle"):
        saved.change([TaskChange(id="1", title="T1", depends_on=["2"]), TaskChange(id="2", title="T2")], "")
    with pytest.raises(JobError, match="not in the list"):
        saved.change([TaskChange(id="1", title="T1"), TaskChange(title="New", depends_on=["x"])], "")


def test_a_change_keeps_dependencies_and_drops_those_on_a_deleted_task() -> None:
    saved = SavedJob(job=_job([], [1], [1, 2]))
    saved.change([TaskChange(id="3", title="T3"), TaskChange(id="2", title="T2 again")], "")
    assert [(t.id, t.title, t.depends_on) for t in saved.job.tasks] == [("3", "T3", ["2"]), ("2", "T2 again", [])]
    saved.change([TaskChange(id="3", title="T3", depends_on=[]), TaskChange(id="2", title="T2")], "")
    assert not saved.job.has_dependencies


def test_going_back_keeps_what_a_task_waits_for() -> None:
    from harnass.tools.save_points import SavePoint

    point = SavePoint(id="1", label="", created_at="", kind="git", step_id=0)
    saved = SavedJob(job=_job([], [1], states=("done", "done")))
    saved.job.tasks[0].save_point = point
    saved.go_back(saved.job.tasks[0], point)
    assert [t.depends_on for t in saved.job.tasks] == [[], ["1"]]


# --------------------------------------------------------------------------- saved jobs


def test_a_job_saved_before_dependencies_loads_and_runs_in_order(tmp_path: Path) -> None:
    layout = WorkspaceLayout(tmp_path, tmp_path / ".global")
    old = {
        "job": {
            "id": "j", "session_id": "s", "goal": "Old", "status": "failed", "note": "Task 1 failed.",
            "tasks": [
                {"id": "a", "title": "A", "status": "failed", "tries": 3},
                {"id": "b", "title": "B", "status": "open"},
            ],
        }
    }  # fmt: skip
    path = SavedJob.path(layout, "s")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(old), encoding="utf-8")
    saved = SavedJob.load(layout, "s")
    assert saved is not None
    assert _states(saved.job) == ["failed", "open"]  # nothing is blocked: without dependencies all waits for the first
    assert [t.depends_on for t in saved.job.tasks] == [[], []]
    assert saved.job.next_task.id == "a" and saved.job.note == "Task 1 failed."

    saved.save(layout)
    assert SavedJob.load(layout, "s").job.model_dump() == saved.job.model_dump()


def test_a_saved_circle_falls_back_to_one_after_the_other(tmp_path: Path) -> None:
    layout = WorkspaceLayout(tmp_path, tmp_path / ".global")
    SavedJob(job=_job([2], [1])).save(layout)
    saved = SavedJob.load(layout, "s")
    assert saved is not None and not saved.job.has_dependencies


# --------------------------------------------------------------------------- what the model writes


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("Write tests (after 2)", ("Write tests", [2])),
        ("Add login [after tasks 1 and 3]", ("Add login", [1, 3])),
        ("Add login, after 1, 2", ("Add login", [1, 2])),
        ("Add login - depends on step 1.", ("Add login", [1])),
        ("after 2", ("", [2])),
        ("Restart after 5 minutes", ("Restart after 5 minutes", [])),
        ("Run it after 2", ("Run it after 2", [])),
    ],
)
def test_after_n_is_read_from_the_end_of_a_line(line: str, found: tuple[str, list[int]]) -> None:
    assert waits_for(line) == found


def test_the_list_says_what_waits_for_what() -> None:
    answer = json.dumps(
        {
            "tasks": [
                {"title": "Add a store", "details": "store.py"},
                {"title": "Add the API (after 1)", "details": "api.py"},
                {"title": "Write a README", "details": "after 3"},  # itself: not earlier, so left out
                {"title": "Add a CLI (after 2, 1, 9)", "details": ""},
            ]
        }
    )
    tasks = read_tasks(answer)
    assert [t.title for t in tasks] == ["Add a store", "Add the API", "Write a README", "Add a CLI"]
    assert tasks[2].details == ""
    ids = [t.id for t in tasks]
    assert [t.depends_on for t in tasks] == [[], [ids[0]], [], [ids[1], ids[0]]]


def test_a_numbered_list_can_say_it_too() -> None:
    tasks = read_tasks("1. One\n2. **Two**: do b (after 1)\n3. Three")
    assert [(t.title, t.details) for t in tasks] == [("One", ""), ("Two", "do b"), ("Three", "")]
    assert [t.depends_on for t in tasks] == [[], [tasks[0].id], []]


def test_the_planning_prompt_tells_how_in_one_line() -> None:
    assert LIST_PROMPT.count("(after N)") == 1


# --------------------------------------------------------------------------- a job that runs


@pytest.fixture
async def calc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[JobServer]:
    monkeypatch.setattr(job_runner, "_ERROR_WAITS_S", (0, 0))
    async with JobServer(tmp_path) as server:
        server.write("calc.py", CALC)
        server.write("test_calc.py", TESTS)
        yield server


async def test_a_failed_task_blocks_only_what_waits_for_it(calc: JobServer) -> None:
    tasks = ("Add mul", "In calc.py, with a test."), ("Explain mul (after 1)", ""), ("Write a README", "")
    job = await calc.plan("Add mul", *tasks, check=QUICK)
    assert [t["depends_on"] for t in job["tasks"]] == [[], [job["tasks"][0]["id"]], []]
    assert [t["title"] for t in job["tasks"]][1] == "Explain mul"

    # The first fails. What it changed is taken back, the README is written, and its explanation waits
    await calc.run(
        edit("calc.py", MUL_WRONG), edit("test_mul.py", TEST_MUL), "a b c.", "a b c.", "a b c.",
        edit("README.md", "add"), "Wrote the README.",
    )  # fmt: skip
    job = await calc.job()
    assert (job["status"], _states(job)) == ("failed", ["failed", "blocked", "done"])
    assert job["tasks"][1]["blocked_reason"] == "Waits for task 1, which failed."
    assert job["note"] == (
        "Task 1 did not work out after 3 tries. 1 test fails: test_mul. Its changes were taken back. "
        "1 of 3 tasks are done. Task 2 cannot start yet."
    )
    assert job["tasks"][0]["check"] == "1 test fails: test_mul. Its changes were taken back, so that other tasks could go on."
    assert calc.files() == {"calc.py": CALC, "test_calc.py": TESTS, "README.md": "add"}

    # Tried again, it works, and the task that waited for it can start
    await calc.run(
        call("read", path="calc.py"), edit("calc.py", MUL), edit("test_mul.py", TEST_MUL), "Now it multiplies.",
        edit("EXPLAIN.md", "mul multiplies"), "Explained it.",
    )  # fmt: skip
    job = await calc.job()
    assert (job["status"], _states(job)) == ("done", ["done", "done", "done"])
    assert job["note"] == "All tasks are done."


async def test_the_list_cannot_be_saved_with_a_circle(calc: JobServer) -> None:
    job = await calc.plan("Two", ("One", ""), ("Two (after 1)", ""))
    first, second = (t["id"] for t in job["tasks"])
    refused = await calc.put([{"id": first, "title": "One", "depends_on": [second]}, {"id": second, "title": "Two"}])
    assert refused.status_code == 422
    assert refused.json()["detail"] == "Tasks 1, 2 wait for each other in a circle, so none of them could start."
    kept = await calc.put([{"id": second, "title": "Two"}, {"id": first, "title": "One"}])  # moved, still waits
    assert [(t["title"], t["depends_on"]) for t in kept.json()["tasks"]] == [("Two", [first]), ("One", [])]
