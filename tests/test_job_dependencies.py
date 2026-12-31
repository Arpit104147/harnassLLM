"""Tasks of a long job that wait for others: the order, what a failed task blocks, and what is refused."""

import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from harnass.engine import job_runner
from harnass.engine.job import Job, JobError, JobTask, SavedJob, TaskChange
from harnass.engine.job_texts import LIST_PROMPT, read_tasks, waits_for
from harnass.providers.base import ProviderError
from harnass.storage import WorkspaceLayout
from harnass.tools.save_points import SavePoint
from tests.fakes.jobs import QUICK, SILENT, JobServer, call, edit, only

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


def _sent(job: Job, **waits: list[str]) -> list[TaskChange]:
    """The list as the page sends it, with other dependencies for some tasks, such as `t2=[]`."""
    return [
        TaskChange(id=t.id, title=t.title, details=t.details, depends_on=waits.get(f"t{t.id}", t.depends_on)) for t in job.tasks
    ]


def test_a_task_that_the_user_frees_goes_on_without_the_failed_one(tmp_path: Path) -> None:
    saved = SavedJob(job=_job([], [1], [], states=("failed", "open", "open")))
    saved.job.note = "Task 1 did not work out after 3 tries. 0 of 3 tasks are done. Task 2 cannot start yet."
    saved.job.settle()
    saved.change(_sent(saved.job, t2=[]), "")
    assert _states(saved.job) == ["failed", "open", "open"]
    assert saved.job.note == "Task 1 did not work out after 3 tries. 0 of 3 tasks are done."
    # No task says any more what it waits for, but they do not go one after the other, or it would wait all the same
    assert saved.job.has_dependencies and [t.id for t in saved.job.ready_tasks()] == ["2", "3"]
    layout = WorkspaceLayout(tmp_path, tmp_path / "global")
    saved.save(layout)
    loaded = SavedJob.load(layout, "s")
    assert loaded is not None and loaded.job.has_dependencies

    # Set by hand: this one waits for the failed one now, and the third for that
    saved.change(_sent(saved.job, t2=["1"], t3=["2"]), "")
    assert _states(saved.job) == ["failed", "blocked", "blocked"]
    assert saved.job.note.endswith("0 of 3 tasks are done. Tasks 2 and 3 cannot start yet.")
    assert not saved.job.free_order


def test_without_a_failure_a_list_without_dependencies_goes_one_after_the_other() -> None:
    saved = SavedJob(job=_job([], [], []))
    saved.change(_sent(saved.job, t3=["1"]), "")
    assert saved.job.has_dependencies
    saved.change(_sent(saved.job, t3=[]), "")
    assert not saved.job.has_dependencies


def test_a_task_that_is_taken_out_frees_nobody_for_good() -> None:
    saved = SavedJob(job=_job([], [], [2], states=("failed", "open", "open")))
    saved.job.settle()
    saved.change([TaskChange(id="1", title="T1"), TaskChange(id="3", title="T3", depends_on=[])], "")
    assert not saved.job.free_order  # it waited for a task that is gone, which says nothing about the failed one


def test_skipping_a_blocked_task_frees_those_behind_it_and_the_note_follows() -> None:
    saved = SavedJob(job=_job([], [1], [2], [1], states=("failed", "open", "open", "open")))
    saved.job.note = "Task 1 did not work out after 3 tries. Tasks 2, 3 and 4 cannot start yet."
    saved.job.settle()
    saved.skip(saved.job.tasks[1])
    assert _states(saved.job) == ["failed", "skipped", "open", "blocked"]
    assert saved.job.note == "Task 1 did not work out after 3 tries. Task 4 cannot start yet."
    assert [t.id for t in saved.job.ready_tasks()] == ["3"]


