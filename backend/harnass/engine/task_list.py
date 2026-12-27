"""The tasks of a message as a short list. The model works through it, and the chat ticks it off.

The app makes the list itself, out of the user's own words. A small model forgets the third task of a
message, but not a numbered line that it reads before every step.
"""

from __future__ import annotations

import re

from harnass.engine.skill_router import _ACTIONS, _FIRST_ACTION_RE


TASKS_HEAD = "[TASKS]"
# What the model writes when a task is finished. The chat hides these lines
_HOW_TO_TICK = "After each finished task, write its number on a line of its own, like this: Done: 1"
# More tasks than this describe one big thing, and so does a text with more words
_MOST_TASKS, _MOST_WORDS, _MOST_LETTERS = 12, 120, 90
# Where the next task of a message can begin, if one of the words below follows
_NEXT_TASK_RE = re.compile(
    r"[\n.;,:!?]+(?:\s+|$)|\b(?:and then|then|and also|also|and|plus|afterwards|finally)\b", re.IGNORECASE
)
_LIST_ITEM_RE = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+(\S.*)$", re.MULTILINE)
_IN_ONE_LINE_RE = re.compile(r"(?:^|\s)\d[.)]\s+(.+?)(?=\s+\d[.)]\s|$)")
TASK_STARTS = _ACTIONS | frozenset(
    """analyse analyze check code debug describe design develop dockerize explain fill find host investigate look
    monitor order print program protect publish push rebase scrape secure send solve store save tell train tweak""".split()
)
_ONE_WORD_TASKS = frozenset("commit deploy push refactor release test".split())
# "... and fix it" is no task of its own
_SAYS_NOTHING_NEW_RE = re.compile(
    r"^[\s\d)*.-]*(?:(?:please|pls|just|also) )*(?:fix|update|change|solve|check|do|make|repair|correct|add|finish|tell|show|explain)"
    r"(?: (?:it|them|this|that|these|those|me|one|some|(?:the|my|this) (?:code|file|function|script|program)))?"
    r"(?: (?:please|now|too|again|for me|why|how|properly|right|work|what you (?:did|changed)))*$",
    re.IGNORECASE,
)
_ORDERS_IT_RE = re.compile(r"\b(?:fix|repair|correct|change|solve|update) (?:it|this|that|them)\b", re.IGNORECASE)
# "Tests, docs and a release" are three tasks, also without a word for what to do
_THING_TO_MAKE_RE = re.compile(
    r"^(?:some |an? |the |new )?(?:unit )?(?:tests?|docs?|documentation|readme|release|changelog|dockerfile)$", re.IGNORECASE
)


def split_tasks(text: str, glue: str = " ") -> list[str]:
    """Take a message apart into its tasks. What begins with no action says more about the task before."""
    tasks: list[str] = []
    for clause in (c.strip() for c in _NEXT_TASK_RE.split(text)):
        if not clause:
            continue
        found = _FIRST_ACTION_RE.match(clause.lower())
        begins = bool(found and found[1] in TASK_STARTS)
        if not tasks or (begins and not _SAYS_NOTHING_NEW_RE.match(clause)):
            tasks.append(clause)
        elif _THING_TO_MAKE_RE.match(clause):
            tasks.append(f"write {clause}")
        else:
            tasks[-1] += glue + clause
    return [task for task in tasks if len(task.split()) > 1 or task.lower() in _ONE_WORD_TASKS]


def tasks_of(message: str) -> list[str]:
    """Return the tasks of a message in the user's words, or nothing if it is a single one."""
    items = [m.strip() for m in _LIST_ITEM_RE.findall(message)] or [
        m.strip() for m in _IN_ONE_LINE_RE.findall(message)
    ]
    if len(items) < 2:
        if len(message.split()) > _MOST_WORDS:
            return []
        items = split_tasks(message, ", ")
        # What comes before the first order only tells what it is about, unless it holds a "fix it"
        first = _FIRST_ACTION_RE.match(items[0].lower()) if items else None
        orders = bool(first and first[1] in TASK_STARTS) or bool(_ORDERS_IT_RE.search(items[0] if items else ""))
        if len(items) > 1 and not orders:
            items = [f"{items[0]}: {items[1]}", *items[2:]]
    if not 2 <= len(items) <= _MOST_TASKS:
        return []
    return [_short(item) for item in items]


def _short(task: str) -> str:
    task = " ".join(task.split()).strip(" .,;")
    if len(task) > _MOST_LETTERS:
        task = task[:_MOST_LETTERS].rsplit(" ", 1)[0] + " ..."
    return task[:1].upper() + task[1:]


def for_model(tasks: list[str]) -> str:
    """Return the list as the model reads it, together with the message."""
    if not tasks:
        return ""
    lines = "\n".join(f"{number}. {task}" for number, task in enumerate(tasks, 1))
    return f"{TASKS_HEAD}\n{lines}\n{_HOW_TO_TICK}"
