"""What a model is told in a long job, and how its answers become a list of tasks.

Small models follow whatever they read last. So each message comes with a `closing` line that says
what to do now, and that ends up behind everything else.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

from harnass.engine.job import DETAILS_CHARS, MAX_TASKS, TITLE_CHARS, Job, JobTask

RESULT_CHARS = 160
_UNDO = " Undo in the Changes tab brings each file back."  # only for the user
#: Said of a failed task when others go on after it
TAKEN_BACK = f"Its changes were taken back.{_UNDO}"
# Most jobs are described in fewer characters. A rule that is left out here is a rule that is broken
_GOAL_CHARS = 1_600
_FINISHED_SHOWN = 4

PLAN_CLOSING = (
    "Only plan now, nothing can be changed yet. The steps are carried out later, one at a time. "
    "Name every rule given above (names, formats, limits) in the step it applies to."
)

LIST_PROMPT = f"""Turn a plan into a list of small tasks. A developer does them one after the other and never sees the plan.

Rules:
- 1 to {MAX_TASKS} tasks, in the order in which they have to be done.
- Each task changes at most about three files. After each one, the project works.
- Tests belong to the task that they test. They are not a task of their own.
- title: what to do, in at most 10 words.
- A task that needs earlier ones done first ends its title with (after N), like (after 1, 3).
- details: which files and exactly what. Every rule of the job (names, formats, limits) belongs into the details of the task it applies to, word for word.
- Only what the job asks for.

The job:
{{goal}}

The plan:
{{plan}}

