"""Choose the skills to send along with a message: one, or several that fit together.

`skill_router` says how well each skill fits. Here the app takes a message with several tasks apart, and
adds what the work is about. Skills whose steps contradict each other never go together.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence

from harnass.engine.skill_router import (
    _BROKEN_RE,
    _FIRST_ACTION_RE,
    _MAX_LIST,
    _NO_PAGE_RE,
    _OWN_WORDS,
    _POLITE_RE,
    _SMALL_TALK_RE,
    FROM_NOTHING,
    LEARNS_RE,
    Match,
    Situation,
    _Message,
    _read,
    rank_skills,
)
from harnass.engine.skills import RoutedSkill, SkillDocument
from harnass.engine.task_list import TASK_STARTS, split_tasks


# So many skills a message gets at most, if the user sets nothing else
MOST_SKILLS = 5
# What a message can be about. All other skills say how to work
_SUBJECTS = frozenset(
    """web-and-games algorithm college-program machine-learning interface database use-library security-check
    script-and-data ship-it""".split()
)
_REPAIRS = ("debug-verify", "wrong-result", "still-broken", "works-sometimes", "worked-before")
_MAKING = ("web-and-games", "algorithm", "machine-learning", "database")
# Which subjects help with which work. Every other pair would only cost tokens, or say two things at once
_GO_TOGETHER = {
    "build-feature": ("database", "use-library", "security-check", "web-and-games", "machine-learning", "interface"),
    "new-project": ("database", "use-library", "security-check", "ship-it", "interface"),
    "migrate-code": ("database",),
    **dict.fromkeys(("faster", *_REPAIRS), _MAKING),
}
# What a page or a library is used with, if the message says so
_BESIDE_A_SUBJECT = {
    "web-and-games": ("use-library", "database", "ship-it"),
    "use-library": ("database",),
    "machine-learning": ("ship-it",),
}
# One sure sign is enough for the second skill of a message, and without one it does not come
_SURE_SIGNS = {
    "web-and-games": re.compile(
        r"\b(?:games?|canvas|webgl2?|three ?\.?js|phaser|p5\.?js|babylon\.?js|pygame|shaders?|sprites?|simulator|tetris|pong"
        r"|pac ?man|minesweeper|platformer|index\.html)\b"
    ),
    "algorithm": re.compile(
        r"\b(?:leetcode|codeforces|hackerrank|codechef|algorithms?|binary (?:search|tree)|linked list|two sum|n queens"
        r"|(?:bubble|merge|quick|heap|insertion|selection) ?sort|dijkstra\w*|bfs|dfs|dynamic programming|memoi[sz]ation"
        r"|knapsack|recursion|time limit)\b"
    ),
    "machine-learning": LEARNS_RE,
    "database": re.compile(
        r"\b(?:sql(?! injection)|sqlite|postgres\w*|mysql|mariadb|mongo\w*|databases?|db|quer(?:y|ies)(?! ?(?:param|string))|migrations?|foreign keys?|primary key"
        r"|(?:the|this|my|inner|left|outer|sql) join|orm|prisma|sqlalchemy|\w+ tables? (?:for|in|with|from|and)"
        r"|(?:add|create|new) (?:an? |the )?(?!html|responsive|sortable|pric|comparison|time)\w+ tables?"
        r"|(?:into|from|in|to) the \w+ table|columns? (?:to|in|for))\b"
    ),
    "use-library": re.compile(
        # "A rest api" is something to build, "the weather api" something to use
        r"\b(?<!rest )(?<!web )(?<!json )(?<!crud )(?<!graphql )(?<!express )(?<!flask )(?<!fastapi )(?<!js )(?<!an )(?<!the )"
        r"(?<!our )(?<!my )(?<!this )(?<!new )(?<!simple )apis?\b"
        r"|\b(?:sdk|npm|pip|librar(?:y|ies) (?:for|that|to|like)|integrat\w*|webhooks?|oauth|sso|web ?sockets?|stripe|paypal"
        r"|razorpay|google|firebase|supabase|openai|twilio|sendgrid|aws|s3|discord|telegram|slack|spotify)\b"
    ),
    "security-check": re.compile(
        r"\b(?:passwords?|hash(?:ed|ing|es)?|encrypt\w*|permissions?|csrf|xss|injections?|jwt|2fa|two factor|brute force)\b"
    ),
    "ship-it": re.compile(r"\b(?:docker\w*|deploy\w*|kubernetes|ci ?/? ?cd|(?:ci|build|release) pipelines?|nginx|installer)\b"),
    "interface": re.compile(
        r"\b(?:dark mode|light mode|themes?|responsive|mobile|layout|animat\w*|design\w*|styl\w*|css|colou?rs?|pages?|forms?"
        r"|dialogs?|popups?|modals?|dashboard|screens?|menu|sidebar|navbar)\b"
    ),
}
_SLOW_RE = re.compile(
    r"\b(?:slow\w*|faster|make (?:it|this|them|the \w+) (?:fast|quick\w*)|speed(?:s|ing)? (?:it |this )?up|fps|lag(?:s|gy|ging)?|stutters?|performance|optimi[sz]e|time limit"
    r"|takes? (?:too long|forever|ages|\d+ ?(?:s|secs?|seconds?|min\w*|hours?)))\b"
)
_ODD_RE = re.compile(
    r"\b(?:stays? (?:black|white|empty|the same)|nothing (?:happens|shows|moves)|shows? nothing|twice|too (?:many|few)"
    r"|(?:returns?|returning|shows?|showing|gives?|has|have|are|with) (?:\w+ )?duplicates?"
    r"|upside down|overlaps?|disappears?|only one"
    r"|(?:is|are|does|do|did|was) not (?!you\b|we\b|i\b|the\b|an?\b|only\b|sure\b|need|want|change|touch|edit|add|use)\w+)\b"
)
# "Explain how I split my data" wants an answer, also if something went wrong before
_EXPLAIN_RE = re.compile(r"^(?:explain|tell|describe|what|how|which|should|did|do|have|has|is|are|does)\b")
_SEEN_RE = re.compile(
    r"\b(?:show|display|lists?|endpoints?|routes?|buttons?|pages?|forms?|screens?|views?|mode|menu|switch|sidebar|dashboard|search"
    r"|chart|dialogs?|popups?|animation)\b"
)
# How much of the points of a clear subject the general steps for a feature need to stand beside it
_SHARE = 0.5
# So clearly something has to fit: a subject, the subject of a list, and the skill for one of several tasks
_CLEAR, _CLEAR_IN_LIST, _CLEAR_FOR_A_TASK = 1.1, 1.5, 1.2
# What fits the whole message so well stays, also if no single task says it
_VERY_CLEAR = 3.0
# The sentences of a long message are looked at one by one, up to so many of them
_SENTENCES = 14
_SENTENCE_RE = re.compile(r"(?<=[.!?:;])\s+|\n+")
# With more tasks or words than this, a message describes one big thing, and only what is said plainly counts
_FEW_TASKS, _FEW_WORDS = 6, 80
_SAID_PLAINLY = {
    "write-tests": re.compile(r"\b(?:write|add|create|with|and|have|some|more|unit) (?:\w+ )?tests?\b|\btest cases?\b|\btested\b"),
    "write-docs": re.compile(r"\b(?:readme|documentation|docstrings?|docs|user (?:guide|manual))\b"),
    "commit-and-release": re.compile(r"\b(?:commit (?:it|this|everything|the|your|all)|pull request|changelog|release notes)\b"),
    "ship-it": re.compile(r"\b(?:docker\w*|deploy\w*|vercel|netlify|github pages|ci pipeline|installer)\b"),
    "safe-edit": re.compile(r"\b(?:refactor\w*|clean(?: \w+)? up|tidy up|dead code|unused (?:code|functions|imports|css))\b"),
}
# Skills that end with "Change nothing", which small models obey. Beside other tasks they would stop them
_LOOKERS = ("repo-explore", "review-changes", "plan-task")
_MAKE_RE = re.compile(r"^[\s\d)*.-]*(?:(?:please|pls|can you|could you|i want(?: you)? to|help me(?: to)?) )*"
                      r"(?:make|build|create|write|code|program|develop|design|generate|solve|implement|train|start)\b")


def orders_change(text: str) -> bool:
    """Tell whether the words of the user order a change of files."""
    message = _read(text, ())
    return message.orders_change and not message.asks and not message.leave_alone


def asks_for_change(text: str, routed: Sequence[RoutedSkill]) -> bool:
    """Tell whether the user plainly told the model to change files.

    The skills alone do not say that: they are also chosen for a remark with a few fitting words.
    """
    if not any(r.skill.changes for r in routed) or any(r.skill.name == "ask-first" for r in routed):
        return False
    return orders_change(text)


def _subject_of_list(text: str, skills: Collection[SkillDocument], now: Situation) -> Match | None:
    """Return what a long message or a list is about, which its single sentences say best. The first counts most."""
    total: dict[str, Match] = {}
    for number, sentence in enumerate(s for s in _SENTENCE_RE.split(text[:_MAX_LIST]) if len(s.split()) >= 3):
        if number == _SENTENCES:
            break
        for match in rank_skills(sentence, skills, now)[:3]:
            if match.skill.name in _SUBJECTS:
                found = total.setdefault(match.skill.name, Match(match.skill, 0.0))
                found.score += match.score * (2 if number == 0 else 0.5)
                found.reasons += [r for r in match.reasons if r not in found.reasons]
    best = max(total.values(), key=lambda m: m.score, default=None)
    return best if best and best.score >= _CLEAR_IN_LIST else None


def _way_beside(subject: Match, ranked: Sequence[Match], message: _Message, usable: dict[str, SkillDocument]) -> Match | None:
    """Return how to work on something, when the message says that it is slow, broken or missing."""
    said = message.plain
    explains = bool(_EXPLAIN_RE.match(_POLITE_RE.sub("", said.strip(), count=1)))
    # In "a leetcode problem" and "the missing number" nothing is broken
    broken = message.broken and (
        subject.skill.name != "algorithm" or _BROKEN_RE.search(re.sub(r"\b(?:problems?|missing|invalid|null)\b", "", said))
    )
    sign = _SLOW_RE.search(said) or _ODD_RE.search(said) or _BROKEN_RE.search(said)
    if _SLOW_RE.search(said):
        wanted: tuple[str, ...] = ("faster",)
    elif not explains and (broken or message.failed or _ODD_RE.search(said)):
        wanted = _REPAIRS
    elif message.adds and not explains:
        # Just a new column, or a shadow, needs no steps for a whole feature
        if subject.skill.name in ("database", "interface") and not _SEEN_RE.search(said):
            return None
        found = next((m for m in ranked if m.skill.name == "build-feature"), None)
        return found if found and found.score >= _SHARE * subject.score else None
    else:
        return None
    if found := next((m for m in ranked if m.skill.name in wanted), None):
        return found
    skill = usable.get(wanted[0])
    return Match(skill, 0.0, [sign[0] if sign else "an error"]) if skill else None


def _for_one_task(text: str, ranked: list[Match], usable: dict[str, SkillDocument]) -> list[Match]:
    """Return the skills for a single task: how to work, and what it is about."""
    best, message = ranked[0], _read(text, ())
    name = best.skill.name
    if name in _SUBJECTS:
        way = _way_beside(best, ranked, message, usable)
        beside = [way] if way and name in _GO_TOGETHER[way.skill.name] else []
        more = [
            Match(usable[other], 0.0, [sign[0]], extra=True)
            for other in _BESIDE_A_SUBJECT.get(name, ())
            if other in usable and (sign := _SURE_SIGNS[other].search(message.plain))
        ]
        return [*beside, best, *more]
    signs = {
        subject: found[0]
        for subject in _GO_TOGETHER.get(name, ())
        if subject in usable and (found := _SURE_SIGNS[subject].search(message.plain))
    }
    if name == "new-project" and (own := next((m for m in ranked if m.skill.name in FROM_NOTHING), None)):
        if own.score >= max(_CLEAR, _SHARE * best.score):
            return [own]  # it says itself how to begin, and better
    if "web-and-games" in signs and _NO_PAGE_RE.search(message.plain):
        del signs["web-and-games"]
    if len(signs) > 1:
        signs.pop("interface", None)  # the weakest of the signs, "page" is said about everything
    points = {m.skill.name: m.score for m in ranked}
    about = [Match(usable[subject], points.get(subject, 0.0), [word], extra=True) for subject, word in signs.items()]
    return [best, *sorted(about, key=lambda m: -m.score)]


def _most_important(found: list[Match], most: int) -> list[Match]:
    """Keep so many, in their order. What only stands beside another skill goes first, then the weakest."""
    if len(found) <= most:
        return found
    kept = sorted(found[1:], key=lambda m: (m.extra, -m.score))[: most - 1]
    return [found[0], *(m for m in found[1:] if any(m is k for k in kept))]


def _without_contradictions(found: list[Match], message: _Message, first_task: str) -> list[Match]:
    """Keep every skill once, and of those that would say two things about the same only the best."""
    best: dict[str, Match] = {}
    for match in found:
        kind = "repair" if match.skill.name in _REPAIRS else match.skill.name
        if kind not in best:
            best[kind] = match
        elif match.score > best[kind].score:
            best[kind] = Match(match.skill, match.score, match.reasons, best[kind].task, match.extra and best[kind].extra)
    names = {m.skill.name for m in best.values()}
    left_out: set[str] = set()
    if names & FROM_NOTHING:
        left_out.add("new-project")
        if _MAKE_RE.match(first_task) and not message.adds:  # everything else belongs to the new thing
            left_out |= {"build-feature", "interface", "small-change"}
    if names & {"machine-learning", "college-program"}:
        left_out |= {"script-and-data"}
    if "college-program" in names:
        left_out.add("database")
    if names - left_out - set(_LOOKERS) - {"many-tasks"}:
        left_out |= set(_LOOKERS)
    return [m for m in best.values() if m.skill.name not in left_out]


def fitting_skills(
    text: str, skills: Collection[SkillDocument], now: Situation, most: int = MOST_SKILLS
) -> list[Match]:
    """Return the skills to use for a message, at most so many. In Chat that is one.

    In Code, every task of a message can need its own, and beside how to work there is what the work is
    about: "Fails only sometimes" and "Database work". Skills whose steps contradict each other never go
    together, and a second one only comes with a sure sign, because every unneeded one makes a small model worse.
    """
    ranked = rank_skills(text, skills, now)
    if now.chat_only or not ranked:
        return ranked[:1]
    best = ranked[0]
    if best.score >= _OWN_WORDS:  # the user chose the words for these
        return [m for m in ranked if m.score >= _OWN_WORDS][:most]
    message = _read(text, ())
    usable = {s.name: s for s in skills if s.enabled and s.mode in ("any", "code")}
    # The tasks in a prompt are for the model that gets it, and steps for doing them would be followed here
    if best.skill.name == "prompt-creator" and (message.only_prompt or not message.wants_prompt):
        return [best]
    if best.skill.name == "ask-first":
        about = next((m for m in ranked if m.skill.name in _SUBJECTS and m.score >= _CLEAR), None)
        return [best, *([about] if about else [])][:most]
    tasks = split_tasks(message.plain)
    says_what_is_in_it = best.skill.name == "commit-and-release" and "commit" in tasks[0].split()[:4] if tasks else False
    if best.skill.name in _LOOKERS or len(tasks) < 2 or says_what_is_in_it:
        return _most_important(_for_one_task(text, ranked, usable), most)
    found = [best] if best.skill.name == "many-tasks" else []
    if max(len(tasks), message.tasks) > _FEW_TASKS or len(message.plain.split()) > _FEW_WORDS:
        about = _subject_of_list(text, skills, now)
        found += [about] if about else [] if found else [best]
        found += [
            Match(usable[name], 0.0, [sign[0]])
            for name, plainly in _SAID_PLAINLY.items()
            if name in usable and (sign := plainly.search(message.plain))
        ]
    else:
        for task in tasks:
            fits = rank_skills(task, skills, now)
            if fits and fits[0].skill.name in _LOOKERS:
                continue
            start = _FIRST_ACTION_RE.match(task)
            if not (start and start[1] in TASK_STARTS):  # it tells what is wrong, or something around it
                fits = [m for m in fits if m.skill.group == "Fix"]
            if not fits or fits[0].score < _CLEAR_FOR_A_TASK:
                signs = {**_SAID_PLAINLY, "faster": _SLOW_RE}
                begins = " ".join(task.split()[:6])
                fits = [
                    Match(usable[name], _CLEAR_FOR_A_TASK, [said[0].strip()])
                    for name, sign in signs.items()
                    if name in usable and (said := sign.search(begins))
                ][:1]
            if fits:
                found += [Match(m.skill, m.score, m.reasons, task, m.extra) for m in _for_one_task(task, fits, usable)]
        if best.score >= _VERY_CLEAR and best.skill.name not in {m.skill.name for m in found}:
            found.insert(0, best)
        if not found or found == [best]:
            return _most_important(_for_one_task(text, ranked, usable), most)
    return _most_important(_without_contradictions(found, message, tasks[0]), most)


def choose_skills(
    text: str,
    skills: dict[str, SkillDocument],
    now: Situation,
    wanted: Sequence[str] = (),
    most: int = MOST_SKILLS,
) -> list[RoutedSkill]:
    """Return the skills to send along with a message. `wanted` are those the user chose by hand."""

    def use(name: str, reason: str, *, by_hand: bool = False) -> list[RoutedSkill]:
        skill = skills.get(name.strip().lower())
        return [RoutedSkill(skill=skill, reason=reason)] if skill and (skill.enabled or by_hand) else []

    if "none" in wanted:  # how the interface says that the user took the skills away
        return []
    if wanted:
        names = dict.fromkeys(name.strip().lower() for name in wanted)
        return [routed for name in names for routed in use(name, "You chose it", by_hand=True)][: max(1, most)]
    if now.plan_mode:
        return use("plan-task", "You asked for a plan", by_hand=True)
    if now.model_switched and not now.chat_only and (handoff := use("model-handoff", "The model was changed")):
        return handoff
    if best := fitting_skills(text, skills.values(), now, max(1, most)):
        return [
            RoutedSkill(skill=m.skill, reason=f"Fits: {', '.join(m.reasons[:3])}", task=m.task if len(best) > 1 else "")
            for m in best
        ]
    if now.recent_error and not now.chat_only and not _SMALL_TALK_RE.match(text.strip().lower()):
        return use("debug-verify", "The last step failed")
    return []


def choose_skill(
    text: str, skills: dict[str, SkillDocument], now: Situation, wanted: str | None = None
) -> RoutedSkill | None:
    """Return the first of the skills to send along with a message, if any fits."""
    return next(iter(choose_skills(text, skills, now, [wanted] if wanted else ())), None)


