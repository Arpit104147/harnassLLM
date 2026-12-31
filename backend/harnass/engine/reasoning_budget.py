"""How much the model thinks for one message, and how long its answer may be. Worked out without asking a model.

Apart from how carefully the work is checked (engine/verification.py): that level is only one of the facts here.
The app only suggests an effort. It uses it only where the user picked Auto, or left the effort unset and allowed
the app to choose (`adaptive_reasoning`). An effort the user picked always counts as it is.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from harnass.models import ChatMessage

AUTO = "auto"
# From least to most thinking. "none" and "off" mean the same
_SCALE = ("off", "none", "minimal", "low", "medium", "high", "xhigh", "max")
_START = {"question": "low", "small": "low", "normal": "medium", "big": "high"}  # by `verification.Size`
_ROOM = {"low": 1.0, "medium": 1.0, "high": 1.5}  # of the usual output budget
_MOST_TOKENS = 32_768
_SMALL_CONTEXT = 16_384
_SLOW, _VERY_SLOW = 10.0, 4.0  # tokens written per second on this computer
_FAILED = 2  # failed calls or repairs before the model may think more
_LOW_BUDGET = 0.5  # what is left to spend at a service, in its currency, where the whole limit is not known
_LOW_SHARE = 0.25  # of the limit
_MOST_CHATS = 200
# "continue", "yes, do it", "go on with the next phase": how big that is, the message before says
_GO_ON_RE = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|yes|yep|yeah|sure|alright|please|now|and|then)\b\W*)*"
    r"(?:(?:continue|go on|go ahead|keep going|carry on|proceed|resume|do it|do that|finish it|try (?:it )?again|once more)\b.{0,60}"
    r"|next(?: (?:one|step|task|phase|part|point))?\W*)?$",
    re.IGNORECASE,
)

_speeds: dict[str, float] = {}


def note_speed(model_id: str, tokens_per_second: float | None) -> None:
    """Keep how fast a model on this computer wrote its last answer."""
    if model_id and tokens_per_second and tokens_per_second > 0:
        _speeds[model_id] = tokens_per_second


def speed_of(model_id: str) -> float | None:
    return _speeds.get(model_id)


def goes_on(message: str) -> bool:
    """Whether a message only says that the work before it goes on."""
    return bool(message.strip()) and _GO_ON_RE.match(message.strip()) is not None


def asked_before(messages: Sequence[ChatMessage]) -> str:
    """The last work the user asked for, before messages such as "continue" and questions in between."""
    from harnass.engine.verification import Size, size_of  # not on import: it would import the tools too early

    asked = (m.content for m in reversed(messages) if m.role == "user" and not m.name)
    return next((text for text in asked if not goes_on(text) and size_of(text)[0] != Size.QUESTION), "")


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
    before: str = ""  # what the user asked for before a message such as "continue"
    errors: int = 0  # failed calls and repairs, also in the messages that this one goes on with
    checks: str = "balanced"  # the level of checks, `verification.Level`
    online: bool = False
    budget_left: float | None = None  # what may still be spent at the service, if there is a limit
    budget: float | None = None  # that limit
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
    raised: bool = False  # earlier tries failed
    low_budget: bool = False

    @property
    def note(self) -> str:
        """Why this effort is suggested, for the user. Of a higher one, also why the app does not use it by itself."""
        if not self.suggested:
            return f"Suggested, because {self.why}." if self.effort else ""
        name = self.suggested.capitalize()
        return (
            f"{name} effort could help here, because {self.why}. It is not used by itself, because it costs more "
            f"with an online model. Pick {name} under Effort to use it."
        )


@dataclass
class _Wish:
    """The effort on the common scale, before the model's own scale."""

    size: str
    wanted: str
    why: str
    suggested: str = ""
    raised: bool = False
    slow: bool = False  # lowered, because the model writes slowly
    low_budget: bool = False


def _size(facts: Facts) -> tuple[str, str]:
    from harnass.engine.verification import size_of  # not on import: it would import the tools too early

    size, why = size_of(facts.task)
    if not goes_on(facts.task) or size == "big":
        return size, why
    if facts.before.strip():
        size, why = size_of(facts.before)
        return size, f"it goes on with work, and {why}"
    return "normal", "it goes on with work"