def test_going_back_keeps_what_a_task_waits_for() -> None:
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
        ("Add login (after 1, 2, and 4)", ("Add login", [1, 2, 4])),
        ("Add login (after 1-3)", ("Add login", [1, 2, 3])),
        ("Add login (after tasks 1 to 3, 5)", ("Add login", [1, 2, 3, 5])),
        ("Add login (after #2)", ("Add login", [2])),
        ("Add login (after Task 1 and Task 2)", ("Add login", [1, 2])),
        ("Add login (after 1 is done)", ("Add login", [1])),
        ("Add login (depends on: 1)", ("Add login", [1])),
        ("Add login (needs 1 & 2).", ("Add login", [1, 2])),
        ("Depends on: 1, 2", ("", [1, 2])),
        ("Restart after 5 minutes", ("Restart after 5 minutes", [])),
        ("Restart (after 5 seconds)", ("Restart (after 5 seconds)", [])),
        ("Restart, needs 2", ("Restart, needs 2", [])),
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


def test_a_number_that_is_no_earlier_task_stays_in_the_title() -> None:
    titles = "Add login", "Lock the account (after 5)", "**Log out the user** (after 30)", "Add the API, after 1"
    tasks = read_tasks(json.dumps({"tasks": [{"title": t, "details": ""} for t in titles]}))
    assert [t.title for t in tasks] == ["Add login", "Lock the account (after 5)", "Log out the user (after 30)", "Add the API"]
    assert [t.depends_on for t in tasks] == [[], [], [], [tasks[0].id]]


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
    taken = "1 test fails: test_mul. Its changes were taken back. Undo in the Changes tab brings each file back."
    assert job["note"] == f"Task 1 did not work out after 3 tries. {taken} 1 of 3 tasks are done. Task 2 cannot start yet."
    assert job["tasks"][0]["check"] == taken
    assert calc.files() == {"calc.py": CALC, "test_calc.py": TESTS, "README.md": "add"}

    # The file for older versions of the app, which do not know this state, calls it open
    assert [t["status"] for t in json.loads(calc.job_file.read_text())["job"]["tasks"]] == ["failed", "open", "done"]

    # Tried again, it works, and the task that waited for it can start
    await calc.run(
        call("read", path="calc.py"), edit("calc.py", MUL), edit("test_mul.py", TEST_MUL), "Now it multiplies.",
        edit("EXPLAIN.md", "mul multiplies"), "Explained it.",
    )  # fmt: skip
    job = await calc.job()
    assert (job["status"], _states(job)) == ("done", ["done", "done", "done"])
    assert job["note"] == "All tasks are done."


async def test_the_work_goes_on_with_a_task_that_the_user_freed(calc: JobServer) -> None:
    job = await calc.plan("Add mul", ("Add mul", "In calc.py, with a test."), ("Write a README (after 1)", ""), check=QUICK)
    fails = (edit("calc.py", MUL_WRONG), edit("test_mul.py", TEST_MUL), "a b c.", "a b c.", "a b c.")
    await calc.run(*fails)
    job = await calc.job()
    assert (_states(job), job["note"].rpartition(". ")[2]) == (["failed", "blocked"], "Task 2 cannot start yet.")
    freed = [{**{k: t[k] for k in ("id", "title", "details")}, "depends_on": []} for t in job["tasks"]]
    job = (await calc.put(freed, QUICK)).json()
    assert (_states(job), job["free_order"]) == (["failed", "open"], True) and "cannot start" not in job["note"]
    again = [call("read", path="calc.py"), call("read", path="test_mul.py"), *fails]
    await calc.run(*again, edit("README.md", "add"), "Wrote the README.")
    job = await calc.job()
    assert _states(job) == ["failed", "done"]
    assert calc.files()["README.md"] == "add"


async def test_the_list_cannot_be_saved_with_a_circle(calc: JobServer) -> None:
    job = await calc.plan("Two", ("One", ""), ("Two (after 1)", ""))
    first, second = (t["id"] for t in job["tasks"])
    refused = await calc.put([{"id": first, "title": "One", "depends_on": [second]}, {"id": second, "title": "Two"}])
    assert refused.status_code == 422
    assert refused.json()["detail"] == "Tasks 1, 2 wait for each other in a circle, so none of them could start."
    kept = await calc.put([{"id": second, "title": "Two"}, {"id": first, "title": "One"}])  # moved, still waits
    assert [(t["title"], t["depends_on"]) for t in kept.json()["tasks"]] == [("Two", [first]), ("One", [])]


THREE = ("Add mul", "In calc.py, with a test."), ("Explain mul (after 1)", ""), ("Write a README", "")
README = edit("README.md", "add"), "Wrote the README."


