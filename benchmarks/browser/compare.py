"""Compares what the app's tool said with one engine and with the full Chrome, by rule and not by feeling.

A step is "same" when its text and its proof are the same after what must differ is taken out: ports, times, and for an
engine that lays nothing out also places and sizes. It is "no" when it failed where Chrome did it. Everything else is
"different", and the worst kind of that is a step that reports success and did nothing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from benchmarks.browser.steps import PAGES, TOPICS
from harnass.engine.tool_schemas import BROWSER_ACTIONS

YARDSTICK = "full"
AGAIN = "full again"

_ALWAYS = (
    (re.compile(r"https?://(?:127\.0\.0\.1|localhost|\[::1\]):\d+"), "http://HERE"),
    (re.compile(r"(?:127\.0\.0\.1|localhost|\[::1\]):\d+"), "HERE"),
    (re.compile(r"\bport=\d+"), "port=N"),
    (re.compile(r"after \d+ ms"), "after N ms"),
    (re.compile(r"\?[vt]=[\w.]+"), ""),  # what a dev server puts behind an address
)
_SIZES = (
    (re.compile(r"View \d+x\d+, scrolled to -?\d+,-?\d+ of \d+x\d+\."), "View."),
    (re.compile(r"view \d+x\d+, scrolled to -?\d+,-?\d+"), "view"),
    (re.compile(r" at -?\d+,-?\d+(?: -?\d+x-?\d+)?"), ""),
    (re.compile(r"Now at -?\d+,-?\d+ of a page \d+ high\."), "Scrolled."),
    (re.compile(r"\b\d+(?:\.\d+)?x\d+(?:\.\d+)?\b"), "SIZE"),
    (re.compile(r" \(covered by [^)]*\)"), ""),
    (re.compile(r"\b\d+(?:\.\d+)?px\b"), "Npx"),
)


def plain(action: str, text: str, *, sizes: bool) -> str:
    """The text without what must differ from run to run, or from engine to engine."""
    if action == "measure":
        return _measured(text)
    for what, instead in (*_ALWAYS, *(_SIZES if sizes else ())):
        text = what.sub(instead, text)
    return "\n".join(line.rstrip() for line in text.strip().splitlines())


def _measured(text: str) -> str:
    """Of a measurement only what it says about the page. The numbers belong to the machine, see questions b and f."""
    drew = re.search(r"Rendering: (software|graphics card|unknown)", text)
    frames = re.search(r"(\d+) frames, |drew (\d+) frames", text)
    count = int(next((group for group in frames.groups() if group), 0)) if frames else 0
    gl = re.search(r"^WebGL: .*$", text, re.M)
    return f"{drew[0] if drew else text[:200]}; frames: {'many' if count >= 10 else 'few or none'}; {gl[0] if gl else 'no WebGL'}"


def verdict(done: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """One step against the same step in the full Chrome."""
    found: dict[str, Any] = {"verdict": "same"}
    if base["ok"] and not done["ok"]:
        return {"verdict": "no"}
    proven, needed = done.get("proof"), base.get("proof")
    if done["ok"] != base["ok"] or (needed is True and proven is not True):
        found["verdict"] = "different"
        found["wrong_without_an_error"] = bool(done["ok"] and needed is True)
        return found
    if plain(done["action"], done["text"], sizes=False) == plain(base["action"], base["text"], sizes=False):
        return found
    if plain(done["action"], done["text"], sizes=True) == plain(base["action"], base["text"], sizes=True):
        found["sizes_differ"] = True
        return found
    found["verdict"] = "different"
    return found


def _why_not(step: dict[str, Any]) -> str:
    return str(step["proof"] if step.get("proof", True) is not True else step["text"]).replace("\n", " ")[:300]


def together(verdicts: Iterable[str]) -> str:
    """One word for several steps: same only if all are, no only if none worked."""
    kinds = set(verdicts)
    return "not tried" if not kinds else kinds.pop() if len(kinds) == 1 else "different"


def compare(runs: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """All runs against the first run of the full Chrome: step by step, for each action, and where the yardstick itself wavers."""
    base = {(step["page"], step["number"]): step for step in runs.get(YARDSTICK, [])}
    if not base:
        return {"error": "the full Chrome did not run, so there is nothing to compare with"}
    unsteady = {
        place for step in runs.get(AGAIN, []) if (place := (step["page"], step["number"])) in base and verdict(step, base[place])["verdict"] != "same"
    }
    useless = {place for place, step in base.items() if not PAGES[place[0]].steps[place[1]].as_expected(step)}
    found: dict[str, Any] = {
        # Where Chrome itself did not do what the step is made for, the page, the step or the machine is wrong. Nothing follows from it
        "yardstick_failed": [
            f"{page} {number} {step['action']}: {_why_not(step)}" for (page, number), step in base.items() if (page, number) in useless
        ],
        "unsteady": [f"{page} {number} {base[page, number]['action']}" for page, number in sorted(unsteady)],
        "actions": {action: {} for action in BROWSER_ACTIONS},
        "counts": {action: {} for action in BROWSER_ACTIONS},
        "other_sizes": {action: [] for action in BROWSER_ACTIONS},  # the runs in which only places and sizes were others
        "steps": {},
    }  # fmt: skip
    for run, steps in runs.items():
        if run == YARDSTICK:
            continue
        judged = found["steps"][run] = []
        for step in steps:
            place = step["page"], step["number"]
            if place in base:
                judged.append({"page": place[0], "number": place[1], "action": step["action"], "steady": place not in unsteady | useless, **verdict(step, base[place])})
        reached = {(step["page"], step["number"]) for step in steps}
        begun = {step["page"] for step in steps}  # a page without any step was left out, which says nothing about the engine
        for (page, number), step in base.items():  # one that broke off did not do the rest of its steps
            if page in begun and (page, number) not in reached:
                judged.append({"page": page, "number": number, "action": step["action"], "steady": (page, number) not in useless, "verdict": "no", "not_reached": True})
        for action in BROWSER_ACTIONS:
            mine = [step for step in judged if step["action"] == action and step["steady"]]
            words = [step["verdict"] for step in mine]
            if any(step.get("sizes_differ") for step in mine):
                found["other_sizes"][action].append(run)
            found["actions"][action][run] = together(words)
            found["counts"][action][run] = f"{words.count('same')} of {len(words)}"
    return found


def judge(compared: dict[str, Any], run: str = "lightpanda") -> dict[str, Any]:
    """The condition of step 0.2: text, forms, links, console and requests are the same as in Chromium on all pages where
    Lightpanda claims to support them. One step that differs is enough for a no."""
    judged = compared.get("steps", {}).get(run)
    if not judged:
        return {"go_on": None, "why": f"{run} was not tried here"}
    about = {(name, number): step.about for name, page in PAGES.items() if page.claimed for number, step in enumerate(page.steps)}
    topics: dict[str, Any] = {}
    for topic in TOPICS:
        mine = [step for step in judged if about.get((step["page"], step["number"])) == topic and step["steady"]]
        pages = {name: together(step["verdict"] for step in mine if step["page"] == name) for name in dict.fromkeys(step["page"] for step in mine)}
        bad = [f"{step['page']} {step['number']} {step['action']}: {step['verdict']}" for step in mine if step["verdict"] != "same"]
        topics[topic] = {"same": bool(mine) and not bad, "steps": f"{len(mine) - len(bad)} of {len(mine)}", "pages": pages, "not_the_same": bad}
    missing = sorted({name for name, page in PAGES.items() if page.claimed} - {step["page"] for step in judged})
    failed = [topic for topic, facts in topics.items() if facts["not_the_same"]]
    # A step that Chrome itself did not do, or not twice in the same way, decides nothing. So without a no there is no yes either
    open_ones = [f"{step['page']} {step['number']} {step['action']}" for step in judged if not step["steady"] and about.get((step["page"], step["number"]))]
    reasons = [
        *([f"not the same: {', '.join(failed)}"] if failed else []),
        *([f"not tried: {', '.join(missing)}"] if missing else []),
        *([f"Chrome itself was no yardstick for: {', '.join(open_ones)}"] if open_ones else []),
    ]
    return {
        "go_on": False if failed else None if reasons else True,
        "why": "; ".join(reasons) or "all five are the same on every page that Lightpanda claims",
        "topics": topics,
        "wrong_without_an_error": [f"{step['page']} {step['number']} {step['action']}" for step in judged if step.get("wrong_without_an_error")],
    }
