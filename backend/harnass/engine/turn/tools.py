"""The calls of the model: running them, noticing what they changed, and telling the model what came back."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from collections.abc import AsyncIterator
from contextlib import aclosing
from itertools import groupby
from pathlib import Path

from harnass.engine import code_craft
from harnass.engine.progress import call_signature, changed_a_file
from harnass.engine.tool_check import Checked, check_call, only_looks, same_calls, told_tools
from harnass.engine.tool_schemas import COMMAND_TOOLS, EDIT_TOOLS, MUTATING_TOOLS, READ_ONLY_TOOLS, tool_name
from harnass.engine.turn import stuck
from harnass.engine.turn.state import Turn
from harnass.engine.worklog import WorklogManager
from harnass.models import ChatMessage, StepRecord, StreamEvent, ToolCall, ToolExecutionResult

_log = logging.getLogger(__name__)
_KEPT_ONCE = "[You wrote the same lines again and again. The app stopped that and kept them once. Look at the end of the file, and go on.]"
_LAST_WARNING_TEXT = (
    "[The same mistake keeps coming back. Read the error word by word, and do something different now. "
    "If it comes once more, the app stops here.]"
)
_VERIFIABLE_SUFFIXES = code_craft.CODE_SUFFIXES | {".sh", ".bash", ".sql", ".html", ".css", ".json", ".toml", ".yaml", ".yml"}
_VERIFIABLE_FILENAMES = frozenset({"Dockerfile", "Makefile"})


async def run_tools(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Run the calls of this step. Those that only read or check run at the same time, the others one after the other.

    What comes after a change runs after it, so that it sees what the change did.
    """
    turn.results_by_id, turn.blocked_calls, turn.same_calls, turn.call_notes = {}, set(), {}, {}
    extra = [tool.name for tool in turn.basis["extra_tools"]]
    _check_calls(turn, extra)
    calls = turn.parsed.tool_calls
    for tc in calls:
        yield StreamEvent(type="tool_call", data=tc.model_dump())
    names = ", ".join(tc.name for tc in calls[:3]) + (f" +{len(calls) - 3}" if len(calls) > 3 else "")
    yield StreamEvent(
        type="status",
        data={
            "stage": "tools",
            "label": f"Executing {names}...",
            "step": turn.step,
            "model_id": turn.session.active_model_id,
        },
    )
    _block_calls(turn)
    looks = await _commands_that_look(turn)
    turn.same_calls = same_calls(calls, set(turn.results_by_id), lambda tc: tc.id in looks)
    reads, checks, rest = _batches(turn, looks)
    if reads or checks:

        async def _one_by_one() -> None:  # their output goes to one terminal
            for tc in checks:
                turn.results_by_id[tc.id] = await turn.loop.run_tool(tc, turn.session, turn.cancel, extra)

        await asyncio.gather(_read(turn, reads, extra), _one_by_one())
    if turn.checking and turn.checking.command is None and any(tc.name in EDIT_TOOLS for tc in rest):
        yield StreamEvent(type="status", data={"stage": "tests", "label": "Running the tests once before the change"})
        await turn.checking.before()
    await _run_in_order(turn, rest, extra, failed=any(not turn.results_by_id[tc.id].ok for tc in checks))
    _answer_twins(turn)


def _check_calls(turn: Turn, extra: list[str]) -> None:
    """Look at every call before anything runs: fix harmless slips, and refuse what cannot run as it was sent."""
    told = told_tools(turn.assembled.tools)
    checked: list[Checked] = []
    for tc in turn.parsed.tool_calls:
        try:
            checked.append(check_call(tc, told, extra))
        except Exception:  # a mistake of the check must never end the answer: the call runs as it was sent
            _log.warning("A call of `%s` could not be checked", tc.name, exc_info=True)
            checked.append(Checked(tc))
    turn.parsed.tool_calls = [c.call for c in checked]
    for c in checked:
        if c.error:
            turn.results_by_id[c.call.id] = _refused(c.call, c.error)
        elif c.notes:
            turn.call_notes[c.call.id] = c.notes


