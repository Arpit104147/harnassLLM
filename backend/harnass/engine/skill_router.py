"""Choose the skill that fits a message: no extra model call, no extra tokens, typos allowed.

The app counts which words appear in the example messages of each skill, in
`builtin_skills/examples.txt`, and picks the skill whose messages look most like the new one
(naive Bayes). On top come signs that are not in single words, such as a pasted error, and the
words the user chose for their own skills. `harnassllm eval --tune` shows how well it works.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache

from harnass.engine.skills import Examples, RoutedSkill, SkillDocument, example_messages
from harnass.models import StepRecord


# The group of examples that need no skill
NO_SKILL = "-"

_WORD_RE = re.compile(r"[a-z0-9_]+(?:['./+#-][a-z0-9_]+)*[+#]*|https?://|[?]")
_CODE_BLOCK_RE = re.compile(r"```.*?(?:```|$)", re.DOTALL)
# Pasted output says what went wrong, but its words say nothing about what the user wants
_OUTPUT_LINE_RE = re.compile(
    r"^\s*(?:File \".+\", line \d+|at \S+ ?\(|Traceback \(|\d{4}-\d\d-\d\d[T ]\d\d:|\[?(?:INFO|WARN|DEBUG|ERROR)\]?[: ]|>>> |\$ |npm (?:ERR|error)|\^+$)"
)
_ERROR_RE = re.compile(
    r"Traceback \(most recent|\b[A-Z]\w*(?:Error|Exception)\b|\bpanicked at\b|\bfatal:|\berror\[E\d+\]|\bSIG[A-Z]{3,4}\b"
)
_SETUP_ERROR_RE = re.compile(
    r"ModuleNotFoundError|ImportError|Cannot find module|ERESOLVE|ENOENT|npm (?:ERR|error)|No matching distribution"
    r"|command not found|linker|undefined reference|version `?\S+' not found",
    re.IGNORECASE,
)
_CLAUSE_RE = re.compile(r"[.,;!?:\n](?:\s|$)|\b(?:and|but|so|because|since|while|then)\b")
_LIST_ITEM_RE = re.compile(r"^\s*(?:\d+[.)]|[-*])\s+\S|(?<=\s)\d[.)]\s+\S", re.MULTILINE)
_LEAVE_ALONE_RE = re.compile(
    r"\b(?:(?:do ?n[o']?t|dont|without|never) (?:change|changing|edit|editing|touch|touching|modify|modifying)"
    r"|(?:no|without) (?:changes|edits))\b"
    # "Without changing the logic" is how people ask for a clean-up
    r"(?! (?:to |in |of |any )*(?:the |its |my |our |any )?(?:logic|behaviou?r|function|functionality|features?|output|result|api|what|how))"
    r"|\b(?:only|just) (?:explain|tell|describe|look|show)\b"
)
# Something in this project, not programming in general
_HERE_RE = re.compile(r"\b(?:the|this|these|our|my|we|it|here)\b|\w+\.\w+|\w+\(\)|\w_\w|/\w")
_IN_GENERAL_RE = re.compile(
    r"^(?:what(?:'?s| is| are)|how do|difference|whats) (?:an? |the difference |generators|decorators)?"
    r"|\bin (?:python|javascript|typescript|java|rust|go|c\+\+|general)\b"
)
_ASKING_RE = re.compile(r"^(?:what|whats|why|how|where|who|which|when|is|are|does|do|did|was|should|whose)\b")
_POLITE_RE = re.compile(
    r"^(?:(?:hey|hi|ok|okay|so|now|and|also|pls|plz|please|then|next|just|again|bro|bhai)[, ]+)*"
    r"(?:(?:can|could|would|will) (?:you|u) (?:please |pls |plz )?|i (?:want|need)(?: you)? to |lets |let's |help me )?"
)
_ACTIONS = frozenset(
    """add build change check clean commit convert connect copy create delete deploy document draft edit
    extract fix format generate get give implement improve increase install integrate let link make
    merge migrate move optimize parse port put reduce refactor release remove rename replace resolve
    review revert rewrite run set setup show speed split start test translate undo update upgrade use
    write""".split()
)
_SMALL_TALK_RE = re.compile(
    r"^(?:(?:ok|okay|yes|yep|yeah|no|sure|cool|great|nice|perfect|good|thanks|thank you|thx|ty|hi|hello|hey|"
    r"continue|go on|go ahead|do it|next|please|pls|hmm|lol|awesome|got it|sounds good|carry on|keep going)[\s,.!]*)+$"
)
# Too short for the general search for typos, but common
_SMALL_TYPOS = {"teh": "the", "hte": "the", "adn": "and", "nad": "and", "taht": "that", "thsi": "this", "fo": "of"}
_SMALL_TYPOS_RE = re.compile(r"\b(?:" + "|".join(_SMALL_TYPOS) + r")\b")
# Scores only mean something compared with each other. A typical good match gets 2 to 6
_SETUP_ERROR, _ERROR, _SEVERAL_TASKS, _ONLY_LOOK = 8.0, 5.0, 16.0, 1.5
_GENERAL_QUESTION, _QUESTION, _NOT_HERE = 2.0, 0.5, 0.5
# Long messages have much background: only so many words count in full, the others not at all
_STRONGEST = 6
# How much words count that hardly ever appear with a skill
_AGAINST = 0.3
# A message that is one of the examples always gets that skill
_KNOWN_MESSAGE = 30.0
# The words the user chose for a skill win over the examples
_OWN_WORDS = 100.0
_NEVER = 1000.0
# Said in every kind of message, so they say nothing about what is wanted
_FILLERS = frozenset(
    """actually asap basically bhai bro btw buddy dude hey idk kinda lol mate ngl omg pls please plss plz
    really sir thx ty uh um very""".split()
)
_GLUE = frozenset(
    """a an and are at be but can did do does for from has have here how i im in is it its me my no not now of
    on or our so some that the them then there these they this to us was we what when where which who why
    will with you your""".split()
)


@dataclass(frozen=True)
class Situation:
    """What the app knows besides the message itself."""

    chat_only: bool = False
    web_enabled: bool = False
    has_archives: bool = False
    model_switched: bool = False
    # The last step before this message failed
    recent_error: bool = False
    plan_mode: bool = False


def last_step_failed(steps: Sequence[StepRecord]) -> bool:
    """Return whether the newest step went wrong. Pressing Stop is no error."""
    return bool(steps) and steps[-1].status in ("ERROR", "BLOCKED")


@dataclass
class Match:
    """How well one skill fits, and why."""

    skill: SkillDocument
    score: float
    reasons: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- words


def _stem(word: str) -> str:
    """Cut endings, so that `tests`, `testing` and `tested` count as the same word."""
    word = word.replace("'", "")
    for ending in ("ing", "ed", "es", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 3 and not word.endswith(("ss", "eed", "us", "is")):
            word = word[: -len(ending)]
            break
    if len(word) > 3 and word[-1] == word[-2] and word[-1] not in "sl":
        word = word[:-1]
    if word.endswith("i"):
        word = word[:-1] + "y"
    return word.removesuffix("e") if len(word) > 3 else word


def _slips(a: str, b: str, limit: int) -> int:
    """Count the slips between two words, up to `limit` + 1. Swapped letters are one slip."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    before: list[int] = []
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        older, before, row = before, row, [i]
        for j, y in enumerate(b, 1):
            cost = min(before[j] + 1, row[j - 1] + 1, before[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                cost = min(cost, older[j - 2] + 1)
            row.append(cost)
        if min(row) > limit:
            return limit + 1
    return min(row[-1], limit + 1)


def _nearest(word: str, known: Iterable[str]) -> str | None:
    """Return the known word that was probably meant. `known` starts with the most frequent ones."""
    if len(word) < 4 or not word.isalpha():
        return None
    limit = 1 if len(word) < 8 else 2
    best, found = limit + 1, None
    for other in known:
        if len(other) >= 4 and other[0] in word[:2] and (slips := _slips(word, other, limit)) < best:
            best, found = slips, other
    return found


def _pairs(stems: Sequence[str]) -> list[str]:
    return [f"{a} {b}" for a, b in zip(["^", *stems], [*stems, "$"], strict=True)]


class _Examples:
    """Counts in how many example messages of each skill a word or a pair of words appears."""

    def __init__(self, given: dict[str, Examples]) -> None:
        texts = [(name, text) for name, found in given.items() for text in found.messages]
        # Three times, because typical words say more than words that just happen to be in a message
        texts += [(name, word) for name, found in given.items() for word in found.words] * 3
        self.rows = [(name, frozenset(self._parts(text))) for name, text in texts]
        self.whole = {tuple(self._stems(text)): name for name, text in reversed(texts)}
        self.sizes = Counter(name for name, _ in self.rows)
        self.seen: Counter[str] = Counter()
        self.by_skill: dict[str, Counter[str]] = defaultdict(Counter)
        words = Counter(w for _, text in texts for w in _WORD_RE.findall(text.lower()))
        for name, parts in self.rows:
            self.seen.update(parts)
            self.by_skill[name].update(parts)
        self.words = [w for w, _ in words.most_common()]
        self.known = frozenset(self.words) | {_stem(w) for w in self.words}

    @staticmethod
    def _stems(text: str) -> list[str]:
        return [_stem(w) for w in _WORD_RE.findall(text.lower()) if w not in _FILLERS]

    def _parts(self, text: str) -> list[str]:
        stems = self._stems(text)
        return stems + _pairs(stems)

    def scores(
        self, stems: Sequence[str], leave_out: int | None = None
    ) -> dict[str, tuple[float, dict[str, float]]]:
        """Return how much each skill's examples look like these words, and what each word added.

        `leave_out` ignores the example message with this number, to test the method with messages
        it does not know.
        """
        skip_name, skip_parts = self.rows[leave_out] if leave_out is not None else (None, frozenset())
        total = len(self.rows) + 1
        parts = dict.fromkeys([*stems, *_pairs(stems)])
        known = {p: n for p in parts if (n := self.seen[p] - (p in skip_parts)) > 0}
        result = {}
        for name, count in self.sizes.items():
            left_out = name == skip_name
            messages = count - left_out
            added = {}
            for part, n in known.items():
                base = n / total
                here = self.by_skill[name][part] - (left_out and part in skip_parts)
                # A word from a single example may be chance, and pairs repeat what the words said
                weight = n / (n + 1) * (0.6 if " " in part else 1.0)
                added[part] = weight * math.log((here + base) / (messages + 1) / base)
            strongest = sorted((v for v in added.values() if v > 0), reverse=True)[:_STRONGEST]
            against = sum(v for v in added.values() if v < 0)
            size = math.sqrt(min(max(1, len(parts)), 2 * _STRONGEST))
            result[name] = ((sum(strongest) + _AGAINST * against) / size, added)
        return result


@lru_cache(maxsize=1)
def examples() -> _Examples:
    """Return the counted example messages of the built-in skills."""
    return _Examples(example_messages())


# ---------------------------------------------------------------- the message


@dataclass(frozen=True)
class _Message:
    # As typed, with typos put right
    words: list[str]
    clauses: list[list[str]]
    failed: bool
    setup_failed: bool
    leave_alone: bool
    asks: bool
    about_project: bool
    tasks: int
    empty: bool


def _count_tasks(text: str) -> int:
    """Count separate requests: list items, or sentences and clauses that start with an action."""
    items = len(_LIST_ITEM_RE.findall(text))
    clauses = re.split(r"[\n.;,:]|\b(?:and then|then|and also|also|and|afterwards|first|finally)\b", text.lower())
    actions = sum(bool((w := c.split()) and w[0] in _ACTIONS) for c in clauses)
    return max(items, actions)


def _read(text: str, known: frozenset[str], by_frequency: Sequence[str]) -> _Message:
    prose = _CODE_BLOCK_RE.sub(" ", text)
    lines = [line for line in prose.splitlines() if not _OUTPUT_LINE_RE.match(line)]
    plain = " ".join(lines).lower().replace("’", "'")
    plain = _SMALL_TYPOS_RE.sub(lambda m: _SMALL_TYPOS[m[0]], plain)
    words = [w for w in _WORD_RE.findall(plain) if w not in _FILLERS]
    if len(words) > 110:  # the request is at the start or at the end of a long paste
        words = words[:70] + words[-40:]
    words = [w if w in known or _stem(w) in known else (_nearest(w, by_frequency) or w) for w in words]
    clauses = [[w for w in _WORD_RE.findall(c) if w not in _FILLERS] for c in _CLAUSE_RE.split(plain)]
    clauses = [c for c in clauses if len(c) > 2]
    request = _POLITE_RE.sub("", plain.strip(), count=1)
    first = request.split()[0] if request.split() else ""
    asks = bool(_ASKING_RE.match(request)) or (plain.strip().endswith("?") and first not in _ACTIONS)
    return _Message(
        words=words,
        clauses=clauses,
        failed=bool(_ERROR_RE.search(text)),
        setup_failed=bool(_SETUP_ERROR_RE.search(text)),
        leave_alone=bool(_LEAVE_ALONE_RE.search(plain)),
        asks=asks,
        about_project=bool(_HERE_RE.search(plain)) and not _IN_GENERAL_RE.search(plain),
        tasks=_count_tasks("\n".join(lines)),
        empty=not plain.strip() or bool(_SMALL_TALK_RE.match(plain.strip())),
    )


# ---------------------------------------------------------------- the user's own words


def _phrase(text: str) -> list[tuple[str, str]]:
    words = [(w, _stem(w)) for w in _WORD_RE.findall(text.lower())]
    # "fix the login" also fits "fix login"
    return [w for w in words if w[0] not in _GLUE] or words


def _contains(phrase: Sequence[tuple[str, str]], stems: Sequence[str]) -> bool:
    """Look for the words of a phrase in order, with at most two other words between them."""
    for start in range(len(stems)):
        at = start
        for index, (_, stem) in enumerate(phrase):
            window = range(at, min(at + (1 if index == 0 else 3), len(stems)))
            hit = next((i for i in window if stems[i] == stem), None)
            if hit is None:
                break
            at = hit + 1
        else:
            return bool(phrase)
    return False


def _match_own_words(skill: SkillDocument, stems: Sequence[str]) -> Match:
    """Compare a message with the words, the name and the description of one of the user's skills."""
    match = Match(skill, 0.0)
    for raw in skill.triggers:
        phrase = _phrase(raw.rstrip("!"))
        if _contains(phrase, stems):
            match.score += 1.0 + 0.5 * raw.endswith("!") + 0.5 * (len(phrase) - 1)
            match.reasons.append(raw.rstrip("!").strip())
    if (name := _phrase(skill.name.replace("-", " ").replace("_", " "))) and _contains(name, stems):
        match.score += 1.0
        match.reasons.append(skill.name)
    if not skill.triggers:
        about = {s: w for w, s in _phrase(skill.description) if len(w) > 3 and examples().seen[s] < 25}
        shared = [w for s, w in about.items() if s in stems]
        if len(shared) >= 2:
            match.score += 0.5 * len(shared)
            match.reasons += shared
    if match.score:
        match.score += _OWN_WORDS
    return match


# ---------------------------------------------------------------- choosing


def rank_skills(
    text: str, skills: Collection[SkillDocument], now: Situation, leave_out: int | None = None
) -> list[Match]:
    """Return the skills that fit a message, best first. `leave_out` is for tests, see `scores`."""
    learned = examples()
    own = [
        w
        for s in skills
        if s.source != "builtin"
        for part in (*s.triggers, s.name, s.description)
        for w in _WORD_RE.findall(part.lower())
    ]
    message = _read(text, learned.known.union(own), [*own, *learned.words])
    if message.empty:
        return []
    stems = [_stem(w) for w in message.words]
    scores = learned.scores(stems, leave_out)
    if len(message.clauses) > 1:  # what is wanted is often said in one part of a long message
        parts = [learned.scores([_stem(w) for w in c], leave_out) for c in message.clauses]
        scores = {
            name: (score + max(part[name][0] - part[NO_SKILL][0] for part in parts), added)
            for name, (score, added) in scores.items()
        }
    if leave_out is None and (name := learned.whole.get(tuple(stems))):
        scores[name] = (scores[name][0] + _KNOWN_MESSAGE, scores[name][1])
    typed = {_stem(w): w for w in reversed(message.words) if w not in _GLUE}

    matches = []
    # What a skill has to beat: small talk, and requests for a skill that does not work here
    none = scores[NO_SKILL][0]
    for skill in skills:
        match = Match(skill, 0.0) if skill.source == "builtin" else _match_own_words(skill, stems)
        if not match.score:
            if skill.name not in scores:
                continue
            score, added = scores[skill.name]
            helped = sorted((p for p, v in added.items() if v > 0 and p in typed), key=lambda p: -added[p])
            match = Match(skill, score, [typed[p] for p in helped[:3]])
        _add_signals(match, message)
        fits_here = (
            skill.mode in ("any", "chat" if now.chat_only else "code")
            and (skill.name != "web-research" or now.web_enabled)
            and (skill.name != "chat-recall" or now.has_archives)
        )
        if skill.enabled and not fits_here:
            none = max(none, match.score - _NOT_HERE)
        elif skill.enabled and match.reasons:  # words like "what is this" alone say nothing
            matches.append(match)
    return sorted((m for m in matches if m.score > none), key=lambda m: -m.score)


def _add_signals(match: Match, message: _Message) -> None:
    """Take into account what is not in single words: pasted errors, questions, several tasks."""
    name = match.skill.name
    if message.setup_failed and name == "fix-build":
        match.score += _SETUP_ERROR
        match.reasons.insert(0, "a setup error")
    elif message.failed and name == "debug-verify":
        match.score += _ERROR
        match.reasons.insert(0, "an error message")
    elif name == "many-tasks" and message.tasks >= 3:
        match.score += _SEVERAL_TASKS
        match.reasons.insert(0, f"{message.tasks} tasks")
    if message.leave_alone:
        if match.skill.changes:
            match.score -= _NEVER
        elif name == "repo-explore":
            match.score += _ONLY_LOOK
            match.reasons.append("only an explanation")
    elif message.asks and not message.failed and match.skill.source == "builtin":
        if name == "repo-explore" and message.about_project:
            match.reasons = match.reasons or ["a question about the project"]
        elif name == "repo-explore":
            match.score -= _GENERAL_QUESTION
        elif match.skill.changes:
            match.score -= _QUESTION


def choose_skill(
    text: str, skills: dict[str, SkillDocument], now: Situation, wanted: str | None = None
) -> RoutedSkill | None:
    """Return the one skill to send along with a message, if any fits."""

    def use(name: str, reason: str) -> RoutedSkill | None:
        skill = skills.get(name.strip().lower())
        return RoutedSkill(skill=skill, reason=reason) if skill else None

    if wanted:  # "none" is how the interface says that the user took the skill away
        return use(wanted, "You chose it")
    if now.plan_mode:
        return use("plan-task", "You asked for a plan")
    if now.model_switched and not now.chat_only:
        return use("model-handoff", "The model was changed")
    best = next(iter(rank_skills(text, skills.values(), now)), None)
    if best is not None:
        return RoutedSkill(skill=best.skill, reason=f"Fits: {', '.join(best.reasons[:3])}")
    if now.recent_error and not now.chat_only and not _SMALL_TALK_RE.match(text.strip().lower()):
        return use("debug-verify", "The last step failed")
    return None


