"""Works through a long job: makes the list of tasks, then does one after the other.

What a small model forgets, the app does by itself: the order of the tasks, a fresh context and a
save point for each one, and the tests after it.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing, suppress
from dataclasses import dataclass

from harnass.config import HarnessConfig, TerminalMode
from harnass.engine import second_look, verification
from harnass.engine.attempts import SameFixes, failure_of
from harnass.engine.archive import ChunkArchiver
from harnass.engine.checks import CheckResult, TestStatus, Verdict, judge, patience, run_check
from harnass.engine.job import MAX_TASKS, JobTask, SavedJob, numbered
from harnass.engine.job_texts import (
    LIST_PROMPT,
    LIST_SHAPE,
    PLAN_CLOSING,
    TAKEN_BACK,
    again_text,
    check_text,
    first_sentence,
    one_line,
    read_tasks,
    task_text,
)
from harnass.engine.loop import AgentLoop
from harnass.engine.project_facts import find_test_command
from harnass.engine.rule_check import RuleBook
from harnass.engine.task_changes import TaskChanges, digest
from harnass.engine.tool_schemas import BROWSER_TOOLS, COMMAND_TOOLS, MUTATING_TOOLS, READ_ONLY_TOOLS
from harnass.models import JOB_CHECK, JOB_GOAL, JOB_TASK, RolloverOutcome, SessionInfo, StreamEvent, utc_now_iso
from harnass.permissions.policy import TerminalPolicyEngine
from harnass.runtime.awake import keep_awake
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools.fs import FileSystemTools
from harnass.tools.pty_runner import PtyTerminalRunner
from harnass.tools.save_points import SavePoint, SavePointError, SavePoints

#: Makes the loop for one message. A mode given here counts in place of what the session allows. It also takes
#: `config=`, the settings at the level of checks of the job, see `engine/verification.py`
NewLoop = Callable[..., AgentLoop]

_LIST_TOKENS = 3_000
_CHECK_TIMEOUT_S = 600
_EDIT_TOOLS = MUTATING_TOOLS - COMMAND_TOOLS
_NO_CLEAN_START_ENV = "HARNASS_NO_CLEAN_START"  # set by the evals to compare
_UNKNOWN = 1_000_000  # failing tests of a try whose tests did not run or name none
# After an error of the model server, before the next try. An engine that crashed needs a moment
_ERROR_WAITS_S = (5, 30)
# What `TaskChanges.back_to_best` says, which is no longer true once a failed task's changes are taken back
_BEST_TRY_RE = re.compile(r"\s*The files are as after try \d+, which had fewer failing tests\.")


@dataclass
class _Answer:
    """How the model's part of a try ended."""

    text: str = ""
    error: str = ""
    stopped: str = ""  # why the app ended it
    cut_off: bool = False
    full: bool = False  # the chat no longer fits into the model, and the user wants to shorten it himself