async def _commands_that_look(turn: Turn) -> set[str]:
    """The commands of this step that only look.

    With a `grep -r` that question walks through the whole project. So it is asked beside the event loop, and only
    if the step has more than one call, because for a single one it decides nothing.
    """
    calls = turn.parsed.tool_calls
    if len(calls) < 2:
        return set()
    return {tc.id for tc in calls if tc.id not in turn.results_by_id and await asyncio.to_thread(only_looks, tc, turn.session)}


def _batches(turn: Turn, looks: set[str]) -> tuple[list[ToolCall], list[ToolCall], list[ToolCall]]:
    """Split the calls: those that only read, commands that only look, and everything from the first change on.

    Only what stands before the first change may run at the same time as the others. What comes later has to
    see what the change did, so it keeps its place.
    """
    reads: list[ToolCall] = []
    checks: list[ToolCall] = []
    rest: list[ToolCall] = []
    for tc in turn.parsed.tool_calls:
        if tc.id in turn.same_calls:
            continue
        only_reads, known = tc.name in READ_ONLY_TOOLS, tc.id in turn.results_by_id
        if only_reads and known:
            continue  # refused, and that stops nothing
        if not rest and only_reads:
            reads.append(tc)
        elif not rest and tc.id in looks and not known:
            checks.append(tc)
        else:
            rest.append(tc)
    return reads, checks, rest


def _answer_twins(turn: Turn) -> None:
    """A call sent twice ran once. The second one points back to the first, and says how that one ended."""
    said = "You sent this call twice in this step."
    for tc in turn.parsed.tool_calls:
        if tc.id not in turn.same_calls:
            continue
        first = turn.results_by_id[turn.same_calls[tc.id]]
        twin = ToolExecutionResult(tool_call_id=tc.id, tool_name=tc.name, ok=first.ok, output="")
        if first.ok:
            twin.output = f"[{said} It ran once, and its result is above.]"
        else:
            why = (first.error or "").strip().split("\n", 1)[0][:160]
            twin.error = f"{said} The first one did not work: {why}"
        turn.results_by_id[tc.id] = twin


def _refused(tc: ToolCall, error: str) -> ToolExecutionResult:
    return ToolExecutionResult(
        tool_call_id=tc.id, tool_name=tc.name, ok=False, output="", error=error, is_mutating=tc.name in MUTATING_TOOLS
    )


def _block_calls(turn: Turn) -> None:
    """Do not run a call that was cut off in the middle, nor one that has failed in the same way before."""
    if turn.cut_off:
        # The repair step can make half a call look complete, for example half a file
        last = turn.parsed.tool_calls[-1]
        turn.blocked_calls.add(last.id)
        turn.results_by_id[last.id] = _refused(
            last,
            "You wrote the same text again and again, so the app stopped you, and this call was not run. "
            "Send it again, and write every line once."
            if turn.reply.looped
            else f"Your reply hit the {turn.request.max_tokens}-token limit, so this call was cut "
            "off and not run. Send it again in smaller parts.",
        )
    for tc in turn.parsed.tool_calls:
        failed = turn.failures.get(call_signature(tc), 0)
        if failed >= turn.config.doom_loop_threshold:
            turn.blocked_calls.add(tc.id)
            turn.results_by_id[tc.id] = _refused(
                tc,
                f"Not run again: you sent exactly this `{tc.name}` {failed} times before, and it "
                "failed every time. The error is above. Change something: another path, other text or another tool.",
            )


async def _read(turn: Turn, reads: list[ToolCall], extra: list[str]) -> None:
    """Run calls that only read at the same time."""
    run = turn.loop.run_tool
    results = await asyncio.gather(*(run(tc, turn.session, turn.cancel, extra, data_enabled=turn.data_enabled) for tc in reads))
    turn.results_by_id |= {tc.id: res for tc, res in zip(reads, results, strict=True)}


