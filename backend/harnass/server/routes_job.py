"""Routes for long jobs: plan one, change its list, run it, and go back to before a task."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from harnass.config import HarnessConfig, TerminalMode
from harnass.engine.archive import ChunkArchiver
from harnass.engine.job import Job, JobError, JobTask, SavedJob, TaskChange
from harnass.engine import second_look
from harnass.engine.job_runner import JobRunner, NewLoop
from harnass.engine.rule_check import RuleBook
from harnass.models import SessionInfo, StreamEvent
from harnass.server.live_turns import Busy
from harnass.server.sessions import find_session
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools.registry import Phase2ToolBundle
from harnass.tools.save_points import GoBackPreview, SavePoint, SavePointError, SavePoints, WentBack

#: The work of a job, given what it needs from the running server: loops, and when to stop
JobWork = Callable[[NewLoop, asyncio.Event], AsyncIterator[StreamEvent]]


class NewJobRequest(BaseModel):
    """What the user wants to have done."""

    goal: str = Field(max_length=20_000)
    engine_context_length: int | None = None


class RunJobRequest(BaseModel):
    """How to start a job or go on with it."""

    engine_context_length: int | None = None


class ChangeJobRequest(BaseModel):
    """The list as the user edited it."""

    tasks: list[TaskChange] = Field(max_length=200)
    check_command: str = Field(default="", max_length=1_000)


class JobBackPreview(GoBackPreview):
    """What going back to before a task would do to the files and to the list."""

    opens: list[str] = Field(default_factory=list)  # the titles of the tasks that are open again


class WentBackResponse(BaseModel):
    """The job after going back, and what happened to the files."""

    job: Job
    restored: list[str]
    deleted: list[str]
    note: str


def build_job_router(
    cfg: HarnessConfig,
    store: SessionStore,
    bundle: Phase2ToolBundle,
    start: Callable[[str, JobWork], Awaitable[StreamingResponse]],
    busy_with: Callable[[str], Busy | None],
) -> APIRouter:
    """Create the routes for long jobs."""
    router = APIRouter()
    going_back: set[str] = set()  # sessions whose files are being brought back right now

    async def _place(session_id: str) -> tuple[SessionInfo, WorkspaceLayout]:
        session = await find_session(store, session_id)
        return session, WorkspaceLayout(Path(session.workspace_root), cfg.global_config_dir)

    async def _code(session_id: str) -> tuple[SessionInfo, WorkspaceLayout]:
        session, layout = await _place(session_id)
        if session.chat_only:
            raise HTTPException(status_code=409, detail="Long jobs only work in Code mode.")
        return session, layout

    def _check_free(session_id: str) -> None:
        if session_id in going_back:
            raise HTTPException(status_code=409, detail="The files are being brought back. Wait a moment.")
        if busy_with(session_id) == "job":
            raise HTTPException(status_code=409, detail="The job is running. Pause it first.")

    async def _changeable(session_id: str) -> tuple[SavedJob, WorkspaceLayout]:
        """Return a job that nobody works on right now. No await may come before it is saved."""
        _, layout = await _code(session_id)
        _check_free(session_id)
        if busy_with(session_id) == "stopping":
            raise HTTPException(status_code=409, detail="The job is just stopping. Wait a moment.")
        return _load(layout, session_id), layout

    def _save(saved: SavedJob, layout: WorkspaceLayout) -> None:
        """Save the list, and let the requirements follow it: some wait for a task that cannot start."""
        saved.save(layout)
        RuleBook.load(RuleBook.path_of(layout, saved.job.session_id)).note_blocked(saved.job.waiting())

    def _task(saved: SavedJob, task_id: str) -> JobTask:
        for task in saved.job.tasks:
            if task.id == task_id:
                return task
        raise HTTPException(status_code=404, detail="This task is not in the list any more.")

    def _runner(
        saved: SavedJob, layout: WorkspaceLayout, new_loop: NewLoop, cancel: asyncio.Event, context: int | None
    ) -> JobRunner:
        return JobRunner(
            saved,
            config=cfg,
            layout=layout,
            store=store,
            terminal=bundle.for_workspace(layout.workspace_root).pty_runner,
            new_loop=new_loop,
            cancel=cancel,
            engine_context_length=context,
        )

    @contextmanager
    def _alone(session_id: str) -> Iterator[None]:
        """Keep everything else away from the job while files are brought back."""
        if busy_with(session_id):
            raise HTTPException(
                status_code=409, detail="This chat is still answering. Stop it or wait for it to finish."
            )
        going_back.add(session_id)
        try:
            yield
        except SavePointError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        finally:
            going_back.discard(session_id)

    @router.get("/sessions/{session_id}/job", response_model=Job | None)
    async def get_job(session_id: str) -> Job | None:
        """Return the job of a session, if it has one."""
        session, layout = await _place(session_id)
        if session.chat_only:
            return None
        running = busy_with(session_id) in ("job", "stopping")
        if not running:
            second_look.clean_up(layout, session_id)
        saved = SavedJob.load(layout, session_id, running=running)
        return saved.job if saved else None

    @router.post("/sessions/{session_id}/job")
    async def plan_job(session_id: str, body: NewJobRequest) -> StreamingResponse:
        """Let the model look at the project and write the list of tasks."""
        _, layout = await _code(session_id)
        _check_free(session_id)
        earlier = SavedJob.load(layout, session_id)
        if earlier and earlier.job.begun and earlier.job.next_task:
            raise HTTPException(
                status_code=409,
                detail="This session already has a job that is not done. Go on with it, or delete it first.",
            )
        if not body.goal.strip():
            raise HTTPException(status_code=422, detail="Describe what has to be done.")

        def work(new_loop: NewLoop, cancel: asyncio.Event) -> AsyncIterator[StreamEvent]:
            saved = SavedJob(job=Job(session_id=session_id, goal=body.goal.strip()))
            return _runner(saved, layout, new_loop, cancel, body.engine_context_length).plan()

        return await start(session_id, work)

    @router.put("/sessions/{session_id}/job", response_model=Job)
    async def change_job(session_id: str, body: ChangeJobRequest) -> Job:
        """Save the list as the user edited it."""
        saved, layout = await _changeable(session_id)
        try:
            saved.change(body.tasks, body.check_command)
        except JobError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _save(saved, layout)
        return saved.job

    @router.delete("/sessions/{session_id}/job", status_code=204)
    async def delete_job(session_id: str) -> Response:
        """Drop the list and its save points. The files of the project stay as they are."""
        _, layout = await _changeable(session_id)
        SavedJob.path(layout, session_id).unlink(missing_ok=True)
        RuleBook.load(RuleBook.path_of(layout, session_id)).note_blocked([])
        with suppress(SavePointError):
            await SavePoints(layout, session_id).forget()
        return Response(status_code=204)

    @router.post("/sessions/{session_id}/job/run")
    async def run_job(session_id: str, body: RunJobRequest | None = None) -> StreamingResponse:
        """Start a job, go on after a pause, or try a failed task again."""
        session, layout = await _code(session_id)
        _check_free(session_id)
        job = _load(layout, session_id).job
        if job.next_task is None:
            what = "All tasks are done." if job.tasks else "The list is empty."
            raise HTTPException(status_code=409, detail=f"{what} Add a task first.")
        if session.terminal_mode == TerminalMode.BASIC:
            raise HTTPException(
                status_code=409,
                detail="This session only allows reading and testing. Allow edits next to the message box first.",
            )

        def work(new_loop: NewLoop, cancel: asyncio.Event) -> AsyncIterator[StreamEvent]:
            # Read again: a job that was just paused has saved more since then
            saved = _load(layout, session_id)
            context = body.engine_context_length if body else None
            return _runner(saved, layout, new_loop, cancel, context).run()

        return await start(session_id, work)

    @router.post("/sessions/{session_id}/job/tasks/{task_id}/skip", response_model=Job)
    async def skip_task(session_id: str, task_id: str) -> Job:
        """Leave a task out."""
        saved, layout = await _changeable(session_id)
        try:
            saved.skip(_task(saved, task_id))
        except JobError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        _save(saved, layout)
        return saved.job

    def _point_before(task: JobTask) -> SavePoint:
        if task.save_point is None:
            raise HTTPException(
                status_code=409, detail="This task has not begun yet, so there is nothing to go back to."
            )
        return task.save_point

    @router.get("/sessions/{session_id}/job/tasks/{task_id}/back", response_model=JobBackPreview)
    async def preview_going_back(session_id: str, task_id: str) -> JobBackPreview:
        """Say which files and tasks going back to before a task would change. Nothing changes yet."""
        saved, layout = await _changeable(session_id)
        task = _task(saved, task_id)
        try:
            files = await SavePoints(layout, session_id).preview(_point_before(task))
        except SavePointError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        opens = [t.title for t in saved.undone_with(task) if t.status != "open" or t.started_at]
        return JobBackPreview(**files.model_dump(), opens=opens)

    def _answer(saved: SavedJob, went: WentBack, layout: WorkspaceLayout) -> WentBackResponse:
        _save(saved, layout)
        bundle.graph_manager.invalidate(layout.workspace_root)
        return WentBackResponse(
            job=saved.job, restored=went.restored, deleted=went.deleted, note=went.note
        )

    @router.post("/sessions/{session_id}/job/tasks/{task_id}/back", response_model=WentBackResponse)
    async def go_back(session_id: str, task_id: str) -> WentBackResponse:
        """Bring the project back to before a task. It and all that was done since are open again."""
        session, _ = await _code(session_id)
        saved, layout = await _changeable(session_id)
        task = _task(saved, task_id)
        point = _point_before(task)
        with _alone(session_id):
            went = await SavePoints(layout, session_id).go_back(point)
            # Otherwise the model reads that it has already done the task
            await ChunkArchiver(config=cfg, store=store).checkpoint(session=session, layout=layout)
            await store.forget_archive_lines(session_id, saved.first_turns[task_id])
            start = saved.starts.get(task_id)
            saved.go_back(task, went.undo)
            if start and saved.undo:  # what showed since then that a requirement works is gone too
                book = RuleBook.load(RuleBook.path_of(layout, session_id))
                saved.undo.proofs = book.go_back(layout.workspace_root, start.proof)
            return _answer(saved, went, layout)

    @router.post("/sessions/{session_id}/job/undo", response_model=WentBackResponse)
    async def undo_going_back(session_id: str) -> WentBackResponse:
        """Bring back the files and the list as they were before going back."""
        saved, layout = await _changeable(session_id)
        if saved.undo is None:
            raise HTTPException(status_code=409, detail="There is nothing to undo any more.")
        with _alone(session_id):
            went = await SavePoints(layout, session_id).go_back(saved.undo.point)
            RuleBook.load(RuleBook.path_of(layout, session_id)).count_again(saved.undo.proofs)
            saved.undo_going_back()
            return _answer(saved, went, layout)

    return router


def _load(layout: WorkspaceLayout, session_id: str) -> SavedJob:
    saved = SavedJob.load(layout, session_id)
    if saved is None:
        raise HTTPException(status_code=404, detail="This session has no job.")
    return saved