Answer only with JSON like this:
{{{{"tasks": [{{{{"title": "...", "details": "..."}}}}, {{{{"title": "...", "details": "..."}}}}]}}}}"""

#: Makes llama.cpp and LM Studio answer in exactly this shape
LIST_SHAPE = {
    "type": "json_schema",
    "json_schema": {
        "name": "tasks",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": MAX_TASKS,
                    "items": {
                        "type": "object",
                        "properties": {"title": {"type": "string"}, "details": {"type": "string"}},
                        "required": ["title", "details"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["tasks"],
            "additionalProperties": False,
        },
    },
}


# ------------------------------------------------------------------------- to the model


def task_text(job: Job, task: JobTask, *, again: str = "") -> tuple[str, str]:
    """Return the message for one task and its closing line.

    `again` says what went wrong before, when the task starts over with the files as they were.
    """
    number = job.number_of(task.id)
    parts = [f"Task {number} of {len(job.tasks)}: {task.title}\n{task.details}".strip()]
    goal = job.goal.strip()
    if len(goal) > _GOAL_CHARS:
        goal = goal[:_GOAL_CHARS].rsplit(None, 1)[0] + " ..."
    parts.append(f"It is one part of this job:\n{goal}")
    if done := [t for t in job.tasks[: number - 1] if t.status == "done"]:
        lines = [f"- {one_line(f'{t.title}: {t.result}'.rstrip(': '), 130)}" for t in done]
        parts.append("\n".join(["Done before:", *lines[-_FINISHED_SHOWN:]]))
    if again:
        parts.append(again)
    elif task.started_at:
        said = f" The last check said: {task.check.replace(_UNDO, '')}" if task.check else ""
        parts.append(f"A part of this task may be done already, so look first.{said}")
    closing = (
        f"Do only task {number} now, the others come later. "
        "When it is done, say in one sentence what you did."
    )
    return "\n\n".join(parts), closing


def check_text(job: Job, task: JobTask, for_user: str, for_model: str) -> tuple[str, str]:
    """Return the message after a try that was not good, and its closing line."""
    closing = (
        f"Do this now. It belongs to task {job.number_of(task.id)} of {len(job.tasks)}: {task.title}. "
        "Then say in one sentence what you did."
    )
    return f"{for_user}\n\n{for_model}".strip(), closing


_AGAIN_WORDS = 60


def again_text(tried: str, error: str) -> str:
    """What the model is told about the tries that did not work, after the files are back."""
    text = "Two tries did not work, so the files are as before this task again."
    if tried:
        text += f" Tried: {one_line(tried, 100)}"
    text += f" Error: {one_line(error, 160)}"
    words = f"{text} Do it in another way.".split()
    if len(words) > _AGAIN_WORDS:
        words = [*words[: _AGAIN_WORDS - 5], "...", "Do", "it", "another", "way."]
    return " ".join(words)


def one_line(text: str, length: int) -> str:
    """Put a text on one line, and end it at a word if it is too long."""
    text = " ".join(text.split())
    if len(text) <= length:
        return text
    return text[: length - 3].rsplit(" ", 1)[0].rstrip(",;:.") + "..."


# ----------------------------------------------------------------------- from the model

_CODE_BLOCK_RE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
_MARKS_RE = re.compile(r"^[\s#>*+-]+|\*\*|`", re.MULTILINE)


def first_sentence(answer: str) -> str:
    """Return the first sentence of an answer that says something, without Markdown."""
    plain = _MARKS_RE.sub("", _CODE_BLOCK_RE.sub("", answer))
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", plain) if s.strip()]
    telling = (s for s in sentences if len(s.split()) >= 3 and not s.endswith(":"))
    return one_line(next(telling, sentences[0] if sentences else ""), RESULT_CHARS)


def read_tasks(text: str) -> list[JobTask]:
    """Read the tasks from JSON, or else from the longest numbered list in the text.

    A task may end its title with "(after 2)": it waits for the second task of the list. Only earlier
    tasks count, so the list can never wait in a circle.
    """
    tasks = []
    ids: dict[int, str] = {}  # the place of a task in the model's list, and its id
    found = [*_from_json(text)] or _from_numbers(text)
    for number, (title, details) in enumerate(found, start=1):
        title, after = _take_after(_plain(title), set(ids), len(found))
        details = details.strip()
        if not after:
            first, _, below = details.partition("\n")
            first, after = _take_after(first, set(ids), len(found))
            details = f"{first}\n{below}".strip()
        title = " ".join(re.sub(r"^(?:(?:task|step) )?\d{1,2}[.):] ", "", _plain(title), flags=re.I).split())
        if len(title) > TITLE_CHARS:
            details = f"{title}\n{details}".strip()
        if title:
            depends_on = [ids[n] for n in after]
            task = JobTask(title=one_line(title, TITLE_CHARS), details=details[:DETAILS_CHARS], depends_on=depends_on)
            ids[number] = task.id
            tasks.append(task)
    return tasks


_ONE = r"(?:(?:tasks?|steps?)\s*)?#?\s*\d{1,2}"
_NUMBERS = rf"{_ONE}(?:\s*(?:,\s*(?:and\b|&)?|&|\band\b|\bto\b|\bthrough\b|[-\u2013])\s*{_ONE})*"
# "(after 2)", "[after tasks 1 and 3]", "(after 1, 2, and 3)", "(after #2)", "(needs 1-3)" or "(depends on: 1)" at the
# end of a line. Without brackets it needs a sign before it, as in ", after 2" or "- depends on 1", or the whole line
_AFTER_RE = re.compile(
    rf"(?:\s*[(\[]\s*(?:after|depends\s+on|needs|requires|waits\s+for)|(?:^\s*|\s*[,;:\u2013\u2014-]\s*)(?:after|depends\s+on))"
    rf"\s*:?\s*({_NUMBERS})(?:\s+(?:is|are)\s+(?:done|finished))?\s*[)\]]?\s*\.?\s*$",
    re.IGNORECASE,
)
_RANGE_RE = re.compile(r"(\d+)\D*?(?:[-\u2013]|\bto\b|\bthrough\b)\D*?(\d+)", re.IGNORECASE)


def waits_for(line: str) -> tuple[str, list[int]]:
    """Take "(after 1, 3)" off the end of a line. Return the line without it, and the numbers of the tasks."""
    found = _AFTER_RE.search(line)
    if found is None:
        return line, []
    single = _RANGE_RE.sub(lambda m: ", ".join(map(str, range(int(m[1]), int(m[2]) + 1))) or m[0], found[1])
    return line[: found.start()].rstrip(), [int(n) for n in re.findall(r"\d+", single)]


def _take_after(line: str, earlier: set[int], count: int) -> tuple[str, list[int]]:
    """Like `waits_for`, but only for numbers of earlier tasks. "Lock the account (after 5)" may be about tries."""
    rest, numbers = waits_for(line)
    known = [n for n in dict.fromkeys(numbers) if n in earlier]
    if known or (not rest and any(1 <= n <= count for n in numbers)):  # the whole line says it, for example of itself
        return rest, known
    return line, []


def _plain(text: str) -> str:
    return _MARKS_RE.sub("", text).strip().rstrip(".:")


def _from_json(text: str) -> Iterator[tuple[str, str]]:
    """Read every object with a title, so that a list which was cut off is not lost."""
    decoder = json.JSONDecoder()
    at = text.find("{")
    while at >= 0:
        try:
            value, end = decoder.raw_decode(text, at)
        except ValueError:
            end = at + 1
        else:
            inside = value.get("tasks")
            yield from _titles(inside if isinstance(inside, list) else [value])
        at = text.find("{", end)


def _titles(items: list[Any]) -> Iterator[tuple[str, str]]:
    for item in items:
        if isinstance(item, str):
            yield item, ""
        elif isinstance(item, dict) and isinstance(item.get("title"), str):
            details = item.get("details")
            yield item["title"], details if isinstance(details, str) else ""


_NUMBERED_RE = re.compile(r"(\s*)[#*>\s-]*(?:(?:Task|Step)\s+)?(\d{1,2})[.):](?:\*\*)?\s+(.+)", re.I)
_HEADING_RE = re.compile(r"#{1,6}\s|\*\*[^*]+\*\*:?$|\w[\w ]{0,40}:$")


def _from_numbers(text: str) -> list[tuple[str, str]]:
    """Read the longest numbered list. What is indented below a number belongs to it."""
    lists: list[list[list[str]]] = []
    indent, inside = 0, False
    for line in text.splitlines():
        found = _NUMBERED_RE.match(line)
        nested = found is not None and inside and len(found[1]) > indent
        if found and not nested and int(found[2]) == 1:
            lists.append([[found[3]]])
            indent, inside = len(found[1]), True
        elif found and not nested and lists and int(found[2]) == len(lists[-1]) + 1:
            lists[-1].append([found[3]])
            inside = True
        elif _HEADING_RE.match(line):
            inside = False  # the list is over, for example before "Risks:"
        elif inside:
            lists[-1][-1].append(line.strip())
    best = max(lists, key=len, default=[])
    return [_title_and_details(first, "\n".join(rest)) for first, *rest in best]


def _title_and_details(line: str, below: str) -> tuple[str, str]:
    """Split `**Save to a file**: in store.py, ...` into its two parts."""
    split = re.match(r"\*\*(.+?)\*\*[\s:.–-]*(.*)|(.{3,80}?)(?:: | - | – )(.+)", line)
    if split is None:
        return line, below
    title, rest = (split[1], split[2]) if split[1] else (split[3], split[4])
    return title, f"{rest}\n{below}"