def _fails(name: str = "mul") -> list:
    """Three tries that leave a wrong function and a test that shows it."""
    code = MUL_WRONG.replace("mul", name)
    return [edit("calc.py", code), edit(f"test_{name}.py", TEST_MUL.replace("mul", name)), "a b c.", "a b c.", "a b c."]


async def test_going_back_opens_what_was_done_since_and_not_what_stands_below(calc: JobServer) -> None:
    await calc.plan("Add mul", *THREE, check=QUICK)
    await calc.run(*_fails(), *README)
    await calc.run(
        call("read", path="calc.py"), edit("calc.py", MUL), edit("test_mul.py", TEST_MUL), "Now it multiplies.",
        edit("EXPLAIN.md", "mul multiplies"), "Explained it.",
    )  # fmt: skip
    done, files = await calc.job(), calc.files()
    assert _states(done) == ["done", "done", "done"]
    first, _, third = (f"/tasks/{t['id']}/back" for t in done["tasks"])

    # The README was written first. Before it, there was nothing of the other two either
    preview = (await calc.http.get(f"/sessions/{calc.id}/job{third}")).json()
    assert preview["opens"] == ["Add mul", "Explain mul", "Write a README"]
    assert preview["restores"] == ["calc.py"] and sorted(preview["deletes"]) == ["EXPLAIN.md", "README.md", "test_mul.py"]
    went = (await calc.post(third)).json()["job"]
    assert _states(went) == ["open", "open", "open"] and calc.files() == {"calc.py": CALC, "test_calc.py": TESTS}
    undone = (await calc.post("/undo")).json()["job"]
    assert _states(undone) == ["done", "done", "done"] and calc.files() == files

    # The first one was done after the README, which therefore stays
    assert (await calc.http.get(f"/sessions/{calc.id}/job{first}")).json()["opens"] == ["Add mul", "Explain mul"]
    went = (await calc.post(first)).json()["job"]
    assert _states(went) == ["open", "open", "done"] and went["status"] == "paused"
    assert calc.files() == {"calc.py": CALC, "test_calc.py": TESTS, "README.md": "add"}


async def test_going_back_to_before_a_task_leaves_one_that_had_failed_by_then(calc: JobServer) -> None:
    await calc.plan("Add mul", *THREE, check=QUICK)
    await calc.run(*_fails(), *README)
    job = await calc.job()
    went = (await calc.post(f"/tasks/{job['tasks'][2]['id']}/back")).json()["job"]
    assert _states(went) == ["failed", "blocked", "open"]
    assert went["note"].startswith("Task 1 failed. 1 test fails: test_mul.")


async def _requirements(server: JobServer) -> dict[str, str]:
    rows = (await server.http.get(f"/sessions/{server.id}/requirements")).json()["items"]
    return {row["text"].split()[2]: row["status"] for row in rows}


TWO_RULES = (
    "Do these:\n- The function multiply returns the product of two numbers.\n"
    "- The function divide returns the quotient of two numbers.\n- The README names every function."
)


async def test_a_requirement_goes_back_with_the_code_that_did_it(calc: JobServer) -> None:
    tasks = ("Add multiply and divide functions", "multiply returns the product, divide the quotient"), *THREE[1:]
    await calc.plan(TWO_RULES, *tasks, check=QUICK)
    both = CALC + "\ndef multiply(a, b):\n    return a * b\n\ndef divide(a, b):\n    return a * b\n"
    test_multiply = "from calc import multiply\n\ndef test_multiply_returns_product():\n    assert multiply(2, 3) == 6\n"
    test_divide = "from calc import divide\n\ndef test_divide_returns_quotient():\n    assert divide(6, 3) == 2\n"
    seen = []

    def told(request) -> str:
        seen.append(request.messages[-1]["content"])
        return "I do not know."

    await calc.run(
        edit("calc.py", both), edit("test_multiply.py", test_multiply), edit("test_divide.py", test_divide),
        "a b c.", "a b c.", "a b c.", *README,
    )  # fmt: skip
    assert "test_multiply.py" not in calc.files()
    assert await _requirements(calc) == {"multiply": "pending", "divide": "pending", "names": "pending"}
    # So the next try hears of both again
    await calc.run(told, "a b c.", "a b c.")
    assert "The function multiply returns the product" in seen[0]


