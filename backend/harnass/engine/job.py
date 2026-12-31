"""The list of tasks of a long job, saved after every change.

A small model forgets what it planned. So the app keeps the list, and what is written here decides
what comes next, also after the app was closed in the middle.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from harnass.engine.checks import CheckResult
from harnass.in_place import put_in_place
from harnass.models import utc_now_iso
from harnass.storage import WorkspaceLayout
from harnass.tools.save_points import SavePoint

MAX_TASKS = 20
MAX_TRIES = 3
TITLE_CHARS = 120
DETAILS_CHARS = 1_000


_NO_PLAN = "The planning was cut short. Describe the job again, or add the tasks yourself."


class JobError(ValueError):
    """Something the list does not allow. The message is written for the user."""


class JobTask(BaseModel):
    """One small step of a job."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    title: str
    details: str = ""
    # "blocked": a task that it waits for failed, so it cannot start
    status: Literal["open", "running", "done", "failed", "skipped", "blocked"] = "open"
    # The ids of the tasks that must be done or skipped first. Empty in jobs saved before 0.9.4
    depends_on: list[str] = Field(default_factory=list)
    blocked_reason: str = ""  # one line, why it waits
    result: str = ""  # one line, what the model said it did
    check: str = ""  # one line about the tests
    tries: int = 0
    save_point: SavePoint | None = None  # the project before this task
    started_at: str | None = None
    ended_at: str | None = None

    @property
    def finished(self) -> bool:
        return self.status in ("done", "skipped")