async def _run_in_order(turn: Turn, calls: list[ToolCall], extra: list[str], *, failed: bool = False) -> None:
    """Run calls that change something one after the other, and the reads between two changes together.

    After a failure the other changes would build on nothing. The reads still run.
    """
    for only_reads, group in groupby(calls, key=lambda tc: tc.name in READ_ONLY_TOOLS):
        if only_reads:
            await _read(turn, [*group], extra)
            continue
        for tc in group:
            if tc.id in turn.blocked_calls or tc.id in turn.results_by_id:  # blocked, or refused by the check
                failed = True
                continue
            if failed:
                skipped = _refused(tc, "Skipped remaining mutating call after previous failure in batch.")
                turn.results_by_id[tc.id] = skipped.model_copy(update={"is_mutating": True})
                continue
            if turn.finishing and tc.name in EDIT_TOOLS:
                turn.finishing.before_edit(str(tc.argument("path", "file_path") or ""))
            res = turn.results_by_id[tc.id] = await turn.loop.run_tool(tc, turn.session, turn.cancel, extra)
            failed = not res.ok


async def note_changes(turn: Turn) -> None:
    """Notice which files were changed, and which of them nobody has tried out yet."""
    turn.stopped = turn.stop_wanted
    # A call sent twice changed nothing the second time
    done = [(tc, turn.results_by_id[tc.id]) for tc in turn.parsed.tool_calls if tc.id not in turn.same_calls]
    turn.progress.add_step([tc for tc, _ in done], [res for _, res in done])
    for tc, res in done:
        if changed_a_file(res):
            turn.warned = False
            written = res.files or [str(tc.argument("path", "file_path") or "").strip()]
            turn.craft_changed_files |= {name for name in written if name}
            turn.attempts.changed(Path(written[0]).name if written else "", res.diff or "")
            if turn.finishing:
                turn.finishing.after_change(written)
            if res.files and not res.output.startswith("(command exited with code 0"):
                turn.unverified_code_files.clear()  # it wrote something and ran it too
            else:
                turn.unverified_code_files |= {name for name in written if name and _is_verifiable(name)}
        elif tool_name(tc.name) in ("run", "inspect_page", "browser") and tc.id not in turn.blocked_calls:
            turn.unverified_code_files.clear()
        if res.ok and res.diff:
            turn.craft_changed_lines += sum(map(_is_a_change, res.diff.splitlines()))


def _is_verifiable(raw_path: str) -> bool:
    path = Path(raw_path.strip())
    return path.name in _VERIFIABLE_FILENAMES or path.suffix.lower() in _VERIFIABLE_SUFFIXES


def _is_a_change(line: str) -> bool:
    return line.startswith(("+", "-")) and not line.startswith(("+++", "---"))