def _wanted(facts: Facts) -> _Wish:
    size, why = _size(facts)
    wanted, raised, slow, low_budget = _START[size], False, False, False
    if facts.errors >= _FAILED and wanted != "high":
        wanted, why, raised = "high" if wanted == "medium" else "medium", f"{why}, and earlier tries failed", True
    elif size not in ("question", "small") and facts.checks in ("deep", "extreme") and wanted == "low":
        wanted = "medium"
    if facts.context_length is not None and facts.context_length < _SMALL_CONTEXT and wanted == "high":
        wanted, why = "medium", f"{why}, but the model has little room for thinking"
    if not facts.online and facts.write_speed:
        most = "low" if facts.write_speed < _VERY_SLOW else "medium" if facts.write_speed < _SLOW else "high"
        if _rank(wanted) > _rank(most):
            wanted, why, slow = most, f"{why}, but the model writes slowly on this computer", True
    suggested = ""
    if facts.online:
        if facts.budget_left is not None and facts.budget_left < (_LOW_SHARE * facts.budget if facts.budget else _LOW_BUDGET):
            wanted, why, low_budget = "low", f"{why}, but little is left of the budget", True
        elif wanted == "high":  # never more cost at a service by itself
            wanted, suggested = "medium", "high"
    return _Wish(size, wanted, why, suggested, raised, slow, low_budget)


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
    wish = _wanted(facts)
    wanted, suggested = wish.wanted, wish.suggested
    # Where thinking is only on or off, less of it because of a slow computer means none
    known = "low" if wish.slow and set(facts.levels) - {AUTO} <= {"off", "on"} else wanted
    effort = "" if facts.plain_server else on_scale(known, facts.levels)
    room = 1.0 if wish.low_budget else _ROOM[wanted]
    max_tokens = min(int(facts.max_output_tokens * room), max(facts.max_output_tokens, _MOST_TOKENS))
    if suggested and not facts.plain_server:  # in the model's own words, and only where it makes a difference
        suggested = on_scale(suggested, facts.levels)
        suggested = suggested if suggested and suggested != effort else ""
    else:
        suggested = ""
    return Advice(
        size=str(wish.size), wanted=wanted, effort=effort, max_tokens=max_tokens, why=wish.why, suggested=suggested,
        raised=wish.raised, low_budget=wish.low_budget,
    )  # fmt: skip


# ---------------------------------------------------------------------- from message to message


@dataclass
class _Chat:
    """What Auto picked for the last message of a chat, and how that went."""

    model: str = ""
    advice: Advice | None = None
    failed: int = 0
    repair: str = ""  # the task that is repaired
    spent_before: float = 0.0  # what the chat had cost when that repair began


@dataclass
class _Chats:
    known: dict[str, _Chat] = field(default_factory=dict)

    def of(self, chat: str) -> _Chat:
        found = self.known.pop(chat, None) or _Chat()
        self.known[chat] = found  # the newest last
        while len(self.known) > _MOST_CHATS:
            self.known.pop(next(iter(self.known)))
        return found


_chats = _Chats()


def failed_before(chat: str) -> int:
    """How much failed in the messages that a message such as "continue" goes on with."""
    return _chats.of(chat).failed


def note_failures(chat: str, failed: int) -> None:
    _chats.of(chat).failed = failed


def spent_on_repair(chat: str, task: str, spent: float) -> float:
    """What the repair of this task has cost so far, when the chat has cost `spent` in all."""
    kept = _chats.of(chat)
    if kept.repair != task:
        kept.repair, kept.spent_before = task, spent
    return max(0.0, spent - kept.spent_before)


def stay_with(chat: str, model: str, advice: Advice) -> Advice:
    """What Auto uses for the whole of a message.

    It is what the message before had, unless the work became bigger or smaller, or little is left of the budget. For
    many models on this computer, another effort means that they read the whole chat again.
    """
    kept = _chats.of(chat)
    last = kept.advice if kept.model == model else None
    if last and not advice.low_budget and (last.size, last.raised, last.low_budget) == (advice.size, advice.raised, False):
        advice = replace(last, why=advice.why if advice.wanted == last.wanted else last.why)
    kept.model, kept.advice = model, advice
    return advice