async def test_a_requirement_follows_going_back_and_undo(calc: JobServer) -> None:
    await calc.plan(TWO_RULES, ("Add multiply", "It returns the product."), ("Write a README", "Every function."), check=QUICK)
    test_multiply = "from calc import multiply\n\ndef test_multiply_returns_product():\n    assert multiply(2, 3) == 6\n"
    await calc.run(
        edit("calc.py", MUL.replace("mul", "multiply")), edit("test_multiply.py", test_multiply), "Added it.", *README,
    )  # fmt: skip
    assert (await _requirements(calc))["multiply"] == "verified"
    first = (await calc.job())["tasks"][0]["id"]
    await calc.post(f"/tasks/{first}/back")
    assert set((await _requirements(calc)).values()) == {"pending"}
    await calc.post("/undo")
    assert (await _requirements(calc))["multiply"] == "verified"


async def test_the_best_try_counts_again_when_the_last_one_was_worse(calc: JobServer) -> None:
    await calc.plan(TWO_RULES, ("Add multiply and divide", "product, quotient"), check=QUICK)
    both = CALC + "\ndef multiply(a, b):\n    return a * b\n\ndef divide(a, b):\n    return a * b\n"
    test_multiply = "from calc import multiply\n\ndef test_multiply_returns_product():\n    assert multiply(2, 3) == 6\n"
    test_divide = "from calc import divide\n\ndef test_divide_returns_quotient():\n    assert divide(6, 3) == 2\n"
    await calc.run(
        edit("calc.py", both), edit("test_multiply.py", test_multiply), edit("test_divide.py", test_divide),
        "a b c.", "a b c.", "I give up.",
    )  # fmt: skip
    assert "test_multiply.py" in calc.files()  # the third try began with nothing and did nothing, so the second is back
    assert await _requirements(calc) == {"multiply": "verified", "divide": "failed", "names": "pending"}


async def test_the_best_try_of_a_failed_task_can_be_brought_back(calc: JobServer) -> None:
    await calc.plan("Add mul", *THREE, check=QUICK)
    await calc.run(*_fails(), *README)
    assert calc.files() == {"calc.py": CALC, "test_calc.py": TESTS, "README.md": "add"}

    shown = (await calc.http.get(f"/sessions/{calc.id}/snapshots")).json()
    newest = {Path(s["target_path"]).name: s["step_id"] for s in shown}  # what the Undo button of a file takes back
    for name in ("calc.py", "test_mul.py"):
        undone = await calc.http.post(f"/sessions/{calc.id}/snapshots/{newest[name]}/restore")
        assert undone.status_code == 200 and not undone.json()["kept_copy"]
    assert calc.files() == {"calc.py": MUL_WRONG, "test_mul.py": TEST_MUL, "test_calc.py": TESTS, "README.md": "add"}

    # Tried again from there, the test that failed before still has to pass
    stream = await calc.run("It is right.", edit("calc.py", MUL), "Now it multiplies.", edit("EXPLAIN.md", "x"), "Explained it.")
    assert [c["good"] for c in only("job_check", stream)] == [False, True, True]
    assert _states(await calc.job()) == ["done", "done", "done"]
    read = str([r.messages for r in calc.model.requests])
    assert "Its changes were taken back." in read and "Changes tab" not in read  # that is only for the user


async def test_a_failed_task_keeps_its_files_when_nothing_else_can_go_on(calc: JobServer) -> None:
    await calc.plan("Add mul", *THREE[:2], check=QUICK)
    await calc.run(*_fails())
    job = await calc.job()
    assert _states(job) == ["failed", "blocked"] and "test_mul.py" in calc.files()
    assert job["note"] == (
        "Task 1 did not work out after 3 tries. 1 test fails: test_mul. The files are as after try 2, "
        "which had fewer failing tests. 0 of 2 tasks are done. Task 2 cannot start yet."
    )