async def keep_results(turn: Turn) -> AsyncIterator[StreamEvent]:
    """Save what came back, tell the model what to do about a mistake, and stop it when it goes in circles."""
    came_back, known_error, circle, note, shown = False, "", None, "", None
    last = turn.parsed.tool_calls[-1]
    for tc in turn.parsed.tool_calls:
        res = turn.results_by_id[tc.id]
        if turn.in_plain_chat and res.ok and tool_name(tc.name) == "web" and res.output:
            turn.web_outputs.append(res.output)
        yield StreamEvent(type="tool_result", data=res.model_dump())
        if tc.id not in turn.same_calls:  # it would count the first one again
            _count_failure(turn, tc, res)
        yield await _note_step(turn, tc, res)
        payload = _for_the_model(turn, tc, res)
        ran = tc.id not in turn.blocked_calls and tc.id not in turn.same_calls
        if not res.ok and not turn.stopped and ran:
            yield StreamEvent(type="mistake_reflection", data={"tool": tc.name, "error": res.error or ""})
        came_back = _comes_back(turn, tc) or came_back
        if tc.name in COMMAND_TOOLS and not res.ok and not turn.stopped and ran:
            known_error = turn.attempts.failed(str(tc.argument("command") or ""), res.output or res.error or "") or known_error
        if tc is last:
            circle = stuck.look(turn, came_back=came_back, known_error=bool(known_error))
            note, shown = _advice(turn, circle, known_error)
            turn.warned = turn.warned or came_back
            if note and not shown:  # one line, only for the model
                payload, note = f"{payload}\n{note}", ""
        await turn.save(
            ChatMessage(
                role="tool",
                content=payload,
                skill_note=note if tc is last else "",
                tool_call_id=tc.id,
                name=tc.name,
                model_id=turn.session.active_model_id,
                diff=res.diff,
                attachments=res.attachments,
            )
        )
    if shown:
        yield shown
    if circle is None or not circle[1] or turn.stopped:
        return
    if stuck.may_begin_again(turn):
        async with aclosing(stuck.begin_again(turn, circle[0])) as events:
            async for event in events:
                yield event
        if turn.began_again:
            return
    if circle[0] is stuck.Circle.SAME_ERROR:
        yield StreamEvent(
            type="doom_loop",
            data={
                "message": "Repeated identical tool failure detected; stopping loop so you can pivot or switch models.",
                "recent_errors": turn.recent_errors[-3:],
            },
        )
    same_error = circle[0] is stuck.Circle.SAME_ERROR
    yield await turn.end_because("doom_loop_breaker" if same_error else "circling", turn.parsed.content)


def _advice(turn: Turn, circle: tuple[stuck.Circle, bool] | None, known_error: str) -> tuple[str, StreamEvent | None]:
    """What the model reads behind the last result, and what the user sees of it."""
    if known_error:  # it lists what has failed, and that is enough
        says_it = stuck.helps(turn) and not (circle and circle[1])  # otherwise the next line in the chat says more
        return known_error, stuck.shown(stuck.Circle.KNOWN_ERROR, known_error.strip("[]")) if says_it else None
    if circle and not circle[1] and stuck.helps(turn) and not turn.stopped:
        return stuck.tell(turn, circle[0])
    if circle and circle[0] is stuck.Circle.SAME_ERROR and not circle[1]:
        return _LAST_WARNING_TEXT, None
    return ("" if turn.session.chat_only else turn.progress.reminder), None


def _count_failure(turn: Turn, tc: ToolCall, res: ToolExecutionResult) -> None:
    signature = call_signature(tc)
    if res.ok:
        turn.failures.pop(signature, None)
    else:
        turn.failures[signature] = turn.failures.get(signature, 0) + 1
        turn.recent_errors.append(_error_signature(res))
    if changed_a_file(res):  # what failed before can work now, such as a test
        turn.failures.clear()
        turn.recent_errors.clear()


def _comes_back(turn: Turn, tc: ToolCall) -> bool:
    """Whether the same error keeps coming back: A, A or A, B, A, and this call has failed often enough."""
    if tc.id in turn.blocked_calls and not turn.cut_off:
        return True
    errors = turn.recent_errors
    return (
        len(errors) >= 3
        and errors[-1] in (errors[-2], errors[-3])
        and turn.failures.get(call_signature(tc), 0) >= turn.config.doom_loop_threshold
    )


