"""Solve: what is given, two ways to work it out, and the app does all arithmetic and compares.

A third way is asked when two differ. No number of the result is written by a model.
"""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING

from harnass.engine import research_checks as checks
from harnass.engine import research_files
from harnass.engine import research_texts as texts
from harnass.engine.calculator import CalcError, calculate
from harnass.engine.research import CITE_RE, Given, Part, Problem, Research

if TYPE_CHECKING:
    from harnass.engine.research_runner import ResearchRunner

_NUMBER = re.compile(r"(?<![a-z\d.])\d+(?:\.\d*)?(?:e[+-]?\d+)?", re.IGNORECASE)
# Numbers that turn one unit into another, halve, square and the like
_PLAIN = {0, 0.5, 1, 2, 3, 4, 5, 6, 10, 12, 24, 60, 100, 180, 360, 1000, 3600}
_SPARE_WAYS = ("Directly from what is given.", "Another way, as a check.", "Step by step from the start.")


async def solve(run: ResearchRunner) -> None:
    """Do what is left of a problem."""
    research = run.research
    if research.problem is None:
        await run._ask_question()
        run._doing("Reading the problem")
        research.problem, needs = await _read_problem(run)
        research.parts = [Part(question=q, kind="known") for q in needs]
        run._changed()
    research.status = "running"
    for part in [p for p in research.parts if p.kind == "known" and not p.finished]:
        run._check()
        await _look_up(run, part)
        run._changed()
    if not any(p.kind == "way" for p in research.parts):
        await _add_ways(run, 2)
    await _work_out(run)
    ways = [p for p in research.parts if p.kind == "way"]
    if len(ways) < 3 and _agreed(research) is None:
        await _add_ways(run, 1)
        await _work_out(run)


def result(research: Research) -> str:
    """Return the result, with what the app found about it."""
    ways = [p for p in research.parts if p.kind == "way"]
    done = [p for p in ways if p.status == "done"]
    if not done:
        return "**Not solved.** No way could be worked out."
    unit = research.problem.unit if research.problem else ""
    agreed = _agreed(research)
    if agreed:
        first, second = agreed
        said = f"**Result: {_with_unit(first.result, unit)}**\n\n"
        if _calculations(first) == _calculations(second) != []:
            said += "Two ways were asked for, but both did the same calculation."
        elif len(done) > 2:
            said += f"Two of {len(done)} ways give this result."
        else:
            said += "Two ways give the same result."
        used = [first, second]
    elif len(done) == 1:
        said = (
            f"**Result: {_with_unit(done[0].result, unit)}**\n\n"
            "Only one way could be worked out, so nothing confirms it."
        )
        used = done
    else:
        listed = "; ".join(f"way {ways.index(p) + 1}: {_with_unit(p.result, unit)}" for p in done)
        return f"**Not settled.** The ways give different results ({listed})."
    if assumed := list(dict.fromkeys(n for p in used for n in p.assumed)):
        said += f" It uses numbers that are not in the question and not from a page: {', '.join(assumed)} (not checked)."
    if all(_value(p.result) is None for p in used):
        said += " Nothing was calculated, so this rests on the model alone (not checked)."
    return said


# --------------------------------------------------------------------------------- steps


async def _read_problem(run: ResearchRunner) -> tuple[Problem, list[str]]:
    question = run.research.question
    written = await run._ask(texts.PROBLEM.format(question=question), texts.PROBLEM_SHAPE, 500)
    known = checks.numbers(question)
    given = []
    for item in texts.read_value(written, "given") or []:
        if isinstance(item, dict):
            name, value, unit = (str(item.get(k) or "").strip() for k in ("name", "value", "unit"))
            # A number that the problem does not hold is made up
            if checks.numbers(value) and checks.numbers(value) <= known:
                given.append(Given(name=name[:80], value=value[:40], unit=unit[:20]))
    wanted, unit = (str(texts.read_value(written, k) or "").strip() for k in ("wanted", "unit"))
    needs = [checks.tidy(q)[:200] for q in texts.read_list(written, "needs")[:2]]
    needs = [q for q in needs if q and checks.numbers(q) <= known]
    return Problem(given=given, wanted=wanted[:120], unit=unit[:20]), needs


async def _look_up(run: ResearchRunner, part: Part) -> None:
    """Find a constant or formula like a part of a research. Without the web it is marked."""
    if run.research.files:
        if await research_files.look(run, part):
            return
        if run.research.web == "never":
            part.why, part.status = "Not in your files", "not_found"
            return
    part.way = "web" if run.research.web != "never" and not run._offline else "knows"
    if part.way == "web":
        part.why = "Not in the question"
        await run._from_the_web(part)
    if part.way == "knows" or part.status == "not_found":
        part.way, part.why = "knows", part.why or "Not in the question"
        await run._from_the_model(part, "")


async def _add_ways(run: ResearchRunner, count: int) -> None:
    research = run.research
    run._doing("Looking for ways to solve it" if count > 1 else "The ways differ, trying a third one")
    before = [p.question for p in research.parts if p.kind == "way"]
    other = "Not like these:\n" + "".join(f"- {w}\n" for w in before) if before else ""
    prompt = texts.WAYS.format(
        count="two different ways" if count > 1 else "one more way", other=other, question=research.question
    )
    written = await run._ask(prompt, texts.ways_shape(count), 200, temperature=0.4)
    ways = [" ".join(CITE_RE.sub("", w).split())[:200] for w in texts.read_list(written, "ways")]
    # Figures of its own do not belong in a heading, "two" in words may stay
    ways = [w for w in dict.fromkeys(ways) if w and _floats(w) <= _floats(research.question) | _PLAIN]
    ways = [w for w in ways if w not in before][:count]
    for spare in _SPARE_WAYS:
        if len(ways) < count and spare not in before and spare not in ways:
            ways.append(spare)
    research.parts += [Part(question=w, kind="way") for w in ways]
    run._changed()


