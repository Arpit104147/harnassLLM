"""How much the model thinks for one message, and how long its answer may be. Worked out without asking a model.

Apart from how carefully the work is checked (engine/verification.py): that level is only one of the facts here.
The app only suggests an effort. It uses it only where the user picked Auto, or left the effort unset and allowed
the app to choose (`adaptive_reasoning`). An effort the user picked always counts as it is.
"""

from __future__ import annotations

from dataclasses import dataclass

AUTO = "auto"
# From least to most thinking. "none" and "off" mean the same
_SCALE = ("off", "none", "minimal", "low", "medium", "high", "xhigh", "max")
_START = {"question": "low", "small": "low", "normal": "medium", "big": "high"}  # by `verification.Size`
_ROOM = {"low": 1.0, "medium": 1.0, "high": 1.5}  # of the usual output budget
_MOST_TOKENS = 32_768
_SMALL_CONTEXT = 16_384
_SLOW, _VERY_SLOW = 10.0, 4.0  # tokens written per second on this computer
_FAILED = 2  # failed calls or repairs before the model may think more
_LOW_BUDGET = 0.5  # what is left to spend at a service, in its currency

_speeds: dict[str, float] = {}


def note_speed(model_id: str, tokens_per_second: float | None) -> None:
    """Keep how fast a model on this computer wrote its last answer."""
    if model_id and tokens_per_second and tokens_per_second > 0:
        _speeds[model_id] = tokens_per_second


def speed_of(model_id: str) -> float | None:
    return _speeds.get(model_id)


def _rank(level: str) -> int:
    return _SCALE.index(level) if level in _SCALE else _SCALE.index("medium")


def is_auto(stored: str | None, *, thinking_mode: bool = False, adaptive_unset: bool = False) -> bool:
    """Whether the app may choose the effort: the user picked Auto, or left it unset and allowed the app to choose."""
    clean = (stored or "").strip().lower()
    return clean == AUTO or (not clean and not thinking_mode and adaptive_unset)


@dataclass(frozen=True)
class Facts:
    """What the suggestion is made from. Unknown facts stay None."""

    task: str
    levels: tuple[str, ...] = ()  # the efforts this model knows, from least to most
    context_length: int | None = None
    write_speed: float | None = None  # measured on this computer
    errors: int = 0  # failed calls and repairs in this message
    checks: str = "balanced"  # the level of checks, `verification.Level`
    online: bool = False
    budget_left: float | None = None  # what may still be spent at the service, if there is a limit
    plain_server: bool = False  # a server that gets only what every OpenAI compatible server knows
    max_output_tokens: int = 3_072


@dataclass(frozen=True)
class Advice:
    size: str  # `verification.Size`
    wanted: str  # low, medium or high
    effort: str  # on the model's own scale. Empty: nothing is sent about thinking
    max_tokens: int
    why: str  # for the user, without a full stop
    suggested: str = ""  # a higher effort that is only suggested, not used by itself

    @property
    def note(self) -> str:
        """For the user, when a higher effort is suggested and not used."""
        if not self.suggested:
            return ""
        name = self.suggested.capitalize()
        return (
            f"{name} effort could help here, because {self.why}. It is not used by itself, because it costs more "
            f"with an online model. Pick {name} under Effort to use it."
        )


def _wanted(facts: Facts) -> tuple[str, str, str, str]:
    """The effort on the common scale, before the model's own scale: (size, effort, why, only suggested)."""
    from harnass.engine.verification import size_of  # not on import: it would import the tools too early

    size, why = size_of(facts.task)
    wanted = _START[size]
    if size not in ("question", "small"):
        if facts.errors >= _FAILED and wanted != "high":
            wanted, why = "high", f"{why}, and earlier tries failed"
        elif facts.checks in ("deep", "extreme") and wanted == "low":
            wanted = "medium"
    if facts.context_length is not None and facts.context_length < _SMALL_CONTEXT and wanted == "high":
        wanted, why = "medium", f"{why}, but the model has little room for thinking"
    if not facts.online and facts.write_speed:
        most = "low" if facts.write_speed < _VERY_SLOW else "medium" if facts.write_speed < _SLOW else "high"
        if _rank(wanted) > _rank(most):
            wanted, why = most, f"{why}, but the model writes slowly on this computer"
    suggested = ""
    if facts.online:
        if facts.budget_left is not None and facts.budget_left < _LOW_BUDGET:
            wanted, why = "low", f"{why}, but little is left of the budget"
        elif wanted == "high":  # never more cost at a service by itself
            wanted, suggested = "medium", "high"
    return size, wanted, why, suggested


def on_scale(wanted: str, levels: tuple[str, ...] | list[str]) -> str:
    """The model's own name for an effort, the nearest that is not more. Empty when it has no choice."""
    known = [level for level in levels if level != AUTO]
    if len(known) < 2:
        return ""
    if set(known) <= {"off", "on"}:
        return "off" if _rank(wanted) <= _rank("low") else "on"
    thinking = [level for level in known if level in _SCALE and _rank(level) > _rank("none")]
    if not thinking:
        return ""
    fits = [level for level in thinking if _rank(level) <= _rank(wanted)]
    return max(fits, key=_rank) if fits else min(thinking, key=_rank)


def advise(facts: Facts) -> Advice:
    """How much the model should think, and how long its answer may be. Simple requests always stay cheap."""
    size, wanted, why, suggested = _wanted(facts)
    effort = "" if facts.plain_server else on_scale(wanted, facts.levels)
    room = 1.0 if facts.online and facts.budget_left is not None and facts.budget_left < _LOW_BUDGET else _ROOM[wanted]
    max_tokens = min(int(facts.max_output_tokens * room), max(facts.max_output_tokens, _MOST_TOKENS))
    if suggested and not facts.plain_server:  # in the model's own words, and only where it makes a difference
        suggested = on_scale(suggested, facts.levels)
        suggested = suggested if suggested and suggested != effort else ""
    else:
        suggested = ""
    return Advice(size=str(size), wanted=wanted, effort=effort, max_tokens=max_tokens, why=why, suggested=suggested)


