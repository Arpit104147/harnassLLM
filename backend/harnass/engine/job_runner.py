"""Works through a long job: makes the list of tasks, then does one after the other.

What a small model forgets, the app does by itself: the order of the tasks, a fresh context and a
save point for each one, and the tests after it.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing, suppress
from dataclasses import dataclass

from harnass.config import HarnessConfig, TerminalMode
from harnass.engine import second_look
from harnass.engine.archive import ChunkArchiver
from harnass.engine.checks import CheckResult, Verdict, judge, run_check
from harnass.engine.dialects import ModelDialectRegistry
from harnass.engine.job import MAX_TASKS, MAX_TRIES, JobTask, SavedJob
from harnass.engine.job_texts import (
    LIST_PROMPT,
    LIST_SHAPE,
    PLAN_CLOSING,
    again_text,
    check_text,
    first_sentence,
    one_line,
    read_tasks,
    task_text,
)
from harnass.engine.loop import AgentLoop
from harnass.engine.stopping import until_cancelled
from harnass.engine.parser import parse_model_output
from harnass.engine.project_facts import find_test_command
from harnass.engine.task_changes import TaskChanges
from harnass.engine.tool_schemas import COMMAND_TOOLS, MUTATING_TOOLS, READ_ONLY_TOOLS
from harnass.models import JOB_CHECK, JOB_GOAL, JOB_TASK, SessionInfo, StreamEvent, utc_now_iso
from harnass.permissions.policy import TerminalPolicyEngine
from harnass.providers.base import ProviderError, ProviderRequest
from harnass.runtime.awake import keep_awake
from harnass.storage import SessionStore, WorkspaceLayout
from harnass.tools.fs import FileSystemTools
from harnass.tools.pty_runner import PtyTerminalRunner
from harnass.tools.save_points import SavePoint, SavePointError, SavePoints

#: Makes the loop for one message. A mode given here counts in place of what the session allows
NewLoop = Callable[[SessionInfo, TerminalMode | None], AgentLoop]

_LIST_TOKENS = 3_000
_CHECK_TIMEOUT_S = 600
_EDIT_TOOLS = MUTATING_TOOLS - COMMAND_TOOLS
_NO_CLEAN_START_ENV = "HARNASS_NO_CLEAN_START"  # set by the evals to compare
_UNKNOWN = 1_000_000  # failing tests of a try whose tests did not run or name none
# After an error of the model server, before the next try. An engine that crashed needs a moment
_ERROR_WAITS_S = (5, 30)


@dataclass
class _Answer:
    """How the model's part of a try ended."""

    text: str = ""
    error: str = ""
    stopped: str = ""  # why the app ended it
    cut_off: bool = False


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
        self.config = config
        self.terminal = terminal
        self.new_loop = new_loop
        self.cancel = cancel
        self.engine_context_length = engine_context_length
        self.archiver = ChunkArchiver(config=config, store=store)
        self.points = SavePoints(layout, self.job.session_id)
        self._answer = _Answer()
        self._changes: TaskChanges | None = None  # of the task that is worked on
        self._calls: dict[str, str | None] = {}  # calls that may change files: the edited one
        self._before_command: SavePoint | None = None
        self._hint = ""  # for the user, added to the note at the end
        self._worked_before = self.job.worked_seconds
        self._start = time.monotonic()

    def plan(self) -> AsyncIterator[StreamEvent]:
        """Let the model look at the project without changing it, and make the list of tasks."""
        self.job.status = "planning"
        return self._keep_in_order(self._make_list())

    def run(self) -> AsyncIterator[StreamEvent]:
        """Do the tasks that are left, one after the other."""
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
        dialect = ModelDialectRegistry.detect(session.active_model_id)
        room = (self.engine_context_length or 1_000_000) - len(prompt) // 3 - 256
        quick = ModelDialectRegistry.build_reasoning_extra_body(
            session.active_model_id, session.reasoning_mode, reasoning_level="off"
        )
        for asked in ({"response_format": shape}, {}):  # not every server knows the first
            request = ProviderRequest(
                model_id=session.active_model_id,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=max(512, min(tokens, room)),
                dialect=dialect,
                extra_body={**quick, **asked},
                session_id=session.id,
            )
            written: list[str] = []
            stream = self.new_loop(session, None).adapter.stream_chat(request, self.cancel)
            try:
                async with aclosing(until_cancelled(stream, self.cancel)) as chunks:
                    async for chunk in chunks:
                        written.append(chunk.content_delta)
            except ProviderError:
                continue
            answer = "".join(written)
            return parse_model_output(answer, dialect=dialect).content or answer
        return ""

    # ------------------------------------------------------------------------- the tasks

    async def _do_tasks(self) -> AsyncIterator[StreamEvent]:
        job, saved = self.job, self.saved
        await self._put_away()  # the plan, and what was said since
        first = job.next_task
        # What a half done task broke stays its own fault. Everything else that fails now was there before
        if job.check_command and first and not first.save_point:
            saved.before = None
            yield self._doing("tests", "Running the tests once before the first task")
            before = await self._run_tests()
            if self.cancel.is_set():
                return
            saved.before = _to_compare(before)
            if not before.ran:
                self._hint = job.note = f"The tasks are not checked. {before.note}"
        while (task := job.next_task) is not None:
            if self.cancel.is_set():
                return
            async for event in self._do(task):
                yield event
            if not task.finished:
                return
        job.status = "done"
        done = sum(t.status == "done" for t in job.tasks)
        skipped = len(job.tasks) - done
        job.note = f"{done} of {len(job.tasks)} tasks are done, {skipped} skipped." if skipped else "All tasks are done."

    async def _do(self, task: JobTask) -> AsyncIterator[StreamEvent]:
        """Work on one task, in up to three tries."""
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
            if self.cancel.is_set():
                return
        self._changes = changes = TaskChanges(self.layout, job.session_id)
        changes.start(f"{task.id}:{task.save_point.id}")
        text, closing = task_text(job, task)
        name = JOB_TASK
        task.started_at = task.started_at or utc_now_iso()
        task.status, task.result, task.check, task.ended_at = "running", "", "", None
        asked_to_act = False
        started_over = False
        error = ""  # the first line of the last failing test

        for attempt in range(1, MAX_TRIES + 1):
            task.tries = attempt
            yield self._changed()
            place = {"index": number, "count": len(job.tasks), "title": task.title}
            yield StreamEvent(type="job_task", data={**place, "attempt": attempt})
            fresh = attempt == MAX_TRIES and not os.environ.get(_NO_CLEAN_START_ENV)
            if fresh and not self._answer.error and changes.changed():
                yield self._doing("save_point", "Starting over from the state before this task")
                changes.bring_back()
                started_over = True
                said = f"{task.check} {error}".strip()
                text, closing = task_text(job, task, again=again_text(first_sentence(self._answer.text), said))
                name = JOB_CHECK  # nothing from the failed tries is looked up again
                await self._put_away(f"{task.title}: two tries did not work")
            about = f"{task.title}\n{task.details}"
            async for event in self._ask(text, name=name, about=about, closing=closing):
                yield event
            if self.cancel.is_set():
                return

            after = None
            if not self._answer.error:
                await self._look_for_tests()
                if job.check_command:
                    yield self._doing("tests", "Running the tests")
                    after = await self._run_tests()
                    if self.cancel.is_set():
                        return
            verdict = self._judge(after)
            # After a clean start, only what the model does from then on counts: the user may have typed
            if verdict.good and ((started_over and not changes.changed()) or await self._is_unchanged(task)):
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
            failing = _failing(after) if changes.changed() else _UNKNOWN
            if attempt < MAX_TRIES:
                changes.keep_if_best(attempt, failing, task.check)
            else:
                task.check = changes.back_to_best(failing) or task.check
            yield self._changed()
            text, closing = check_text(job, task, verdict.for_user, verdict.for_model)
            name = JOB_CHECK
            if self._answer.error and attempt < MAX_TRIES:
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.cancel.wait(), _ERROR_WAITS_S[attempt - 1])
                if self.cancel.is_set():
                    return

        task.status, task.ended_at = "failed", utc_now_iso()
        job.settle()
        job.note = f"Task {number} did not work out after {MAX_TRIES} tries. {task.check}"

    # ------------------------------------------------------------------------- the second look

    async def _look_again(self, task: JobTask, changes: TaskChanges) -> AsyncIterator[StreamEvent]:
        """After a task whose tests pass: look for mistakes, and repair one that a test proves."""
        if not self.config.second_look or os.environ.get(second_look.OFF_ENV):
            return
        root = self.layout.workspace_root
        runner = second_look.find_runner(self.job.check_command, root)
        diff = second_look.diff_of(changes.changed()) if runner else ""
        sample = await asyncio.to_thread(second_look.find_sample, root, runner) if diff else None
        if runner is None or sample is None:
            return
        yield self._doing("tests", "Looking over the task again")
        about = one_line(f"{task.title}\n{task.details}", 1_200)
        answer = await self._ask_plain(second_look.prompt_for(about, diff, root, sample), second_look.SHAPE, 1_500)
        for mistake in second_look.read_mistakes(answer, about):
            if self.cancel.is_set():
                return
            placed = second_look.place(root, runner, sample, mistake)
            if placed is None or not await self._may_write(placed[0], mistake.test):
                continue
            result = await self._run_extra(placed, mistake.test)
            if second_look.proves(result, runner):
                async with aclosing(self._repair(task, changes, mistake, placed, result)) as events:
                    async for event in events:
                        yield event
                return  # one round for a task

    async def _may_write(self, name: str, text: str) -> bool:
        """The test is code of the model that runs, so it is asked for like any other edit."""
        session = await self._session()
        root = self.layout.workspace_root
        diff = "".join(f"+{line}\n" for line in text.splitlines())
        asked = await self.terminal.permissions.authorize_edit(
            session.id, root, root / name, f"+++ {name} (a test that is removed again)\n{diff}", session.terminal_mode
        )
        return asked.allowed

    async def _run_extra(self, placed: tuple[str, str], text: str) -> CheckResult:
        """Run the one test of a second look. The file is in the project only for this."""
        name, command = placed
        try:
            second_look.write_test(self.layout, self.job.session_id, name, text)
            return await run_check(
                self.terminal, await self._session(), command, timeout_s=120, cancel_event=self.cancel
            )
        except OSError:
            return CheckResult(command=command, ran=False, ok=False)
        finally:
            second_look.remove_test(self.layout, self.job.session_id)

    async def _repair(
        self,
        task: JobTask,
        changes: TaskChanges,
        mistake: second_look.Mistake,
        placed: tuple[str, str],
        result: CheckResult,
    ) -> AsyncIterator[StreamEvent]:
        """One more try for a proven mistake. The finished work stays if the try goes wrong."""
        where = f"{mistake.file}, line {mistake.line}: {one_line(mistake.what, 120)}"
        said = f"A second look found a mistake in {where}"
        yield StreamEvent(type="job_check", data={"good": False, "for_user": said, "attempt": task.tries})
        error = result.first_error.strip().rsplit("\n", 1)[-1]
        text = f"{said}\nThis small test fails ({error}):\n```\n{mistake.test.strip()}\n```"
        closing = f"Change the code so that this test passes, then say in one sentence what you did. Task: {task.title}."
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
            if self.cancel.is_set() or not self._judge(after).good or not (after.ran and after.ok):
                return
            if (await self._run_extra(placed, mistake.test)).ok:
                repaired = True
                self.saved.before = _to_compare(after)
        finally:
            state = changes.data.pop("look", None)
            if not repaired and state is not None:
                changes.bring_back(state)
            changes.save()
            end = "and it is repaired." if repaired else "which is not repaired."
            task.check = f"All tests pass. A second look found a mistake in {where}, {end}"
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
        elif not after.ran and (before is None or before.ran):  # new tests, or ones that ran before
            verdict = Verdict(
                good=False,
                for_user=after.note,
                for_model="They ran before this task." if before else "These tests are new.",
            )
            verdict.for_model += " Find what stops them now and fix it."
        elif before is not None and before.ran and not before.note and after.ok and after.note:
            verdict = Verdict(
                good=False, for_user=after.note, for_model="There were tests before this task. Bring them back."
            )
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

    async def _is_unchanged(self, task: JobTask) -> bool:
        """Tell whether the project is still as it was before the task."""
        assert task.save_point is not None
        try:
            back = await self.points.preview(task.save_point)
        except SavePointError:
            return False
        return not back.restores and not back.deletes

    # ------------------------------------------------------------------------- the tests

    async def _run_tests(self) -> CheckResult:
        before = self.saved.before
        timeout = _CHECK_TIMEOUT_S
        if before is not None and before.ran:  # a new endless loop should not cost ten minutes
            timeout = min(timeout, max(120, int(before.seconds * 5)))
        elif before is not None and before.seconds > 60:
            return before  # they did not end before the job either, so do not wait again
        return await run_check(
            self.terminal,
            await self._session(),
            self.job.check_command,
            timeout_s=timeout,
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
        turn = self.new_loop(session, mode).run_turn(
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
                if event.type == "done":
                    self._answer = _Answer(
                        text=data.get("content", ""),
                        stopped=data.get("message", ""),
                        cut_off=data.get("cut_off", False),
                    )
                elif event.type == "error":
                    self._answer = _Answer(error=data["message"])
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
            elif data["name"] not in READ_ONLY_TOOLS:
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

    async def _put_away(self, note: str = "") -> None:
        """Let the next message start light. What was said can still be found."""
        await self.archiver.checkpoint(session=await self._session(), layout=self.layout, note=note)

    async def _session(self) -> SessionInfo:
        """Return the session as it is now. The user may have changed the model or what is allowed."""
        session = await self.store.get_session(self.job.session_id)
        if session is None:
            raise LookupError("This chat was deleted.")
        return session

    def _doing(self, stage: str, label: str) -> StreamEvent:
        return StreamEvent(type="status", data={"stage": stage, "label": label})

    def _changed(self) -> StreamEvent:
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


def _to_compare(result: CheckResult) -> CheckResult:
    """Keep only what a later run is compared with."""
    return result.model_copy(update={"first_error": "", "errors": {}})