async def _work_out(run: ResearchRunner) -> None:
    for part in run.research.parts:
        if part.kind == "way" and not part.finished:
            run._check()
            run._step(part, "writing", "working it out")
            await _one_way(run, part)
            run._changed()


async def _one_way(run: ResearchRunner, part: Part) -> None:
    research = run.research
    problem = research.problem or Problem()
    found = [f for p in research.parts if p.kind == "known" for f in p.facts]
    told = [f.text for f in found] + [
        p.text for p in research.parts if p.kind == "known" and p.way == "knows" and p.text
    ]
    known = "\nLooked up:\n" + "".join(f"- {t}\n" for t in told) if told else ""
    prompt = texts.WORK.format(
        question=research.question, known=known, wanted=f"{problem.wanted} {problem.unit}".strip(), way=part.question
    )
    again = ""
    for attempt in range(2):
        written = await run._ask(prompt + again, texts.WORK_SHAPE, 700, temperature=0.1 + 0.3 * attempt)
        steps = texts.read_value(written, "steps")
        steps = [s for s in steps if isinstance(s, dict)][:6] if isinstance(steps, list) else []
        lines, values, failed = _calculated(steps)
        if failed is None:
            break
        again = "\n\n" + texts.CALC_AGAIN.format(calc=failed[0][:100], why=failed[1])
    else:
        part.status = "not_found"
        return
    answer = " ".join(CITE_RE.sub("", texts.read_text(written, "answer")).split())[:200]
    part.result = _shown(list(values.values())[-1]) if values else answer
    if not part.result:
        part.status = "not_found"
        return
    part.text, part.assumed = _as_text(research.question, lines, values, found)
    part.status = "done"


def _calculated(
    steps: list[dict[str, object]],
) -> tuple[list[tuple[str, str, str]], dict[str, float], tuple[str, str] | None]:
    """Work the steps out. Returns `(say, calc, name)` of each, the values, and what could not be read."""
    lines, values = [], {}
    for number, step in enumerate(steps, 1):
        say = " ".join(CITE_RE.sub("", str(step.get("say") or "")).split())[:200]
        calc = str(step.get("calc") or "").strip().removesuffix("=").strip()
        name = f"s{number}"
        if calc:
            try:
                values[name] = calculate(calc, values)
            except CalcError as why:
                return lines, values, (calc, str(why))
        lines.append((say, calc, name))
    return lines, values, None


def _as_text(
    question: str, lines: list[tuple[str, str, str]], values: dict[str, float], facts: list
) -> tuple[str, list[str]]:
    """Return the steps as a numbered list, and the numbers in them that nothing gives."""
    given = _floats(question)
    from_pages = {n: f.source for f in facts for n in _floats(f"{f.text} {f.quote}")}
    assumed: list[str] = []
    listed = []
    for number, (say, calc, name) in enumerate(lines, 1):
        marks = []
        for found in _NUMBER.findall(calc):
            n = float(found)
            if n in from_pages and n not in given:
                marks.append(f"[{from_pages[n]}]")
            elif n not in given and n not in _PLAIN:
                assumed.append(found)
        # A number in the sentence that the app does not know is not shown
        if not _floats(say) <= given | set(from_pages) | _PLAIN | {float(_shown(v)) for v in values.values()}:
            say = ""
        if calc:
            filled = re.sub(r"\bs\d\b", lambda m: _shown(values.get(m[0], 0)), calc).replace("`", "")
            say = f"{say} `{filled}` = **{_shown(values[name])}**".strip()
        if say:
            listed.append(f"{number}. {say} {''.join(dict.fromkeys(marks))}".rstrip())
    return "\n".join(listed), list(dict.fromkeys(assumed))


# --------------------------------------------------------------------------------- comparing


def _agreed(research: Research) -> tuple[Part, Part] | None:
    """Return the first two ways that give the same result."""
    done = [p for p in research.parts if p.kind == "way" and p.status == "done"]
    for at, one in enumerate(done):
        for other in done[at + 1 :]:
            a, b = _value(one.result), _value(other.result)
            if a is not None and b is not None:
                same = math.isclose(a, b, rel_tol=0.01, abs_tol=1e-9)
            else:
                same = a is b is None and checks.agree(one.result, one.result, other.result, research.question)
            if same:
                return one, other
    return None


def _calculations(part: Part) -> list[str]:
    return [c.replace(" ", "") for c in re.findall(r"`([^`]*)`", part.text)]


def _value(result: str) -> float | None:
    try:
        return float(result)
    except ValueError:
        return None


def _floats(text: str) -> set[float]:
    return {v for n in checks.numbers(text) if (v := _value(n.rstrip("%"))) is not None}


def _shown(value: float) -> str:
    return f"{value:.10g}" if value == int(value) and abs(value) < 1e12 else f"{value:.6g}"


def _with_unit(result: str, unit: str) -> str:
    return f"{result} {unit}".strip() if _value(result) is not None else result