class JobRunner:
    """Works on the job of one session until it is done, fails, or `cancel` is set."""

    def __init__(
        self,
        saved: SavedJob,
        *,
        config: HarnessConfig,
        layout: WorkspaceLayout,
        store: SessionStore,
        terminal: PtyTerminalRunner,
        new_loop: NewLoop,
        cancel: asyncio.Event,
        engine_context_length: int | None = None,
    ) -> None:
        self.saved = saved
        self.job = saved.job
        self.layout = layout
        self.store = store
        self.config = self._given = config
        # How carefully the work is checked, chosen when the tasks begin
        self.level = verification.Level.BALANCED
        self.limits = verification.limits(config, self.level)
        self._tokens = 0  # that the model has read and written in this run
        self.terminal = terminal
        self.new_loop = new_loop
        self.cancel = cancel
        self.engine_context_length = engine_context_length
        self.archiver = ChunkArchiver(config=config, store=store)
        self.points = SavePoints(layout, self.job.session_id)
        # The user's own words, which a fresh context for each task would otherwise lose
        self.book = RuleBook.load(RuleBook.path_of(layout, self.job.session_id))
        self._answer = _Answer()
        self._changes: TaskChanges | None = None  # of the task that is worked on
        self._calls: dict[str, str | None] = {}  # calls that may change files: the edited one
        self._before_command: SavePoint | None = None
        self._hint = ""  # for the user, added to the note at the end
        self._failure = ""  # why the first task failed that other tasks went on after
        self._worked_before = self.job.worked_seconds
        self._start = time.monotonic()

    def plan(self) -> AsyncIterator[StreamEvent]:
        """Let the model look at the project without changing it, and make the list of tasks."""
        self.job.status = "planning"
        return self._keep_in_order(self._make_list())

    def run(self) -> AsyncIterator[StreamEvent]:
        """Do the tasks that are left, one after the other."""
        self._note_blocked()  # the user may have changed the list
        second_look.clean_up(self.layout, self.job.session_id)
        self.saved.undo, self.job.can_undo = None, False
        self.job.status, self.job.note = "running", ""
        return self._keep_in_order(self._do_tasks())

    async def _keep_in_order(self, work: AsyncIterator[StreamEvent]) -> AsyncIterator[StreamEvent]:
        """Pass on the events of `work`, and leave a job that can go on, however it ends."""
        try:
            async with keep_awake(), aclosing(work) as events:
                yield self._changed()
                async for event in events:
                    yield event
        except Exception as exc:
            self.job.settle()
            self.job.note = f"The job stopped because of an error in the app: {one_line(str(exc), 200)}"
            yield self._changed()
            raise
        finally:
            if self.job.status in ("planning", "running"):  # paused, or ended by force
                self.job.settle()
            self.job.note = f"{self.job.note} {self._hint}".strip()
            with suppress(OSError):
                self._save()
        yield self._changed()
        if self._answer.error and not self.job.tasks:
            yield StreamEvent(type="error", data={"message": self._answer.error})
        else:
            yield StreamEvent(type="done", data={"content": "", "message": self.job.note})

    # ------------------------------------------------------------------------- the list

    async def _make_list(self) -> AsyncIterator[StreamEvent]:
        job = self.job
        with suppress(SavePointError):  # those of an earlier job, which this one replaces
            await self.points.forget()
        async for event in self._ask(
            job.goal, name=JOB_GOAL, closing=PLAN_CLOSING, mode=TerminalMode.BASIC, plan_mode=True
        ):
            yield event
        if self.cancel.is_set():
            return
        if self._answer.error:
            job.status = "ready"
            job.note = "The model could not make a plan. Try again, or add the tasks yourself."
            if self._answer.full:
                job.note = self._answer.error
            return
        yield self._doing("task_list", "Writing the list of tasks")
        plan = self._answer.text
        written = await self._write_list(plan)
        if self.cancel.is_set():
            return
        tasks = read_tasks(written) or read_tasks(plan)
        job.tasks = tasks[:MAX_TASKS]
        job.check_command = await asyncio.to_thread(find_test_command, self.layout.workspace_root)
        self.saved.looks_for_tests = not job.check_command
        job.status = "ready"
        if not tasks:
            job.note = "The model wrote no list that the app can read. Please add the tasks yourself."
        elif len(tasks) > MAX_TASKS:
            job.note = f"The plan had {len(tasks)} steps. Only the first {MAX_TASKS} are in the list."

    async def _write_list(self, plan: str) -> str:
        """Let the model turn its plan into the list. An empty answer means that it did not work."""
        prompt = LIST_PROMPT.format(goal=self.job.goal, plan=plan or "(none)")
        return await self._ask_plain(prompt, LIST_SHAPE, _LIST_TOKENS)

    async def _ask_plain(self, prompt: str, shape: dict, tokens: int) -> str:
        """One request with nothing but `prompt`, without tools. Empty means that it did not work."""
        session = await self._session()
        adapter = self._loop(session, None).adapter
        return await second_look.ask_plain(adapter, session, prompt, shape, tokens, self.cancel, self.engine_context_length)

    # ------------------------------------------------------------------------- the tasks

    async def _do_tasks(self) -> AsyncIterator[StreamEvent]:
        job, saved = self.job, self.saved
        self.book.take_goal(job.goal)
        if suggested := await self._choose_level():
            yield suggested
        first = job.next_task
        # The plan, and what was said since. When the user compressed the chat of a paused task, its summary stays
        paused = first is not None and first.status == "open" and first.started_at is not None
        if not (paused and (await self._session()).compressed_summary):
            await self._put_away()
        # What a half done or failed task broke stays its own fault. Everything else that fails now was there before
        known = first and (first.save_point or (first.status == "failed" and saved.before))
        if job.check_command and first and not known:
            saved.before = None
            yield self._doing("tests", "Running the tests once before the first task")
            before = await self._run_tests()
            if self.cancel.is_set():
                return
            saved.before = _to_compare(before)
            if not before.ran:
                self._hint = job.note = f"The tasks are not checked. {before.note}"
        passed_over: list[JobTask] = []  # failed in this run, while tasks that do not wait for them went on
        while (task := self._next(passed_over)) is not None:
            if self.cancel.is_set():
                if passed_over:
                    self._end_with_failures(passed_over)
                return
            async for event in self._do(task):
                yield event
            if task.finished:
                job.update_blocked()  # what waited for it can start
                continue
            if task.status != "failed" or not job.has_dependencies:
                return
            if not passed_over and self._next([task]) is None:  # nothing else to do, so its files stay as they are
                self._failure = job.note
                self._end_with_failures([task])
                return
            if not await self._go_on_after(task, passed_over):
                return
            yield self._changed()
        if passed_over:
            self._end_with_failures(passed_over)
            return
        job.status = "done"
        done = sum(t.status == "done" for t in job.tasks)
        skipped = len(job.tasks) - done
        job.note = f"{done} of {len(job.tasks)} tasks are done, {skipped} skipped." if skipped else "All tasks are done."

    def _next(self, passed_over: list[JobTask]) -> JobTask | None:
        """The task to do now. One that failed in this run waits for the user, the others go on."""
        if not passed_over:
            return self.job.next_task
        again = [t for t in self.job.tasks if t.status == "failed" and t not in passed_over]
        ready = self.job.ready_tasks()
        return (again or ready or [None])[0]

    async def _go_on_after(self, task: JobTask, passed_over: list[JobTask]) -> bool:
        """Go on with the tasks that do not wait for a failed one. Its changes are taken back, so they are not blamed.

        Returns whether that worked. If the changes cannot be kept for the user first, they stay and the job ends.
        """
        assert self._changes is not None
        try:
            taken = await asyncio.to_thread(self._changes.take_back, self.points.snapshots, self.job.session_id)
        except OSError as exc:
            self.job.note = f"{self.job.note} The other tasks wait, because its changes could not be kept: {exc}"
            return False
        self._requirements_go_back(task)
        task.save_point = None  # the project is as if it had never begun
        back = TAKEN_BACK if taken else ""
        task.check = f"{one_line(_BEST_TRY_RE.sub('', task.check), 300)} {back}".strip()
        if not passed_over:
            self._failure = f"{_BEST_TRY_RE.sub('', self.job.note)} {back}".strip()
        passed_over.append(task)
        number = self.job.number_of(task.id)
        self.job.status = "running"
        self.job.note = f"Task {number} failed. The tasks that do not wait for it go on."
        self.job.update_blocked()
        await self._put_away(f"{task.title}: did not work out, its changes were taken back")
        return True

    def _requirements_go_back(self, task: JobTask, until: int | None = None) -> None:
        """The files are as before the task, or as they were when the evidence `until` was the newest."""
        start = self.saved.starts.get(task.id)
        self.book.go_back(self.layout.workspace_root, start.proof if start else 0, until)

    def _note_blocked(self) -> None:
        self.book.note_blocked(self.job.waiting())

    def _end_with_failures(self, passed_over: list[JobTask]) -> None:
        """Say what failed, and what could not start because of it."""
        job = self.job
        job.settle()
        waiting = [n for n, t in enumerate(job.tasks, start=1) if t.status == "blocked"]
        done = sum(t.status == "done" for t in job.tasks)
        parts = [self._failure, f"{done} of {len(job.tasks)} tasks are done."]
        if len(passed_over) > 1:
            parts.insert(1, f"{numbered(sorted(job.number_of(t.id) for t in passed_over[1:]))} failed too.")
        if waiting:
            parts.append(f"{numbered(waiting)} cannot start yet.")
        job.note = " ".join(p for p in parts if p)

    async def _choose_level(self) -> StreamEvent | None:
        """Take the level of checks from the settings. Only "auto" lets the app pick, and never more cost online."""
        chosen, online = self._given.verification_level, False
        if chosen == verification.AUTO:
            session = await self._session()
            online = self._loop(session, None).adapter.is_away(session.active_model_id)
        decision = verification.decide(
            chosen, self.job.goal, context_length=self.engine_context_length, online=online
        )
        self.level = decision.level
        self.config = verification.applied(self._given, decision.level)
        self.limits = verification.limits(self._given, decision.level)
        self.job.most_tries = self.limits.tries
        if not decision.note:
            return None
        return StreamEvent(type="test_check", data={"good": True, "outcome": "not_checked", "for_user": decision.note})

    async def _do(self, task: JobTask) -> AsyncIterator[StreamEvent]:
        """Work on one task, in as many tries as the level of checks allows, three as a rule."""
        job, saved = self.job, self.saved
        number = job.number_of(task.id)
        if task.save_point is None:
            yield self._doing("save_point", "Saving the state of the project")
            first_turn = await self.store.next_turn_index(job.session_id)
            try:
                task.save_point = await self.points.make(f"Before task {number}: {task.title}")
            except SavePointError as exc:
                job.settle()
                job.note = f"Task {number} did not start. {exc}"
                return
            saved.first_turns[task.id] = first_turn
            saved.begins(task, self.book.last_proof)
            if self.cancel.is_set():
                return
        self._changes = changes = TaskChanges(self.layout, job.session_id)
        changes.start(f"{task.id}:{task.save_point.id}")
        about = f"{task.title}\n{task.details}"
        text, closing = task_text(job, task)
        last = all(t.finished for t in job.tasks if t is not task)  # the last one to do gets all requirements
        wanted = self.book.for_task(about, last=last, shown=text)
        text = f"{text}\n\n{wanted}".strip()
        if extra := verification.asks(self.level):
            closing = f"{closing} {extra}"
        name = JOB_TASK
        task.started_at = task.started_at or utc_now_iso()
        task.status, task.result, task.check, task.ended_at = "running", "", "", None
        asked_to_act = False
        started_over = False
        error = ""  # the first line of the last failing test
        most, same, jump, stopped = self.limits.tries, SameFixes(), False, ""
        began, tokens, cost = time.monotonic(), self._tokens, await self._cost()
        failing = _UNKNOWN

        for attempt in range(1, most + 1):
            if attempt > 1 and (
                stopped := self.limits.reached(
                    seconds=time.monotonic() - began, tokens=self._tokens - tokens, cost=await self._cost() - cost
                )
            ):
                self._back_to_best(task, changes, failing)
                break
            task.tries = attempt
            yield self._changed()
            place = {"index": number, "count": len(job.tasks), "title": task.title}
            yield StreamEvent(type="job_task", data={**place, "attempt": attempt})
            # The last of three or more tries starts over, and so does the one after a repair that repeated itself
            fresh = (jump or (attempt == most and most >= 3)) and not started_over
            if fresh and not os.environ.get(_NO_CLEAN_START_ENV) and not self._answer.error and changes.changed():
                yield self._doing("save_point", "Starting over from the state before this task")
                changes.bring_back()
                self._requirements_go_back(task)
                started_over = True
                same.forget()
                said = f"{task.check} {error}".strip()
                text, closing = task_text(job, task, again=again_text(first_sentence(self._answer.text), said))
                text = f"{text}\n\n{wanted}".strip()
                name = JOB_CHECK  # nothing from the failed tries is looked up again
                await self._put_away(f"{task.title}: two tries did not work")
            async for event in self._ask(text, name=name, about=about, closing=closing):
                yield event
            if self.cancel.is_set():
                return
            if self._answer.full:  # another try would end in the same way
                yield StreamEvent(type="rollover", data=RolloverOutcome(triggered=False, kind="suggested").model_dump())
                job.settle()
                job.note = f"Paused at task {number}. {self._answer.error} Then go on with the job."
                return

            after = None
            if not self._answer.error:
                await self._look_for_tests()
                if job.check_command:
                    yield self._doing("tests", "Running the tests")
                    after = await self._run_tests()
                    if self.cancel.is_set():
                        return
                    self._note_tests(after, changes)
            verdict = self._judge(after)
            # Tests that pass only because they were made weaker do not count
            weaker = verification.weakened_tests(changes.changed(), about) if verdict.good else []
            if weaker:
                verdict = Verdict(
                    good=False,
                    for_user=f"The tests were made weaker: {'; '.join(weaker)}.",
                    for_model="Do not delete, skip or weaken tests to make them pass. Bring back what was there, "
                    "and fix the code instead:\n" + "\n".join(f"- {line}" for line in weaker),
                )
            if after is not None:  # the tests ran, or were meant to
                turn_index = await self.store.next_turn_index(job.session_id) - 1
                await self.store.add_check_result(
                    job.session_id, turn_index, outcome=verdict.outcome.value, good=verdict.good, status=after.status.value
                )
            # After a clean start, only what the model does from then on counts: the user may have typed
            if verdict.good and ((started_over and not changes.changed()) or await self._is_unchanged(task, changes)):
                verdict = Verdict(
                    good=asked_to_act,  # a small model often only says what it would do
                    for_user=f"Nothing was changed. {verdict.for_user if asked_to_act else ''}".strip(),
                    for_model="Describing a change is not enough, make it with the edit tool. "
                    "If nothing has to change, say why.",
                )
                asked_to_act = True
            task.check = verdict.for_user
            if after is not None or not verdict.good:
                seen = {"good": verdict.good, "for_user": verdict.for_user, "attempt": attempt}
                yield StreamEvent(type="job_check", data=seen)
            if verdict.good:
                task.status, task.ended_at = "done", utc_now_iso()
                task.result = first_sentence(self._answer.text)
                self._note_done(number, task)
                if after is not None and after.ran:
                    saved.before = _to_compare(after)  # later tasks must not break this one
                yield self._changed()
                if after is not None and after.ran and after.ok:
                    async with aclosing(self._look_again(task, changes)) as events:
                        async for event in events:
                            yield event
                await self._put_away(f"{task.title}: {task.result}")
                return
            error = after.first_error.strip().rsplit("\n", 1)[-1] if after is not None else ""
            # A try that left nothing behind is no better than one that did some of the work
            failing = _failing(after) if changes.changed() and not weaker else _UNKNOWN
            if attempt < most:
                changes.keep_if_best(attempt, failing, task.check, self.book.last_proof)
            else:
                self._back_to_best(task, changes, failing)
            failure = failure_of(after.failing, error) if after is not None and after.ran else ""
            repeated = same.again(_files_now(changes), failure)
            if repeated and started_over and attempt < most:
                stopped = "The same repair was tried twice in a row, and it failed the same way."
                self._back_to_best(task, changes, failing)
                yield self._changed()
                break
            jump = repeated
            yield self._changed()
            text, closing = check_text(job, task, verdict.for_user, verdict.for_model)
            name = JOB_CHECK
            if self._answer.error and attempt < most:
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.cancel.wait(), _ERROR_WAITS_S[min(attempt, len(_ERROR_WAITS_S)) - 1])
                if self.cancel.is_set():
                    return

        if self._answer.error and job.has_dependencies:
            # Without the model, the next tasks would fail in the same way, one after the other
            job.settle()
            job.note = f"Stopped in task {number}. {task.check} Continue goes on from here. {job.note}".strip()
            return
        task.status, task.ended_at = "failed", utc_now_iso()
        job.settle()
        if stopped:
            job.note = f"Task {number} stopped after {_tries(task.tries)}. {stopped} {task.check}".strip()
        else:
            job.note = f"Task {number} did not work out after {_tries(most)}. {task.check}"

    def _back_to_best(self, task: JobTask, changes: TaskChanges, failing: int) -> None:
        """Bring back the best try, if this one was worse, and what was known about the requirements then."""
        if said := changes.back_to_best(failing):
            task.check = said
            self._requirements_go_back(task, changes.data["best"].get("proof"))

    def _note_tests(self, after: CheckResult, changes: TaskChanges) -> None:
        """The tests of the task can verify requirements, or show that one fails."""
        names = [name for name, _, now in changes.changed() if now is not None]
        self.book.note_files(names)
        self.book.attach_test_run(self.layout.workspace_root, after, names)

    def _note_done(self, number: int, task: JobTask) -> None:
        """The model says that it did a task. That makes its requirements at most implemented, never verified."""
        for rule in self.book.relevant(f"{task.title}\n{task.details}"):
            self.book.attach_evidence(rule.id, "none", f"Task {number} is done, says the model: {task.result}", True)

    # ------------------------------------------------------------------------- the second look

    async def _look_again(self, task: JobTask, changes: TaskChanges) -> AsyncIterator[StreamEvent]:
        """After a task whose tests pass: look for mistakes, and repair the ones that a test proves."""
        if not self.config.second_look or os.environ.get(second_look.OFF_ENV):
            return
        root = self.layout.workspace_root
        runner = second_look.find_runner(self.job.check_command, root)
        diff = second_look.diff_of(changes.changed()) if runner else ""
        sample = await asyncio.to_thread(second_look.find_sample, root, runner) if diff else None
        if runner is None or sample is None:
            return
        yield self._doing("tests", "Looking over the task again")
        session = await self._session()
        about = one_line(f"{task.title}\n{task.details}", 1_200)
        look = await self._reviewer().look(
            self.new_loop(session, None).adapter,
            session,
            task=about,
            diff=diff,
            runner=runner,
            sample=sample,
            cancel=self.cancel,
            tests="all pass.",
            context_length=self.engine_context_length,
        )
        if self.cancel.is_set():
            return
        if doubts := second_look.doubts_event(look.doubts):
            yield doubts
        if look.proofs:  # one round for a task
            async with aclosing(self._repair(task, changes, look.proofs)) as events:
                async for event in events:
                    yield event

    def _reviewer(self) -> second_look.Reviewer:
        return second_look.Reviewer(self.terminal, self.layout)

    async def _repair(
        self, task: JobTask, changes: TaskChanges, proofs: list[second_look.Proof]
    ) -> AsyncIterator[StreamEvent]:
        """One more try for proven mistakes. The finished work stays if the try goes wrong."""
        said, text = second_look.repair_text(proofs)
        yield StreamEvent(type="job_check", data={"good": False, "for_user": said, "attempt": task.tries})
        closing = (
            "Change the code so that this test passes, then say in one sentence what you did. "
            f"Do not change the task or its tests. Task: {task.title}."
        )
        changes.data["look"] = changes.state()
        changes.save()
        repaired = False
        try:
            async for event in self._ask(text, name=JOB_CHECK, about=task.title, closing=closing):
                yield event
            if self.cancel.is_set() or self._answer.error:
                return
            yield self._doing("tests", "Running the tests")
            after = await self._run_tests()
            if self.cancel.is_set() or not self._judge(after).good or after.status is not TestStatus.PASSED:
                return
            if verification.weakened_tests(changes.changed(), f"{task.title}\n{task.details}"):
                return  # passing because the tests were made weaker is no repair
            session, reviewer = await self._session(), self._reviewer()
            for proof in proofs:
                if not (await reviewer.run_one(session, proof.placed, proof.mistake.test, self.cancel)).ok:
                    return
            repaired = True
            self.saved.before = _to_compare(after)
            if self.config.memory_enabled:
                from harnass.engine.memory import project_of, remember_fixes

                fixes = [(p.mistake.file, p.mistake.what) for p in proofs]
                place = self.layout.workspace_root
                project = project_of(str(place), session.worktree_base_root)
                await remember_fixes(self.store, project, fixes, session_id=session.id, files_root=place)
        finally:
            state = changes.data.pop("look", None)
            if not repaired and state is not None:
                changes.bring_back(state)
            changes.save()
            end = "and it is repaired." if repaired else "which is not repaired."
            if len(proofs) > 1:
                end = "and they are repaired." if repaired else "which are not repaired."
            # Without the repair, the work from before it is back, and its tests passed
            task.check = f"All tests pass. {said}, {end}"
        yield self._changed()

    def _judge(self, after: CheckResult | None) -> Verdict:
        """Say whether a try was good, and if not, what the model has to know."""
        answer, before = self._answer, self.saved.before
        if answer.error:
            return Verdict(
                good=False,
                for_user=f"The answer broke off with an error: {one_line(answer.error, 200)}",
                for_model="This was not your fault. Go on where you stopped.",
            )
        if after is None:
            verdict = Verdict(good=True, for_user="Not checked, because there is no test command.")
        elif before is None and not after.ran:
            stops = "These tests are new. Find what stops them and fix it."
            verdict = Verdict(good=False, for_user=after.note, for_model=stops)
        else:
            verdict = judge(before, after)
            if not verdict.good:
                verdict.for_model += "\n\nFind the cause and fix it. Do not weaken the tests."
        reason, advice = "", ""
        if answer.stopped:
            reason, advice = answer.stopped, "Do it in a different, simpler way."
        elif answer.cut_off:
            reason = "The answer was too long and was cut off."
            advice = "Make changes with the edit tool and in small parts, not in the answer."
        if not reason:
            return verdict
        tests = "" if verdict.good else verdict.for_model
        return Verdict(
            good=False,
            new_failures=verdict.new_failures,
            for_user=reason if verdict.good else f"{reason} {verdict.for_user}",
            for_model=f"{advice}\n\n{tests}".strip(),
        )

    async def _is_unchanged(self, task: JobTask, changes: TaskChanges) -> bool:
        """Tell whether the project is still as it was before the task."""
        assert task.save_point is not None
        started = task.started_at or ""
        if any(t is not task and t.status == "done" and (t.ended_at or "") > started for t in self.job.tasks):
            return not changes.changed()  # its save point is older than what other tasks did since
        try:
            back = await self.points.preview(task.save_point)
        except SavePointError:
            return False
        return not back.restores and not back.deletes

    # ------------------------------------------------------------------------- the tests

    async def _run_tests(self) -> CheckResult:
        before = self.saved.before
        if before is not None and not before.ran and before.seconds > 60:
            return before  # they did not end before the job either, so do not wait again
        return await run_check(
            self.terminal,
            await self._session(),
            self.job.check_command,
            timeout_s=patience(before, _CHECK_TIMEOUT_S),
            cancel_event=self.cancel,
        )

    async def _look_for_tests(self) -> None:
        """Find the tests of a project that had none when the job was planned."""
        job, root = self.job, self.layout.workspace_root
        if job.check_command or not self.saved.looks_for_tests:
            return
        found = await asyncio.to_thread(find_test_command, root)
        if not found:
            return
        mode = (await self._session()).terminal_mode
        rules = TerminalPolicyEngine.evaluate(found, root, root, mode)
        if rules.allowed and not rules.requires_approval:
            job.check_command, self.saved.looks_for_tests = found, False
            job.note = f"Found tests: {found} runs after each task now."
        else:  # the user has not seen this command yet
            self._hint = f"Found tests: {found}. Enter this command in the list, and it runs after each task."
            job.note = self._hint

    # ------------------------------------------------------------------------- small helpers

    async def _ask(
        self,
        text: str,
        *,
        name: str,
        closing: str,
        about: str = "",
        mode: TerminalMode | None = None,
        plan_mode: bool = False,
    ) -> AsyncIterator[StreamEvent]:
        """Send one message to the model and pass on what happens. How it ended is in `_answer`."""
        self._answer = _Answer()
        session = await self._session()
        turn = self._loop(session, mode).run_turn(
            session=session,
            user_text=text,
            name=name,
            about=about,
            closing=closing,
            plan_mode=plan_mode,
            cancel_event=self.cancel,
            engine_context_length=self.engine_context_length,
        )
        self._calls, self._before_command = {}, None
        async with aclosing(turn) as events:
            async for event in events:
                data = event.data
                # The tool runs only when the next event is asked for, so this comes before it
                if self._changes is not None and event.type in ("tool_call", "tool_result"):
                    await self._note_changes(event)
                if event.type == "telemetry":
                    self._tokens += max(0, (data.get("prompt_tokens") or 0) - (data.get("cached_tokens") or 0))
                    self._tokens += data.get("completion_tokens") or 0
                if event.type == "done":
                    self._answer = _Answer(
                        text=data.get("content", ""),
                        stopped=data.get("message", ""),
                        cut_off=data.get("cut_off", False),
                    )
                elif event.type == "error":
                    self._answer = _Answer(error=data["message"], full=bool(data.get("context_full")))
                elif event.type != "aborted":  # the stream of a job ends only once
                    yield event

    async def _note_changes(self, event: StreamEvent) -> None:
        """Keep track of what the model's tools do to the files."""
        changes, data = self._changes, event.data
        assert changes is not None
        if event.type == "tool_call":
            if data["name"] in _EDIT_TOOLS:
                arguments = data["arguments"]
                raw = str(arguments.get("path") or arguments.get("file_path") or "").strip()
                with suppress(OSError, ValueError, RuntimeError):
                    name = changes.name_of(FileSystemTools._resolve_path(raw, changes.root))
                    if raw and name:
                        changes.before(name)
                        self._calls[data["id"]] = name
            elif data["name"] not in READ_ONLY_TOOLS | BROWSER_TOOLS:
                self._calls[data["id"]] = None
                if self._before_command is None:
                    with suppress(SavePointError):
                        self._before_command = await self.points.make("Before a command")
            return
        if data["tool_call_id"] not in self._calls:
            return
        name = self._calls[data["tool_call_id"]]
        if name is not None:
            if data["ok"]:
                changes.after(name, data.get("wrote") or None)
            else:
                changes.not_made(name)
        elif self._before_command is not None:
            point, self._before_command = self._before_command, None
            edited = set(self._calls.values())
            with suppress(SavePointError):
                for path, held in (await self.points.changed_since(point)).items():
                    if path not in edited:
                        changes.before(path, held, given=True)
                        changes.after(path)

    def _loop(self, session: SessionInfo, mode: TerminalMode | None) -> AgentLoop:
        """A loop for one message, with the settings of the level of checks."""
        if self.config is self._given:
            return self.new_loop(session, mode)
        return self.new_loop(session, mode, config=self.config)

    async def _cost(self) -> float:
        """What this chat has cost at services so far. Only asked for when there is a limit."""
        if not self.limits.cost:
            return 0.0
        return sum((await self.store.cloud_spending(session_id=self.job.session_id)).costs.values())

    async def _put_away(self, note: str = "") -> None:
        """Let the next message start light. What was said can still be found."""
        await self.archiver.checkpoint(
            session=await self._session(), layout=self.layout, note=note, context_length=self.engine_context_length
        )

    async def _session(self) -> SessionInfo:
        """Return the session as it is now. The user may have changed the model or what is allowed."""
        session = await self.store.get_session(self.job.session_id)
        if session is None:
            raise LookupError("This chat was deleted.")
        return session

    def _doing(self, stage: str, label: str) -> StreamEvent:
        return StreamEvent(type="status", data={"stage": stage, "label": label})

    def _changed(self) -> StreamEvent:
        if self.job.has_dependencies:
            self._note_blocked()
        self._save()
        return StreamEvent(type="job", data=self.job.model_dump())

    def _save(self) -> None:
        self.job.worked_seconds = self._worked_before + int(time.monotonic() - self._start)
        self.saved.save(self.layout)


def _failing(after: CheckResult | None) -> int:
    """How many tests failed after a try, to compare the tries with each other."""
    if after is None or not after.ran:
        return _UNKNOWN
    return 0 if after.ok else len(after.failing) or _UNKNOWN


def _tries(count: int) -> str:
    return "1 try" if count == 1 else f"{count} tries"


def _files_now(changes: TaskChanges) -> str:
    """The state of the files a task changed, short. Empty when it changed nothing."""
    changed = sorted(changes.changed(), key=lambda one: one[0])
    return digest("\n".join(f"{name}:{digest(now)}" for name, _, now in changed).encode()) if changed else ""


def _to_compare(result: CheckResult) -> CheckResult:
    """Keep only what a later run is compared with."""
    return result.model_copy(update={"first_error": "", "errors": {}})