@pytest.mark.parametrize("closed", [False, True])
async def test_a_half_done_task_comes_before_one_that_failed(calc: JobServer, closed: bool) -> None:
    await calc.plan("Add mul", *THREE[:2], ("Break add for a moment", ""), check=QUICK)
    broken = CALC.replace("a + b", "a - b")
    running = await calc.run_until_silent(*_fails(), call("read", path="calc.py"), edit("calc.py", broken), SILENT)
    on_disk = calc.job_file.read_text()
    await calc.pause()
    await running
    if closed:  # what is there if the power fails
        calc.job_file.write_text(on_disk)
    job = await calc.job()
    assert (job["status"], _states(job)) == ("paused", ["failed", "blocked", "open"])
    assert job["note"] == "Task 1 failed. It is tried again after task 3."

    stream = await calc.run(
        call("read", path="calc.py"), edit("calc.py", CALC + "\n"), "Repaired add.",
        call("read", path="calc.py"), edit("calc.py", MUL), edit("test_mul.py", TEST_MUL), "Now it multiplies.",
        edit("EXPLAIN.md", "x"), "Explained it.",
    )  # fmt: skip
    assert [(t["index"], t["attempt"]) for t in only("job_task", stream)] == [(3, 1), (1, 1), (2, 1)]
    assert _states(await calc.job()) == ["done", "done", "done"]


async def test_without_the_model_server_the_job_stops_and_no_task_fails(calc: JobServer) -> None:
    await calc.plan("Five", ("One", ""), ("Two (after 1)", ""), ("Three", ""), ("Four", ""), ("Five", ""), check=QUICK)
    before = len(calc.model.requests)
    gone = ProviderError("Could not reach the model server.")
    await calc.run(edit("one.txt", "1"), gone, gone, gone)
    job = await calc.job()
    assert (job["status"], _states(job)) == ("paused", ["open"] * 5)
    assert job["note"] == (
        "Stopped in task 1. The answer broke off with an error: Could not reach the model server. Continue goes on from here."
    )
    assert len(calc.model.requests) - before == 4 and calc.files()["one.txt"] == "1"

    stream = await calc.run("It is there already.", *(s for n in "2345" for s in (edit(f"{n}.txt", n), f"Wrote {n}.")))
    assert [t["index"] for t in only("job_task", stream)] == [1, 2, 3, 4, 5]
    assert _states(await calc.job()) == ["done"] * 5


async def test_two_failed_tasks_are_both_tried_again_and_both_named(calc: JobServer) -> None:
    await calc.plan("Add mul", *THREE[:2], ("Add pow", ""), check=QUICK)
    await calc.run(*_fails(), call("read", path="calc.py"), *_fails("pow"))
    job = await calc.job()
    assert _states(job) == ["failed", "blocked", "failed"]
    assert job["note"].startswith("Task 1 did not work out after 3 tries. 1 test fails: test_mul.")
    assert job["note"].endswith("Task 3 failed too. 0 of 3 tasks are done. Task 2 cannot start yet.")
    assert calc.files() == {"calc.py": CALC, "test_calc.py": TESTS}  # what is left of one is never blamed on the other

    look = call("read", path="calc.py")
    stream = await calc.run(look, *_fails(), look, *_fails("pow"))
    assert [(t["index"], t["attempt"]) for t in only("job_task", stream)] == [(n, k) for n in (1, 3) for k in (1, 2, 3)]
    assert _states(await calc.job()) == ["failed", "blocked", "failed"]

    # When one of them works, what waited for it goes on, whatever becomes of the other
    good = look, edit("calc.py", MUL), edit("test_mul.py", TEST_MUL), "Now it multiplies."
    wrong = MUL + "\ndef pow(a, b):\n    return a + b\n"
    bad = look, edit("calc.py", wrong), edit("test_pow.py", TEST_MUL.replace("mul", "pow")), "a b c.", "a b c.", "a b c."
    stream = await calc.run(*good, *bad, edit("EXPLAIN.md", "x"), "Explained it.")
    assert [(t["index"], t["attempt"]) for t in only("job_task", stream)] == [(1, 1), (3, 1), (3, 2), (3, 3), (2, 1)]
    assert _states(await calc.job()) == ["done", "done", "failed"]
    assert calc.files()["calc.py"] == MUL