class Job(BaseModel):
    """A big task that the app works through in small steps."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    session_id: str
    goal: str
    status: Literal["planning", "ready", "running", "paused", "failed", "done"] = "planning"
    tasks: list[JobTask] = Field(default_factory=list)
    check_command: str = ""  # nothing means that there are no tests
    note: str = ""  # one sentence for the user, such as why it stopped
    most_tries: int = MAX_TRIES  # for each task, as the level of checks allows, see `engine/verification.py`
    can_undo: bool = False
    worked_seconds: int = 0
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)

    @property
    def has_dependencies(self) -> bool:
        """Whether any task says which tasks it waits for. Without, the tasks go one after the other, as before."""
        return any(t.depends_on for t in self.tasks)

    @property
    def next_task(self) -> JobTask | None:
        """The task to work on now: a running or failed one first, else the first that is ready.

        Without dependencies, this is the first task that is not finished, as it always was.
        """
        if not self.has_dependencies:
            return next((t for t in self.tasks if not t.finished), None)
        stuck = next((t for t in self.tasks if t.status in ("running", "failed")), None)
        ready = self.ready_tasks()
        return stuck or (ready[0] if ready else next((t for t in self.tasks if not t.finished), None))

    def ready_tasks(self) -> list[JobTask]:
        """The open tasks whose dependencies are all done or skipped, in the order of the list."""
        finished = {t.id for t in self.tasks if t.finished}
        known = {t.id for t in self.tasks}
        return [
            t for t in self.tasks if t.status == "open" and all(d in finished or d not in known for d in t.depends_on)
        ]

    def check_dependencies(self) -> None:
        """Refuse a dependency on an unknown task, on itself, or in a circle. The message is for the user."""
        numbers = {t.id: n for n, t in enumerate(self.tasks, start=1)}
        for number, task in enumerate(self.tasks, start=1):
            if task.id in task.depends_on:
                raise JobError(f"Task {number} cannot wait for itself.")
            if any(d not in numbers for d in task.depends_on):
                raise JobError(f"Task {number} waits for a task that is not in the list.")
        if circle := self._circle():
            names = ", ".join(str(numbers[i]) for i in circle)
            raise JobError(f"Tasks {names} wait for each other in a circle, so none of them could start.")

    def _circle(self) -> list[str]:
        """The ids of tasks that wait for each other in a circle, or nothing."""
        waits = {t.id: [d for d in t.depends_on if d != t.id] for t in self.tasks}
        state: dict[str, int] = {}  # 1 while its dependencies are followed, 2 when they are all seen
        path: list[str] = []

        def follow(task_id: str) -> list[str]:
            state[task_id] = 1
            path.append(task_id)
            for dep in waits.get(task_id, []):
                if state.get(dep) == 1:
                    return path[path.index(dep) :]
                if dep in waits and dep not in state and (found := follow(dep)):
                    return found
            state[task_id] = 2
            path.pop()
            return []

        for task_id in waits:
            if task_id not in state and (found := follow(task_id)):
                return found
        return []

    def update_blocked(self) -> None:
        """Block the open tasks that wait, also through others, for a failed task. Free them when it no longer failed."""
        by_id = {t.id: t for t in self.tasks}

        def failed_below(task: JobTask, seen: set[str]) -> JobTask | None:
            for dep in task.depends_on:
                below = by_id.get(dep)
                if below is None or dep in seen:
                    continue
                seen.add(dep)
                if below.status == "failed":
                    return below
                if not below.finished and (found := failed_below(below, seen)):
                    return found
            return None

        for task in self.tasks:
            if task.status not in ("open", "blocked"):
                continue
            failed = failed_below(task, set())
            if failed is None:
                task.status, task.blocked_reason = "open", ""
            else:
                task.status = "blocked"
                task.blocked_reason = f"Waits for task {self.number_of(failed.id)}, which failed."

    @property
    def begun(self) -> bool:
        return any(t.started_at for t in self.tasks)

    def number_of(self, task_id: str) -> int:
        """Return the place of a task in the list, counted from 1."""
        for number, task in enumerate(self.tasks, start=1):
            if task.id == task_id:
                return number
        raise KeyError(task_id)

    def settle(self) -> None:
        """Give a job that nobody works on any more the status that fits its tasks."""
        planning = self.status == "planning"
        for task in self.tasks:
            if task.status == "running":
                task.status, task.tries = "open", 0
        self.update_blocked()
        if not self.tasks:
            self.status = "paused" if planning else "ready"
        elif self.next_task is None:
            self.status = "done"
        elif self.next_task.status == "failed":
            self.status = "failed"
            return  # the note still says why
        else:
            self.status = "paused" if self.begun else "ready"
        self.note = "" if self.tasks or not planning else _NO_PLAN


class TaskChange(BaseModel):
    """A task as the user wrote it. Without an id it is a new one."""

    id: str | None = None
    title: str
    details: str = ""
    # The ids of the tasks it waits for. Nothing keeps what the task had
    depends_on: list[str] | None = None

    @field_validator("title", "details")
    @classmethod
    def _trim(cls, value: str) -> str:
        return value.strip()


class _Undo(BaseModel):
    """What going back changed."""

    point: SavePoint
    job: Job


class SavedJob(BaseModel):
    """What `job.json` holds: the job, and what the app remembers for itself."""

    job: Job
    # The run of the tests that a task is compared with. Only what fails since then is its fault
    before: CheckResult | None = None
    # There was no test command yet, so the app looks again after each task
    looks_for_tests: bool = False
    # The first message of each task that has begun, by its number in the session
    first_turns: dict[str, int] = Field(default_factory=dict)
    undo: _Undo | None = None

    # ------------------------------------------------------------------ on disk

    @staticmethod
    def path(layout: WorkspaceLayout, session_id: str) -> Path:
        return layout.sessions_dir / session_id / "job.json"

    @classmethod
    def load(cls, layout: WorkspaceLayout, session_id: str, *, running: bool = False) -> SavedJob | None:
        """Return the job of a session. A broken file counts as none, so that the session still opens.

        If it is not `running` but was saved like that, the app was closed in the middle.
        """
        try:
            saved = cls.model_validate_json(cls.path(layout, session_id).read_bytes())
        except (OSError, ValueError):
            return None
        try:
            saved.job.check_dependencies()
        except JobError:  # the file was changed by hand: the tasks go one after the other
            for task in saved.job.tasks:
                task.depends_on = []
            saved.job.update_blocked()
        if not running and saved.job.status in ("planning", "running"):
            saved.job.settle()
        return saved

    def save(self, layout: WorkspaceLayout) -> None:
        """Write the job down. The app may be closed at any moment, so a half file never counts."""
        self.job.updated_at = utc_now_iso()
        target = self.path(layout, self.job.session_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(".part")
        partial.write_text(self.model_dump_json(indent=1), encoding="utf-8")
        put_in_place(partial, target)

    # ------------------------------------------------------------------ changes by the user

    def change(self, wanted: list[TaskChange], check_command: str) -> None:
        """Take over the list as the user edited it. What is finished stays as it is, in front."""
        job = self.job
        # What is finished at the top of the list. With dependencies, a finished task can also come later
        first = next((n for n, t in enumerate(job.tasks) if not t.finished), len(job.tasks))
        past = job.tasks[:first]
        left = {t.id: t for t in job.tasks[len(past) :]}
        known = {t.id for t in past}
        rest: list[JobTask] = []
        given: set[str] = set()  # the tasks whose dependencies the user sent
        for item in wanted:
            if item.id in known:
                continue
            if not item.title:
                raise JobError("Every task needs a title.")
            if len(item.title) > TITLE_CHARS:
                raise JobError(f"The title of a task has at most {TITLE_CHARS} characters.")
            if len(item.details) > DETAILS_CHARS:
                raise JobError(f"The details of a task have at most {DETAILS_CHARS} characters.")
            task = left.pop(item.id or "", None) or JobTask(title=item.title)
            update: dict[str, object] = {"title": item.title, "details": item.details}
            if item.depends_on is not None:
                update["depends_on"] = list(dict.fromkeys(item.depends_on))
            rest.append(task := task.model_copy(update=update))
            if item.depends_on is not None:
                given.add(task.id)
        if len(past) + len(rest) > MAX_TASKS:
            raise JobError(f"A job has at most {MAX_TASKS} tasks.")
        _check_new_order(job, [*past, *rest], given)

        if not any(t.depends_on for t in rest):  # one after the other: only the next one can go on where it stopped
            for task in [t for t in rest if not t.finished][1:]:
                task.status, task.tries, task.save_point = "open", 0, None
        if check_command.strip() != job.check_command:
            self.looks_for_tests = False
            job.check_command, self.before = check_command.strip(), None
        job.tasks = [*past, *rest]
        self._rest()

    def skip(self, task: JobTask) -> None:
        """Leave a task out. What it changed so far stays. Tasks that wait for it can start."""
        if task.status not in ("open", "failed", "blocked"):
            raise JobError("Only a task that is not done yet can be skipped.")
        task.status, task.ended_at = "skipped", utc_now_iso()
        self._rest()

    def go_back(self, task: JobTask, undo: SavePoint) -> None:
        """Open a task and all later ones again, after the project went back to before it."""
        remembered = _Undo(point=undo, job=self.job.model_copy(deep=True))
        start = self.job.number_of(task.id) - 1
        self.job.tasks[start:] = [
            JobTask(id=t.id, title=t.title, details=t.details, depends_on=t.depends_on) for t in self.job.tasks[start:]
        ]
        self._rest()
        self.undo, self.job.can_undo = remembered, True

    def undo_going_back(self) -> None:
        """Bring the list back as it was before going back."""
        assert self.undo is not None
        self.job = self.undo.job
        self.undo, self.job.can_undo = None, False

    def _rest(self) -> None:
        self.undo, self.job.can_undo = None, False
        self.job.settle()


def _check_new_order(job: Job, tasks: list[JobTask], given: set[str]) -> None:
    """Refuse a list whose dependencies cannot work. Those kept on a task that was taken out are dropped."""
    ids = {t.id for t in tasks}
    for task in tasks:
        if task.id not in given:
            task.depends_on = [d for d in task.depends_on if d in ids]
    job.model_copy(update={"tasks": tasks}).check_dependencies()