async def _note_step(turn: Turn, tc: ToolCall, res: ToolExecutionResult) -> StreamEvent:
    """Write a step into the worklog, which also the next model can read."""
    target = next((v for k in ("path", "command", "target", "pattern", "query", "question") if (v := tc.arguments.get(k))), "")
    if tc.id in turn.blocked_calls:
        status = "BLOCKED"
    elif res.ok:
        status = "OK"
    else:
        status = "ABORTED" if turn.stopped else "ERROR"
    error = res.error
    if not res.ok and res.output:
        tail = " | ".join(ln.strip() for ln in res.output.splitlines() if ln.strip())[-160:]
        if tail and tail not in (error or ""):
            error = f"{error} — {tail}" if error else tail
    step = StepRecord(
        step_number=await turn.store.next_step_number(turn.session.id),
        model_id=turn.session.active_model_id,
        intent=turn.parsed.intent or f"Invoke {tc.name}",
        action=tc.name,
        target=str(target)[:160],
        status=status,
        mistake_diagnosis=turn.parsed.mistake_diagnosis,
        error_snippet=error,
        scratch_log_path=res.scratch_path,
    )
    await turn.store.append_step(turn.session.id, step)
    turn.recent_steps.append(step)
    WorklogManager.append_step(turn.paths.worklog_path, turn.ws_layout.handoff_path, step, turn.recent_steps)
    return StreamEvent(
        type="worklog_appended",
        data={"step_number": step.step_number, "status": status, "worklog_path": str(turn.paths.worklog_path)},
    )


def _for_the_model(turn: Turn, tc: ToolCall, res: ToolExecutionResult) -> str:
    """Return the result of a call as the model reads it, with a hint when something is wrong."""
    # What the check fixed is said behind the result, and once in an answer: a model that always does it pays for each word
    notes = [note for note in turn.call_notes.get(tc.id, ()) if note not in turn.said_notes and tc.id not in turn.blocked_calls]
    turn.said_notes.update(notes)
    fixed = f"\n[{' '.join(notes)}]" if notes else ""
    if res.ok:
        payload = res.output
        if turn.mended and tc is turn.parsed.tool_calls[-1]:
            payload += f"\n{_KEPT_ONCE}"
        # In `python x.py | head` the command counts as done, because `head` worked
        if tc.name in COMMAND_TOOLS and (right_name := _right_name_hint(res.output)):
            payload += f"\n[{right_name}]"
        return f"{payload}{fixed}" if payload else fixed[1:]
    payload = f"ERROR: {res.error}"
    if res.output and res.output not in (res.error or ""):
        payload += f"\n{res.output}"
    payload += fixed
    if not turn.stopped and tc.id not in turn.blocked_calls and tc.id not in turn.same_calls:
        payload += (
            "\n[Step failed — diagnose the exact mistake before retrying. "
            f"Begin with `Mistake:`.]{recovery_hint(res)}"
        )
    return payload


def _error_signature(res: ToolExecutionResult) -> str:
    """Normalize an error string into a short stable signature."""
    raw = (res.error or res.output or "unknown_error").strip().splitlines()
    first = raw[0][:160] if raw else "unknown_error"
    return f"{res.tool_name}:{first}"


def _right_name_hint(output: str) -> str:
    """Say so if a missing program such as `python` exists as `python3`."""
    missing = re.search(r"(\w+): command not found", output)
    if missing and shutil.which(f"{missing[1]}3"):
        return f"This computer has `{missing[1]}3`, not `{missing[1]}`."
    return ""


def recovery_hint(res: ToolExecutionResult) -> str:
    """Return a concise actionable hint alongside mistake reflection (0 extra turns)."""
    err = res.error or ""
    if "Re-read anchors:\n" in err:
        return " Use the fresh `line:hash` anchors shown above."
    if "has not been read yet" in err or "changed on disk" in err:
        return " Read the target lines before editing."
    if "syntax check rejected" in err or "SyntaxError" in err:
        return f" Fix the reported line syntax and retry `{res.tool_name}`."
    if right_name := _right_name_hint(err):
        return f" {right_name}"
    if re.search(r"/(?:workspace|app|project|repo)\b.*No such file", err):
        return " You are already in the project folder. Use relative paths."
    if "File not found" in err:
        return " Use a suggested match, or search for the name with a pattern like *name*."
    return ""
