"""How carefully the app checks finished work: four levels, apart from how long the model thinks.

Each level is a set of knobs that the app already has. Balanced keeps the settings as they are, so nothing changes for
somebody who never picks a level. The app can recommend a level without asking a model, but it never raises the cost
at a service by itself: there a higher level is only suggested.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from harnass.config import HarnessConfig
from harnass.engine.job import MAX_TRIES


class Level(StrEnum):
    FAST = "fast"  # syntax and build checks, the tests that fit, no review
    BALANCED = "balanced"  # tests, the rules of the task, a review of what passed, a few repairs
    DEEP = "deep"  # also tests that try to break it, the page in a browser, a review of the structure, speed
    EXTREME = "extreme"  # several reviews and repairs, many edge cases, tests with generated inputs


AUTO = "auto"
_ORDER = tuple(Level)


def rank(level: Level) -> int:
    return _ORDER.index(level)


@dataclass(frozen=True)
class Knobs:
    """What one level turns on and off. None keeps what the user has set."""

    run_tests: bool | None  # `test_after_answer`
    review: bool | None  # `second_look`
    review_rounds: int  # looks over a task that passed
    repair_tries: int  # tries of one task of a long job, see `job.MAX_TRIES`
    rule_check: bool | None
    page_check: bool | None  # a browser, where a page was built and the user allows it
    structure_review: bool | None  # `code_craft_review`
    edge_case_tests: bool  # ask for tests that try to break the work
    generated_inputs: bool  # ask for tests with many generated inputs
    measure_speed: bool  # ask to measure where speed matters
    browser_evidence: bool | None  # what the browser found counts as a check, where a page or dev server is there
    extra_calls: int  # most questions to the model beside the work, for one task. -1: no limit of its own
    repair_minutes: int  # 0: no limit
    repair_tokens: int  # 0: no limit


KNOBS: dict[Level, Knobs] = {
    Level.FAST: Knobs(
        run_tests=None, review=False, review_rounds=0, repair_tries=2, rule_check=False, page_check=False,
        structure_review=False, edge_case_tests=False, generated_inputs=False, measure_speed=False, browser_evidence=False,
        extra_calls=0, repair_minutes=10, repair_tokens=0,
    ),
    Level.BALANCED: Knobs(
        run_tests=None, review=None, review_rounds=1, repair_tries=MAX_TRIES, rule_check=None, page_check=None,
        structure_review=None, edge_case_tests=False, generated_inputs=False, measure_speed=False, browser_evidence=None,
        extra_calls=-1, repair_minutes=0, repair_tokens=0,
    ),
    Level.DEEP: Knobs(
        run_tests=True, review=True, review_rounds=1, repair_tries=MAX_TRIES, rule_check=True, page_check=None,
        structure_review=True, edge_case_tests=True, generated_inputs=False, measure_speed=True, browser_evidence=True,
        extra_calls=6, repair_minutes=0, repair_tokens=0,
    ),
    Level.EXTREME: Knobs(
        run_tests=True, review=True, review_rounds=3, repair_tries=5, rule_check=True, page_check=None,
        structure_review=True, edge_case_tests=True, generated_inputs=True, measure_speed=True, browser_evidence=True,
        extra_calls=12, repair_minutes=0, repair_tokens=0,
    ),
}  # fmt: skip

# The settings that a level can change, by the knob that changes them
_SETTINGS = {
    "run_tests": "test_after_answer",
    "review": "second_look",
    "rule_check": "rule_check",
    "page_check": "page_check",
    "structure_review": "code_craft_review",
    "browser_evidence": "browser_evidence",
}


def level_of(value: str | None) -> Level:
    """The level for a value from the settings or a message. What is not known counts as Balanced."""
    try:
        return Level(value or "")
    except ValueError:
        return Level.BALANCED


def applied(config: HarnessConfig, level: Level) -> HarnessConfig:
    """The settings for one message or job at this level. Nothing is saved, and Balanced gives back `config` itself."""
    knobs = KNOBS[level]
    updates = {name: value for knob, name in _SETTINGS.items() if (value := getattr(knobs, knob)) is not None}
    if config.mutation_testing != "off" and level_of(config.verification_level) is not level:
        updates["verification_level"] = level.value  # so that mutation testing knows the level of this run
    updates = {name: value for name, value in updates.items() if getattr(config, name) != value}
    if not updates:
        return config
    copy = config.model_copy(update=updates)
    copy._saved = copy._settings_now()  # only for this run
    return copy


def asks(level: Level) -> str:
    """What the task text asks for besides the work, at this level. Short, because small models read it."""
    knobs = KNOBS[level]
    if knobs.generated_inputs:
        return "Add tests for edge cases and with many generated inputs. If speed matters, measure it. Say how you checked each point."
    if knobs.edge_case_tests:
        return "Add tests for edge cases. If speed matters, measure it."
    return ""


def mutation_wanted(config: HarnessConfig) -> bool:
    """Whether mutation testing runs at the level of these settings. Off by default, and never below Deep."""
    wanted = config.mutation_testing
    if wanted == "off":
        return False
    return rank(level_of(config.verification_level)) >= rank(Level(wanted))


# ------------------------------------------------------------------ the limits of repairs


@dataclass(frozen=True)
class RepairLimits:
    """How far the app goes to repair one task. 0 means no limit."""

    tries: int
    minutes: int = 0
    tokens: int = 0
    cost: float = 0.0

    def reached(self, *, seconds: float, tokens: int, cost: float) -> str:
        """Say which limit is reached, for the user, or nothing."""
        if self.minutes and seconds >= self.minutes * 60:
            return f"The repairs reached their limit of {self.minutes} minutes."
        if self.tokens and tokens >= self.tokens:
            return f"The repairs reached their limit of {self.tokens:,} tokens."
        if self.cost and cost >= self.cost:
            return f"The repairs reached their limit of {self.cost:g} in cost."
        return ""


def limits(config: HarnessConfig, level: Level) -> RepairLimits:
    """The limits for repairs: what the user has set, otherwise what the level says."""
    knobs = KNOBS[level]
    return RepairLimits(
        tries=config.repair_max_tries or knobs.repair_tries,
        minutes=config.repair_max_minutes or knobs.repair_minutes,
        tokens=config.repair_max_tokens or knobs.repair_tokens,
        cost=config.repair_max_cost,
    )


# ------------------------------------------------------------------ which level fits a task

_RISKY_RE = re.compile(
    r"\b(?:secur\w*|vulnerab\w*|authenticat\w*|authoriz\w*|login|log in|sign in|passwords?|secrets?|encrypt\w*|"
    r"permissions?|migrat\w*|schema|drop table|delete (?:all|the data|data|users?|records?|old)|data loss|wipe|"
    r"rm -rf|payments?|billing|production|deploy\w*|backups?)\b",
    re.IGNORECASE,
)
_GAME_RE = re.compile(r"\b(?:games?|physics|multiplayer|platformer|shooter|tetris|snake|chess|sprites?)\b", re.IGNORECASE)
_POINT_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+\S", re.MULTILINE)
_MUST_RE = re.compile(r"\b(?:must|should|needs? to|has to|have to)\b", re.IGNORECASE)
_QUESTION_RE = re.compile(r"^\s*(?:what|why|how|where|which|when|who|explain|is|are|does|do|can|could)\b", re.IGNORECASE)
_CHANGE_RE = re.compile(r"\b(?:add|build|make|create|write|implement|change|fix|refactor|remove|delete)\b", re.IGNORECASE)
_TINY_RE = re.compile(
    r"\b(?:typo|rename|spelling|wording|comment|docstring|bump|version number|one line|small change|tiny)\b", re.IGNORECASE
)
_MANY_POINTS = 5
_SHORT, _TINY = 200, 160
_SMALL_CONTEXT = 16_384
_LOW_BUDGET = 0.5  # what is left to spend at a service, in its currency


_BIG_RE = re.compile(
    r"\b(?:refactor\w*|rewrite|redesign|architecture|from scratch|whole (?:project|app|codebase)|entire|every file|"
    r"all (?:the )?files|across (?:the )?(?:project|codebase|files)|full (?:app|website|stack)|end to end|migrat\w*)\b",
    re.IGNORECASE,
)
_FILE_RE = re.compile(r"\b[\w./-]+\.(?:py|[cm]?[jt]sx?|go|rs|java|kt|cs|cpp|cc|c|h|hpp|rb|php|swift|html|css|sql|toml|ya?ml|json)\b")
_LONG_TASK = 1_500
_MANY_FILES = 3
# Short questions that take real thought. Words that everyday talk has too count only together with others
_HARD_RE = re.compile(
    r"\b(?:dead|live)lock\w*|\brace[- ]conditions?\b|\bdata races?\b|\bthread[- ]?safe\w*|\bmemory leaks?\b|"
    r"\bprov(?:e|es|ing|able)\b|\bproofs?\b(?!,? (?:of|for) (?:concept|purchase|payment|address|identity))|"
    r"\bcomplexity\b|\bbig[- ]?o\b|\bnp[- ]?(?:hard|complete)\b|\bundecidable\b|"
    r"\bsecurity (?:of|holes?|issues?|risks?|problems?|flaws?|bugs?)\b|\bvulnerab\w*|\bexploit\w*|"
    r"\b(?:sql|code|command|prompt) injections?\b|\b(?:is|are)\b.{0,60}\bsecure\b",
    re.IGNORECASE,
)
_WHY_RE = re.compile(r"\bwhy\b|\bhow come\b|\bwhat (?:makes|causes|caused)\b", re.IGNORECASE)
_FAILS_RE = re.compile(
    r"\b(?:fail(?:s|ed|ing|ures?)?|crash(?:es|ed|ing)?|hangs?|hanging|freez(?:es?|ing)|froze|leak(?:s|ed|ing)?|segfaults?|"
    r"times? out|timed out|stuck|breaks?|breaking|broken?|(?:not|no longer|(?:do|does|did|is|are|wo)n['’]?t)\b.{0,60}\bwork(?:s|ing)?)\b",
    re.IGNORECASE,
)
_GREETING_RE = re.compile(r"^\W*(?:(?:hi|hello|hey|thanks?|thank you|ok(?:ay)?|great|good|nice|cool|perfect|no|bye|very much|so much)\W*)+$", re.IGNORECASE)
_TELL_RE = re.compile(r"^\s*(?:tell me|show me|describe|summari[sz]e|list|compare)\b", re.IGNORECASE)
# Work that a polite question asks for. In "what does the update do?", the same words ask for nothing
_POLITE_RE = re.compile(r"^\s*(?:can|could|would|will)\b", re.IGNORECASE)
_WORK_RE = re.compile(
    r"\b(?:rewrite|redesign|migrate|update|debug|optimi[sz]e|convert|port|solve|rename|replace|move|split|merge|upgrade|"
    r"improve|install|clean up|set up|finish|test)\b",
    re.IGNORECASE,
)
_WORDS_ONLY_RE = re.compile(r"\b(?:rewrite|rephrase|reword)\b.{0,30}\b(?:sentence|paragraph|text|title|heading|e?-?mail|message)\b", re.IGNORECASE)
_SMALL_RE = re.compile(
    r"\b(?:typo|rename|spelling|wording|docstring|bump|version number|one line|small change|tiny (?:change|fix|edit|tweak))\b"
    r"|\bcomments?\b(?=\W*$|[.,;:]|\s+(?:in|on|to|at|about|above|below|for|that|of|from|and)\b)",  # not "the comment system"
    re.IGNORECASE,
)


class Size(StrEnum):
    """How big a request is, worked out from its words alone."""

    QUESTION = "question"
    SMALL = "small"
    NORMAL = "normal"
    BIG = "big"


def size_of(task: str) -> tuple[Size, str]:
    """How big a request is, and why, for the user without a full stop. Asks no model."""
    text = task.strip()
    if not text or _GREETING_RE.match(text):
        return Size.QUESTION, "it asks for no work"
    asks = _QUESTION_RE.match(text) or _TELL_RE.match(text) or text.endswith("?")
    changes = _CHANGE_RE.search(text) or (_POLITE_RE.match(text) and _WORK_RE.search(text))
    if len(text) <= _SHORT and asks and not changes:
        if _HARD_RE.search(text) or (_WHY_RE.search(text) and _FAILS_RE.search(text)):
            return Size.NORMAL, "it is a hard question"
        return Size.QUESTION, "it is a question"
    points = max(len(_POINT_RE.findall(text)), len(_MUST_RE.findall(text)))
    files = len(set(_FILE_RE.findall(text)))
    if points >= _MANY_POINTS:
        return Size.BIG, f"the task has {points} requirements"
    if files >= _MANY_FILES:
        return Size.BIG, f"it names {files} files"
    words_only = len(text) <= _TINY and _WORDS_ONLY_RE.search(text)
    if not words_only and _BIG_RE.search(text):
        return Size.BIG, "it is a large change"
    if words_only or (len(text) <= _TINY and _SMALL_RE.search(text)):
        return Size.SMALL, "it is a small change"
    if len(text) > _LONG_TASK:
        return Size.BIG, "the task is long"
    if found := _RISKY_RE.search(text):
        return Size.NORMAL, f"it touches {found[0].lower()}"
    return Size.NORMAL, "it is a normal task"


@dataclass(frozen=True)
class Recommendation:
    level: Level
    why: str  # for the user, without a full stop


def recommend_level(
    task: str,
    *,
    context_length: int | None = None,
    online: bool = False,
    budget: float | None = None,
) -> Recommendation:
    """Which level fits a task. Asks no model, and never says Extreme: that is for the user to pick."""
    text = task.strip()
    points = max(len(_POINT_RE.findall(text)), len(_MUST_RE.findall(text)))
    if found := _RISKY_RE.search(text):
        wanted = Recommendation(Level.DEEP, f"it touches {found[0].lower()}")
    elif _GAME_RE.search(text):
        wanted = Recommendation(Level.DEEP, "games have many parts that must work together")
    elif points >= _MANY_POINTS:
        wanted = Recommendation(Level.DEEP, f"the task has {points} requirements")
    elif len(text) <= _SHORT and _QUESTION_RE.match(text) and not _CHANGE_RE.search(text):
        return Recommendation(Level.FAST, "it is a question")
    elif len(text) <= _TINY and _TINY_RE.search(text):
        return Recommendation(Level.FAST, "it is a small change")
    else:
        return Recommendation(Level.BALANCED, "it is a normal task")
    if context_length is not None and context_length < _SMALL_CONTEXT:
        return Recommendation(Level.BALANCED, f"{wanted.why}, but the model has little room for more checks")
    if online and budget is not None and budget < _LOW_BUDGET:
        return Recommendation(Level.BALANCED, f"{wanted.why}, but little is left of the budget")
    return wanted


@dataclass(frozen=True)
class Decision:
    """The level that is used, and one that is only suggested."""

    level: Level
    suggested: Level | None = None
    why: str = ""

    @property
    def note(self) -> str:
        """For the user, when a higher level is suggested and not used."""
        if self.suggested is None:
            return ""
        name = self.suggested.value.capitalize()
        return (
            f"{name} checks could help here, because {self.why}. They are not used by themselves, because they cost "
            f"more with an online model. Pick {name} under Checks to use them."
        )


def decide(chosen: str | None, task: str, **facts: object) -> Decision:
    """The level for a message or a job. What the user picked counts; only "auto" lets the app pick.

    With a model at a service, the app never picks more than Balanced by itself, and only suggests more.
    """
    if (chosen or "") != AUTO:
        return Decision(level_of(chosen))
    found = recommend_level(task, **facts)  # type: ignore[arg-type]
    if facts.get("online") and rank(found.level) > rank(Level.BALANCED):
        return Decision(Level.BALANCED, found.level, found.why)
    return Decision(found.level, why=found.why)


# ------------------------------------------------------------------ tests that a repair made weaker

_TEST_FILE_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec)/|(?:^|/)test_[^/]*\.py$|_test\.(?:py|go)$|\.(?:test|spec)\.[cm]?[jt]sx?$"
)
_TEST_RE = re.compile(r"^\s*(?:async\s+)?def test\w*|\b(?:it|test)(?:\.skip|\.only)?\(\s*['\"`]|\bfunc Test\w+|#\[test\]", re.MULTILINE)
_SKIP_RE = re.compile(
    r"@pytest\.mark\.(?:skip|xfail)|pytest\.skip\(|@unittest\.skip|\b(?:it|test|describe)\.skip\(|\bx(?:it|describe)\(|"
    r"#\[ignore\]|\bt\.Skip\("
)
_ASSERT_RE = re.compile(r"\bassert\w*\b|\bexpect\(|\.should\b|\bt\.(?:Error|Fatal)")
_ASKS_TO_REMOVE_RE = re.compile(r"\b(?:remove|delete|drop|skip)\b[^.\n]*\btests?\b", re.IGNORECASE)


def is_test_file(name: str) -> bool:
    return _TEST_FILE_RE.search(name.replace("\\", "/")) is not None


def weakened_tests(changed: list[tuple[str, bytes | None, bytes | None]], task: str = "") -> list[str]:
    """What a change did to tests that were there before: deleted, skipped or with fewer checks. One line each.

    Nothing when the task itself asks to remove or skip tests.
    """
    if _ASKS_TO_REMOVE_RE.search(task):
        return []
    found = []
    for name, before, after in changed:
        if before is None or not is_test_file(name):
            continue  # a new test is never weaker
        if after is None:
            found.append(f"{name} was deleted")
            continue
        old, new = before.decode("utf-8", "replace"), after.decode("utf-8", "replace")
        tests = len(_TEST_RE.findall(old)) - len(_TEST_RE.findall(new))
        if tests > 0:
            found.append(f"{tests} test{'s' if tests > 1 else ''} removed from {name}")
        elif len(_SKIP_RE.findall(new)) > len(_SKIP_RE.findall(old)):
            found.append(f"tests in {name} are skipped now")
        elif len(_ASSERT_RE.findall(new)) < len(_ASSERT_RE.findall(old)):
            found.append(f"{name} checks less than before")
    return found
