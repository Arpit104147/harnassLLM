"""Keeps the answers of the trial. Each is saved at once, and no check can stop or hold up the others."""

from __future__ import annotations

import asyncio
import json
import os
import time
import traceback
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

#: Between these two lines of the log stands the whole result, for the case that the file cannot be fetched
BEGIN, END = "=====ENGINE-TRIAL-RESULT-BEGIN=====", "=====ENGINE-TRIAL-RESULT-END====="
FILE = "results.json"


class Book:
    def __init__(self, folder: Path, *, minutes: float) -> None:
        self.folder = folder
        self.end = time.monotonic() + minutes * 60
        self.said: dict[str, Any] = {"trial": 1, "answers": {}, "trouble": []}
        folder.mkdir(parents=True, exist_ok=True)

    def save(self) -> None:
        """Write everything down. First beside the old file, so that a trial that is ended hard leaves a whole one."""
        place = self.folder / FILE
        beside = place.with_suffix(".new")
        beside.write_text(json.dumps(self.said, indent=1, ensure_ascii=True, default=str), "utf-8")
        os.replace(beside, place)

    def put(self, place: str, answer: Any) -> None:
        """Keep an answer under a name such as `b.full`."""
        shelf = self.said["answers"]
        *way, last = place.split(".")
        for name in way:
            shelf = shelf.setdefault(name, {})
        shelf[last] = answer
        self.save()

    async def ask(self, place: str, work: Callable[[], Awaitable[Any]], seconds: float) -> Any:
        """Answer one question within its time. Whatever goes wrong becomes the answer, with its text."""
        if time.monotonic() > self.end:
            self.put(place, {"error": "left out: the time of the whole trial was up"})
            self.said["trouble"].append(f"{place}: left out, the time was up")
            return None
        began = time.monotonic()
        answer: Any = None
        try:
            answer = await asyncio.wait_for(work(), min(seconds, max(5.0, self.end - time.monotonic() + 60)))
            kept, how = answer, "done"
        except TimeoutError:
            kept = {"error": f"not finished after {time.monotonic() - began:.0f} s"}
            how = kept["error"]
        except Exception as exc:  # a mistake of the trial itself is an answer too, and the rest goes on
            where = traceback.format_exc().strip().splitlines()[-9:]
            kept = {"error": f"{type(exc).__name__}: {exc}"[:2000], "where": where}
            how = f"{type(exc).__name__}: {str(exc)[:300]}"
        took = time.monotonic() - began
        if how != "done":
            self.said["trouble"].append(f"{place}: {how}")
        if kept is not None:
            self.put(place, kept)
        self.say(f"{place}: {how} ({took:.1f} s)")
        return answer

    @staticmethod
    def say(text: str) -> None:
        print(f"{time.strftime('%H:%M:%S')} {text}", flush=True)


def block(said: dict[str, Any]) -> str:
    """The result as lines for a log. On GitHub, lines of a log can be commands, so these are switched off meanwhile."""
    quiet = os.environ.get("GITHUB_ACTIONS") == "true"
    word = f"trial-{os.urandom(8).hex()}"
    text = "\n".join([BEGIN, json.dumps(_short(said), indent=1, ensure_ascii=True, default=str), END])
    return f"::stop-commands::{word}\n{text}\n::{word}::" if quiet else text


SAME = "(the same text as in the full Chrome)"


def _short(said: dict[str, Any]) -> dict[str, Any]:
    """The same result without the texts that are in it several times, because a log is easier to fetch when it is short."""
    runs = said.get("answers", {}).get("a", {}).get("runs", {})
    base = {(step["page"], step["number"]): step["text"] for step in runs.get("full", {}).get("steps", [])}
    shorter = {
        run: facts | {"steps": [step | {"text": SAME} if run != "full" and step["text"] == base.get((step["page"], step["number"])) else step for step in facts["steps"]]}
        for run, facts in runs.items()
    }  # fmt: skip
    return said | {"answers": said["answers"] | {"a": said["answers"]["a"] | {"runs": shorter}}} if runs else said


def from_log(text: str) -> dict[str, Any]:
    """Read the result back out of a log, also one of GitHub, which puts the time in front of each line."""
    lines = text.splitlines()
    first = next(i for i, line in enumerate(lines) if line.rstrip().endswith(BEGIN))
    last = next(i for i, line in enumerate(lines) if i > first and line.rstrip().endswith(END))
    before = len(lines[first].rstrip()) - len(BEGIN)
    said = json.loads("\n".join(line[before:] for line in lines[first + 1 : last]))
    runs = said.get("answers", {}).get("a", {}).get("runs", {})
    base = {(step["page"], step["number"]): step["text"] for step in runs.get("full", {}).get("steps", [])}
    for facts in runs.values():
        for step in facts["steps"]:
            if step["text"] == SAME:
                step["text"] = base[step["page"], step["number"]]
    return said