async def test_a_task_goes_on_as_soon_as_what_it_waits_for_is_done(calc: JobServer) -> None:
    await calc.plan("Add mul", ("Add pow", ""), ("Add mul", ""), ("Explain mul (after 2)", ""), check=QUICK)
    look = call("read", path="calc.py")
    await calc.run(*_fails("pow"), look, *_fails())
    assert _states(await calc.job()) == ["failed", "failed", "blocked"]
    # The first fails once more. The second works now, so the third is not blocked any longer
    good = look, edit("calc.py", MUL), edit("test_mul.py", TEST_MUL), "Now it multiplies."
    await calc.run(look, *_fails("pow"), *good, edit("EXPLAIN.md", "x"), "Explained it.")
    assert _states(await calc.job()) == ["failed", "done", "done"]


async def test_a_requirement_is_blocked_with_its_task_and_free_again(calc: JobServer) -> None:
    rules = "Do these:\n- Add the function multiply.\n- Explain the product with an example.\n- Write a README for beginners."
    tasks = ("Add the function multiply", ""), ("Explain the product (after 1)", "With an example."), ("Write a README", "Beginners.")
    await calc.plan(rules, *tasks, check=QUICK)
    await calc.run(*_fails(), *README)

    async def states() -> list[str]:
        return [r["status"] for r in (await calc.http.get(f"/sessions/{calc.id}/requirements")).json()["items"]]

    assert await states() == ["pending", "blocked", "implemented"]
    job = await calc.job()
    await calc.post(f"/tasks/{job['tasks'][0]['id']}/skip")
    assert await states() == ["pending", "pending", "implemented"]


# --------------------------------------------------------------------------- done by somebody else


def test_a_task_that_agents_did_is_written_down() -> None:
    job = _job([], [1], [], states=("open", "open", "failed"))
    job.settle()
    assert job.finish_from_outside("1", "Added the store.\n" + "word " * 100)
    assert (job.tasks[0].status, job.status) == ("done", "failed")
    assert job.tasks[0].result.startswith("Added the store. word") and len(job.tasks[0].result) <= 160
    assert job.tasks[0].started_at and job.tasks[0].ended_at
    assert [t.id for t in job.ready_tasks()] == ["2"]
    assert not job.finish_from_outside("1", "Twice") and not job.finish_from_outside("x", "Gone")
    assert job.finish_from_outside("2", "") and job.finish_from_outside("3", "Repaired.")
    assert (job.status, job.note) == ("done", "")


def test_a_running_job_saves_its_list_itself() -> None:
    job = _job([], [])
    job.status = "running"
    assert not job.finish_from_outside("1", "Done.") and _states(job) == ["open", "open"]


def test_what_agents_did_cannot_be_lost_by_undo(tmp_path: Path) -> None:
    layout = WorkspaceLayout(tmp_path, tmp_path / ".global")
    point = SavePoint(id="1", label="", created_at="", kind="git", step_id=0)
    saved = SavedJob(job=_job([], [1], states=("done", "done")))
    saved.job.tasks[0].save_point = point
    saved.go_back(saved.job.tasks[0], point)
    saved.save(layout)
    assert SavedJob.load(layout, "s").undo is not None
    saved.job.finish_from_outside("1", "Done.")
    saved.save(layout)
    loaded = SavedJob.load(layout, "s")
    assert loaded.undo is None and not loaded.job.can_undo


def test_a_blocked_task_is_saved_as_open_for_older_versions(tmp_path: Path) -> None:
    layout = WorkspaceLayout(tmp_path, tmp_path / ".global")
    saved = SavedJob(job=_job([], [1], states=("failed", "open")))
    saved.job.settle()
    saved.save(layout)
    text = SavedJob.path(layout, "s").read_text(encoding="utf-8")
    assert '"blocked"' not in text and "Waits for" not in text
    assert _states(saved.job) == ["failed", "blocked"]  # only in the file
    for running in (False, True):
        loaded = SavedJob.load(layout, "s", running=running)
        assert _states(loaded.job) == ["failed", "blocked"]
        assert loaded.job.tasks[1].blocked_reason == "Waits for task 1, which failed."
