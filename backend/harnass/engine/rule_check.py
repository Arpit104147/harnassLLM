"""Keeps the rules of the user's task, and has the finished work compared with them, one by one.

A weak model plans every rule, builds half of them and then ticks off its files. So the app keeps the
list. When the model says that it is finished, a fresh question shows it only the code and a few
rules, and asks for the line that does each of them. The app looks whether that line is really there.
What is still open goes back to the model in small portions.

Each rule is also a requirement with an id (R1, R2 ...), a status and evidence. A code line, or the model
saying "done", makes it at most implemented. Only something the app ran makes it verified or failed: a
test whose name fits it, a look at the page or a measurement. Other parts give that with `attach_evidence`.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import suppress
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from harnass.engine.compress import REQUIREMENTS_HEAD
from harnass.engine.unused_code import Unused
from harnass.scrubber import SecretScrubber

if TYPE_CHECKING:
    from harnass.engine.checks import CheckResult
    from harnass.storage import WorkspaceLayout

#: A message with fewer rules than this needs no list. Without any points it can also be a story
MIN_RULES = 3
MIN_SENTENCES = 6
_MAX_SENTENCES = 40  # a longer text without points is something to read, and no list of wishes
_MAX_RULES = 90
_GROUP = 8  # rules in one question
_STRICT_GROUP = 4  # and in one of the stricter kind, where every part of a rule gets a line of its own
_PORTION = 5  # open rules in one note to the model
_MAX_TRIES = 2  # how often a rule goes back to the model
_LETTERS_PER_TOKEN = 3.2
_MOST_FACTS = 25
_MIN_QUOTE = 6
_PIECE = 10  # letters that are compared at once when a line was not copied exactly
_NO_LINE = "the app found no line that does it"
# Names as only code has them: `saveBest`, `save_best`, `game.best`, `save(`
_NAME_RE = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+|[a-z$]+[A-Z][\w$]*|[A-Za-z]+_\w+|[A-Za-z_$][\w$]{2,}(?=\()")
_SMALL_TALK = frozenset(
    "ok okay yes yep no hi hello hey thanks thank you please pls and now just go on continue exactly where stopped "
    "ahead keep going carry next proceed do it the rest again resume finish".split()
)
_GO_ON = frozenset("continue go proceed resume finish ahead next keep carry do rest again".split())
_BULLET_RE = re.compile(r"^\s*(?:[-*•–+]|\(?\d{1,3}[.)]|\[[ xX]?\]|[a-z][.)])\s+")
_SENTENCE_END_RE = re.compile(r"(?<=[.!?;])\s+(?=[\"'(\[]?[^\W\d_a-zß-ÿ]|[\"'(\[]?\d)|(?<=[。！？।])\s*")
_SHORT_FORM_RE = re.compile(r"(?:\b(?:e\.g|i\.e|etc|vs|approx|no|nr|max|min|ca|dr|mr|mrs|fig|incl|resp)\.)$", re.I)
_VERDICT_RE = re.compile(
    r"^[\W_]*(\d{1,3})[\W_]*\|[\s*`]*(DONE|MISSING|SKIP)\b[\s*`]*[|:–-]*\s*(.*)$", re.IGNORECASE | re.MULTILINE
)
_PART_RE = re.compile(r"^[\W_]*(\d{1,3})[\W_]*\|[\s*`]*(YES|NO|SKIP)\b[\s*`]*[|:–-]*\s*(.*)$", re.IGNORECASE | re.MULTILINE)
_ASKS_FOR_RULES_RE = re.compile(r"\b(?:rules?|requirements?|task|missing|everything|finish|complete)\b", re.I)

_QUICKLY = (
    "Write one line for each rule, with the number it has above, and nothing else:\n"
    "number | DONE | file | the line of code that does it, copied exactly\n"
    "number | MISSING | what is missing or wrong, in a few words\n"
    "number | SKIP | for a sentence that only names the whole work, that asks for nothing, or that no code can "
    "show, such as how fast it runs\n"
    "A rule is only DONE if the code does all of it. If you cannot find the line, it is MISSING."
)
_CHECK_THESE = (
    "These may be wrong. A stricter look says why, but it can be mistaken. Read the code: if it is right, repair it:"
)
_STRICTLY = (
    "Somebody claims that this work is finished. Find out what is not. Only what the running program really does "
    "counts: code that nothing calls or reads does nothing.\n"
    "Split every rule into its single parts. Write one line for each part, with the number of its rule, and nothing else:\n"
    "number | YES | file | the code that does this part, copied exactly\n"
    "number | NO | what is missing or wrong, in a few words\n"
    "number | SKIP | only for a sentence that names the whole work, that asks for nothing, or that no code can show, "
    "such as how fast it runs"
)

Ask = Callable[[str], Awaitable[str]]

#: What a requirement can be. Only `verified` and `failed` come from something the app ran
STATUSES = ("pending", "implemented", "verified", "failed", "unverified", "blocked")
METHODS = ("test", "browser", "measurement", "code", "none")
RUN = frozenset({"test", "browser", "measurement"})  # what counts as proof
_MOST_EVIDENCE = 6
_EVIDENCE_LETTERS = 200
_MOST_TESTS = 2  # named in one piece of evidence
_TASK_RULES = 6  # requirements given along with one task of a long job
_FILLER = frozenset(
    """the and for are but not you your all any can has have had was were with that this these those from into
    then than when what which who will would should shall must also only just each every some more most very
    its it's our out own one two use used uses using via per test tests spec should does doing done make makes
    there here them they their about after before while where how why page app code file""".split()
)


@dataclass
class Evidence:
    """What showed that a requirement works, or that it does not."""

    method: str  # one of METHODS
    text: str  # a test name and its result, a quoted line, a measured value
    passed: bool
    stale: bool = False  # the code it was about is gone
    number: int = 0  # counted through the whole book, so that it is known what came first


@dataclass
class Rule:
    """One sentence of the task, and as a requirement what is known about it."""

    text: str
    about: str = ""  # the heading above it
    state: str = "open"  # open, done, doubt when only the stricter look says no, or unclear when no code can show it
    why: str = ""  # what is missing, or why it cannot be told
    file: str = ""
    line: str = ""  # the code that does it
    tries: int = 0
    given: bool = False  # it is with the model right now
    seen: bool = False  # it was compared at least once
    turn: int = 0  # the message it came with
    id: str = ""  # R1, R2 ...
    files: list[str] = field(default_factory=list)
    symbols: list[str] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    depends: list[str] = field(default_factory=list)  # ids of other requirements
    concerns: list[str] = field(default_factory=list)
    blocked: str = ""  # why nothing can be done for it now

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Rule:
        """Read a saved rule. Older files lack the newer fields, and newer ones may have more."""
        known = {f.name for f in fields(cls)}
        rule = cls(**{k: v for k, v in data.items() if k in known and k != "evidence"})
        rule.evidence = [Evidence(**{k: v for k, v in e.items() if k in Evidence.__dataclass_fields__}) for e in data.get("evidence", [])]
        return rule

    @property
    def live_evidence(self) -> list[Evidence]:
        return [e for e in self.evidence if not e.stale]

    @property
    def own_status(self) -> str:
        """The status from this rule alone: what ran counts most, the newest of it first."""
        ran = [e for e in self.live_evidence if e.method in RUN]
        if ran:
            return "verified" if ran[-1].passed else "failed"
        if self.blocked:
            return "blocked"
        if self.state == "unclear":
            return "unverified"
        if self.state in ("done", "doubt") or any(e.passed for e in self.live_evidence):
            return "implemented"
        return "pending"

    @property
    def method(self) -> str:
        """How it is known: the newest proof, else the code line, else what was said."""
        live = self.live_evidence
        ran = [e for e in live if e.method in RUN]
        if ran:
            return ran[-1].method
        if self.state == "done" and self.line:
            return "code"
        return live[-1].method if live else "none"


class Note(NamedTuple):
    for_user: str
    for_model: str
    only_hint: bool = False  # nothing is known to be wrong, so the user sees no failed check


def is_small_talk(text: str) -> bool:
    """Return whether a message only says that the work goes on."""
    return not set(re.findall(r"\w+", text.lower())) - _SMALL_TALK


def split_rules(text: str) -> list[Rule]:
    """Cut a message into its single rules: every point of a list, and in it every sentence."""
    text = re.sub(r"(?ms)^\s*```.*?^\s*```\s*$", "", text)
    rules: list[Rule] = []
    about = ""
    for block in _blocks(text):
        plain = _BULLET_RE.sub("", block).strip()
        if plain == block.strip() and len(plain) <= 60 and (plain.isupper() or plain.endswith(":")):
            about = plain.rstrip(":").strip()
            continue
        for sentence in _sentences(plain):
            words = re.findall(r"[^\W\d_]{2,}", sentence)
            enough = len(words) >= 3 or len(re.findall(r"[^\W\d_a-zA-Z]", sentence)) >= 6  # Chinese has no gaps
            if enough and len(sentence) <= 420 and not is_small_talk(sentence):
                rules.append(Rule(sentence, about))
    return rules[:_MAX_RULES]


def _is_list(message: str, found: list[Rule]) -> bool:
    """Whether the rules of a message are worth a list: some points, or enough sentences that are no story."""
    points = sum(bool(_BULLET_RE.match(line)) for line in message.splitlines())
    return len(found) >= MIN_RULES if points >= 2 else MIN_SENTENCES <= len(found) <= _MAX_SENTENCES


def _blocks(text: str) -> list[str]:
    """The points and paragraphs of a text. Lines that only wrap belong together."""
    blocks: list[str] = []
    fresh = True
    for line in text.splitlines():
        if not line.strip():
            fresh = True
            continue
        heading = len(line.strip()) <= 60 and (line.strip().isupper() or line.strip().endswith(":"))
        if fresh or heading or _BULLET_RE.match(line) or not blocks:
            blocks.append(line.strip())
        else:
            blocks[-1] += " " + line.strip()
        fresh = heading
    return blocks


def _sentences(text: str) -> list[str]:
    parts: list[str] = []
    for piece in _SENTENCE_END_RE.split(text):
        if parts and _SHORT_FORM_RE.search(parts[-1]):
            parts[-1] += " " + piece
        else:
            parts.append(piece)
    return [part.strip() for part in parts if part.strip()]


_LISTS = ("files", "later", "made", "page")


@dataclass
class RuleBook:
    """The rules of one chat, on disk, so that they are still there after "continue" and a restart."""

    path: Path
    rules: list[Rule] = field(default_factory=list)
    files: list[str] = field(default_factory=list)  # what was changed since the task began
    later: list[str] = field(default_factory=list)  # shorter messages, which can change a rule
    made: list[str] = field(default_factory=list)  # those of the files that were not there before
    page: list[str] = field(default_factory=list)  # what went wrong when a page was opened last
    # What the app found itself for the present comparison. Not kept
    facts: str = field(default="", repr=False)
    dead: dict[str, str] = field(default_factory=dict, repr=False)

    @classmethod
    def load(cls, path: Path) -> RuleBook:
        with suppress(OSError, ValueError, TypeError, KeyError):
            data = json.loads(path.read_text("utf-8"))
            rules = [Rule.from_dict(rule) for rule in data["rules"]]
            book = cls(path, rules, data["files"], data["later"], data.get("made", data["files"]), data.get("page", []))
            book._give_ids()
            return book
        return cls(path)

    @staticmethod
    def path_of(layout: WorkspaceLayout, session_id: str) -> Path:
        """Where the rules of a session are kept, next to its messages."""
        return layout.sessions_dir / session_id / "rules.json"

    def _give_ids(self) -> None:
        """Give every rule without one the next id."""
        last = max((int(r.id[1:]) for r in self.rules if re.fullmatch(r"R\d+", r.id)), default=0)
        for rule in self.rules:
            if not rule.id:
                last += 1
                rule.id = f"R{last}"

    @property
    def last_proof(self) -> int:
        """The number of the newest evidence. Everything that comes later has a higher one."""
        proofs = [proof for rule in self.rules for proof in rule.evidence]
        last = max((proof.number for proof in proofs), default=0)
        for proof in proofs:
            if not proof.number:
                last = proof.number = last + 1
        return last

    def save(self) -> None:
        _ = self.last_proof  # gives new evidence its number
        with suppress(OSError):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            data = {"rules": [asdict(rule) for rule in self.rules]} | {k: getattr(self, k) for k in _LISTS}
            self.path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    def take(self, message: str, turn: int = 0) -> None:
        """Read a new message of the user: a task brings rules, and "continue" gives the open ones new tries."""
        if turn:  # a message that was changed and sent again takes the place of the old one
            self.rules = [rule for rule in self.rules if rule.turn < turn]
        found = split_rules(message)
        known = {rule.text for rule in self.rules}
        if _is_list(message, found):
            if not self.open:  # the task before is finished, so this one stands for itself
                self.rules, self.files, self.later, self.made, self.page = [], [], [], [], []
                known = set()
            for rule in found:
                rule.turn = turn
            self.rules += [rule for rule in found if rule.text not in known]
            self._give_ids()
        elif self.rules:
            if self.goes_on(message):
                for rule in self.open:
                    rule.tries = 0
            if not is_small_talk(message):
                self.later = [*self.later, SecretScrubber.scrub(message.strip())[:500]][-8:]
        else:
            return
        self.save()

    @staticmethod
    def goes_on(message: str) -> bool:
        """Return whether the user wants the task to be finished, and nothing new. "ok, thanks" is not that."""
        words = set(re.findall(r"\w+", message.lower()))
        return (is_small_talk(message) and bool(words & _GO_ON)) or bool(_ASKS_FOR_RULES_RE.search(message))

    @property
    def open(self) -> list[Rule]:
        return [rule for rule in self.rules if rule.state == "open"]

    @property
    def doubtful(self) -> list[Rule]:
        return [rule for rule in self.rules if rule.state == "doubt"]

    @property
    def active(self) -> bool:
        """Return whether there is still something the model may try. What is only in doubt goes to it once."""
        return any(rule.tries < _MAX_TRIES for rule in self.open) or any(not rule.tries for rule in self.doubtful)

    @property
    def waiting(self) -> bool:
        """Return whether the model has rules that were not compared since."""
        return any(rule.given for rule in (*self.open, *self.doubtful))

    def note_files(self, names: Iterable[str], made: Iterable[str] = ()) -> None:
        """Keep which files belong to the task. At once, because a message can end at any step."""
        files, own = sorted({*self.files, *names}), sorted({*self.made, *made})
        if (files, own) != (self.files, self.made):
            self.files, self.made = files, own
            self.save()

    def note_page(self, mistakes: list[str]) -> None:
        """Keep what went wrong when a page was opened, or that nothing did."""
        if mistakes != self.page:
            self.page = mistakes
            self.save()

    # ------------------------------------------------------------------ comparing

    def due(self, root: Path) -> list[Rule]:
        """Everything that was never compared, what the model just worked on, and done rules whose line is gone."""
        done_in = {rule.file for rule in self.rules if rule.state == "done"}
        texts = "\0".join(_squeeze(_read(root / name)) for name in {*self.files, *done_in})
        for rule in self.rules:
            if rule.state == "done" and _squeeze(rule.line)[:60] not in texts:
                rule.state, rule.seen = "open", False
                for proof in rule.evidence:  # it was about code that is not there any more
                    proof.stale = True
        return [rule for rule in self.rules if rule.state in ("open", "doubt") and (rule.given or not rule.seen)]

    async def compare(
        self, root: Path, ask: Ask, tokens: int, every: Iterable[str] = (), unused: Iterable[Unused] = (), strict: bool = False
    ) -> AsyncIterator[int]:
        """Ask about all rules that are due, a few at a time. Yields how many are through.

        `every` names all code files of the project. If they fit, the model sees the whole project.
        With `strict`, what counts as done is looked at once more, part by part. A weak model is far too
        kind at the first look. Its second one finds nearly all of that, but also doubts what is fine.
        """
        nothing_uses = list(unused)
        self.dead = {item.name: item.what for item in nothing_uses if item.surely}
        self.facts = "".join(f"\n- {item}" for item in nothing_uses[:_MOST_FACTS])
        due = self.due(root)
        shown, code = self._code(root, int(tokens * _LETTERS_PER_TOKEN), every)
        if not shown:
            return
        texts = {name: _squeeze(text) for name, text in shown.items()}
        through = 0
        doubtful: list[Rule] = []
        for start in range(0, len(due), _GROUP):
            group = due[start : start + _GROUP]
            verdicts = self._verdicts(await ask(self._question(code, group)), group)
            if not verdicts and start == 0:
                return  # this model does not understand the question, so better say nothing
            for rule in group:
                if not self._read_verdict(rule, verdicts.get(self._number(rule)), texts):
                    doubtful.append(rule)
            self.save()
            through += len(group)
            yield through - len(doubtful)
        # A weak model skips some, or names a line that is not there. It gets one more try for these
        for start in range(0, len(doubtful), _GROUP):
            group = doubtful[start : start + _GROUP]
            verdicts = self._verdicts(await ask(self._question(code, group, again=True)), group)
            for rule in group:
                self._read_verdict(rule, verdicts.get(self._number(rule)), texts)
            self.save()
            yield through - len(doubtful) + start + len(group)
        claimed = [rule for rule in due if rule.state == "done"] if strict else []
        for start in range(0, len(claimed), _STRICT_GROUP):
            group = claimed[start : start + _STRICT_GROUP]
            answer = await ask(self._question(code, group, strict=True))
            for number, why in self._refused(answer).items():
                if rule := next((r for r in group if self._number(r) == number), None):
                    rule.state, rule.why = "doubt", why
            self.save()
            yield through

    @staticmethod
    def _refused(answer: str) -> dict[int, str]:
        """The first part of each rule that the stricter look did not find."""
        found: dict[int, str] = {}
        for part in _PART_RE.finditer(answer):
            if part[2].upper() == "NO":
                found.setdefault(int(part[1]), part[3].strip(" |")[:300])
        return found

    def _number(self, rule: Rule) -> int:
        """Counted through the whole task, so that the numbers of two questions are never the same."""
        return next(at for at, known in enumerate(self.rules, 1) if known is rule)

    def _verdicts(self, answer: str, group: list[Rule]) -> dict[int, tuple[str, str]]:
        """The first verdict for each rule. Some models begin to count again further down."""
        said: dict[int, tuple[str, str]] = {}
        for found in _VERDICT_RE.finditer(answer):
            said.setdefault(int(found[1]), (found[2].upper(), found[3].strip()))
        numbers = [self._number(rule) for rule in group]
        from_one = range(1, len(group) + 1)
        complete = said.keys() == set(from_one)
        if numbers != list(from_one) and (complete or not said.keys() & set(numbers)):
            return {number: said[at] for at, number in enumerate(numbers, 1) if at in said}  # it counted from one
        return {number: verdict for number, verdict in said.items() if number in numbers}

    def _read_verdict(self, rule: Rule, said: tuple[str, str] | None, texts: dict[str, str]) -> bool:
        """Note what was said about a rule. Returns whether it can be believed."""
        rule.seen, rule.given = True, False
        verdict, words = said or ("SKIP", "no answer")
        words = words.strip(" |")
        if verdict == "MISSING":
            rule.state, rule.why = "open", words[:240]
        elif verdict == "SKIP":
            rule.state, rule.why = "unclear", words[:160]
        else:
            file, _, line = words.partition("|")
            file = file.strip(" `*")
            if file not in texts:  # the name of the file was left out, and the line can hold a | itself
                file, line = "", words
            line = line.strip().strip("`")
            home = _home_of(line, texts, file)
            if not home:
                rule.state, rule.why = "open", _NO_LINE
                return False
            if dead := next((what for name, what in self.dead.items() if re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", line)), ""):
                rule.state, rule.why = "open", f"the code is there, but {dead}"
                return True
            rule.state, rule.why, rule.file, rule.line = "done", "", home, line[:300]
            rule.files = list(dict.fromkeys([*rule.files, home]))[-8:]
            rule.symbols = list(dict.fromkeys([*rule.symbols, *_NAME_RE.findall(line)]))[-8:]
        return said is not None

    def _question(self, code: str, group: list[Rule], again: bool = False, strict: bool = False) -> str:
        lines = [f"{self._number(r)}. {f'{r.about}: ' if r.about else ''}{r.text}" for r in group]
        later = "".join(f"\n- {text}" for text in self.later)
        changed = f"\n\nLater the user also wrote this. It counts more than the rules:{later}" if later else ""
        first = (
            "You were asked about these rules before. There was no answer, or the line of code you named is not in the "
            "code above. Look again.\n"
            if again
            else ""
        )
        beginning = (
            "You check finished work against the task. Somebody else wrote this code. Do not trust names and "
            "comments, look at what the code really does.\n\n"
        )
        facts = f"\n\nThe app read all scripts of the page. This is there, but it does nothing:{self.facts}" if self.facts else ""
        rules = "\n".join(lines)
        return f"{beginning}{code}{changed}{facts}\n\n{first}Rules of the task:\n{rules}\n\n{_STRICTLY if strict else _QUICKLY}"

    def _code(self, root: Path, room: int, every: Iterable[str] = ()) -> tuple[dict[str, str], str]:
        """All files of a small project, or else those that were changed. The same text for every question."""
        shown: dict[str, str] = {}
        left_out: list[str] = []
        whole = [name for name in every if (root / name).is_file()]
        names = whole if whole and sum((root / n).stat().st_size for n in whole) <= room else self.files
        for name in sorted(names, key=lambda n: (_is_test(n), n)):
            text = SecretScrubber.scrub(_read(root / name))
            if not text.strip():
                continue
            if len(text) > room:
                left_out.append(name)
                continue
            room -= len(text)
            shown[name] = text
        parts = [f"=== {name}\n{text.rstrip()}" for name, text in shown.items()]
        if left_out:
            parts.append(f"Not shown: {', '.join(left_out)}. If a rule can be done there, write SKIP.")
        return shown, "\n\n".join(parts)

    # ------------------------------------------------------------------ what comes out of it

    def next_note(self) -> Note | None:
        """Give the model the next open rules, or nothing when none is left that it may still try."""
        # What is surely missing comes first, then what the app could not find, and what is only in doubt at the end
        left = sorted((r for r in self.open if r.tries < _MAX_TRIES), key=lambda r: (r.tries, r.why == _NO_LINE))
        left += [rule for rule in self.doubtful if not rule.tries]
        portion = left[:_PORTION]
        if not portion:
            return None
        for rule in portion:
            rule.tries += 1
            rule.given = True
        self.save()
        sure = [f"- {r.text}" + (f" ({r.why})" if r.why else "") for r in portion if r.state == "open"]
        unsure = [f"- {r.text} ({r.why})" for r in portion if r.state == "doubt"]
        rest = len(left) - len(portion)
        more = f" {rest} more follow after these." if rest else ""
        return Note(
            self.for_user,
            "\n\n".join(
                (
                    "The app compared your work with the task, rule by rule.",
                    *(["These rules are missing or wrong:\n" + "\n".join(sure)] if sure else []),
                    *([f"{_CHECK_THESE}\n" + "\n".join(unsure)] if unsure else []),
                    f"Do them now, one after the other, and change the code.{more} "
                    "If one of them is done already, name the file and the line.",
                )
            ),
        )

    # ------------------------------------------------------------------ the requirements, for others

    def find(self, rule_id: str) -> Rule | None:
        return next((rule for rule in self.rules if rule.id == rule_id), None)

    def status_of(self, rule: Rule) -> str:
        """The status of a requirement. One that waits for another that failed or is blocked is blocked too."""
        own = rule.own_status
        if own in ("verified", "failed", "blocked"):
            return own
        for other in filter(None, map(self.find, rule.depends)):
            if other is not rule and other.own_status in ("failed", "blocked"):
                return "blocked"
        return own

    def attach_evidence(self, rule_id: str, method: str, evidence: str, passed: bool) -> bool:
        """Note what showed whether a requirement works. Returns whether there is such a requirement.

        Only `test`, `browser` and `measurement` can verify one, or make it fail. `code` and `none`, such as
        the model saying that it is done, make it at most implemented.
        """
        rule = self.find(rule_id)
        if rule is None:
            return False
        proof = Evidence(method if method in METHODS else "none", _one_line(evidence, _EVIDENCE_LETTERS), bool(passed))
        rule.evidence = [*rule.evidence, proof][-_MOST_EVIDENCE:]
        self.save()
        return True

    def attach_browser(self, asserts: dict[str, bool]) -> list[str]:
        """Link browser asserts to the requirements they are about, as with test names. Returns the ids it changed.

        An assert is about a requirement when its code names the id (a comment such as `/* R2 */`). With only two of
        its words, beside the names of the page's own functions, it supports the requirement but cannot decide it.
        One that reads nothing from the page proves nothing.
        """
        changed: list[str] = []
        telling = {code: passed for code, passed in asserts.items() if checks_something(code)}
        for rule in self.rules:
            named = [(code, passed) for code, passed in telling.items() if _names_rule(rule, code)]
            fitting = named or [(code, passed) for code, passed in telling.items() if _has_its_words(rule, code)]
            if not fitting:
                continue
            bad = [code for code, passed in fitting if not passed]
            code = bad[0] if bad else fitting[-1][0]
            text = f"Browser assert {'failed' if bad else 'passed'}: {code}"
            proof = Evidence("browser" if named else "none", _one_line(text, _EVIDENCE_LETTERS), not bad)
            rule.evidence = [*rule.evidence, proof][-_MOST_EVIDENCE:]
            changed.append(rule.id)
        if changed:
            self.save()
        return changed

    def block(self, rule_id: str, why: str) -> bool:
        """Say that nothing can be done for a requirement now, and why. An empty reason takes it back."""
        rule = self.find(rule_id)
        if rule is not None:
            rule.blocked = _one_line(why, _EVIDENCE_LETTERS)
            self.save()
        return rule is not None

    def note_blocked(self, waiting: Iterable[tuple[str, str]]) -> None:
        """Take over from a long job what cannot be done now.

        `waiting` says of each unfinished task what it is about, and why it cannot start, or nothing. A requirement is
        blocked when nothing was done for it yet and only such tasks are left for it.
        """
        tasks, changed = [(_words(about), why) for about, why in waiting], False
        for rule in self.rules:
            reasons = [why for words, why in tasks if _is_about(rule, words)]
            before, rule.blocked = rule.blocked, ""
            if reasons and all(reasons) and rule.own_status == "pending":
                rule.blocked = _one_line(reasons[0], _EVIDENCE_LETTERS)
            changed = changed or rule.blocked != before
        if changed:
            self.save()

    def go_back(self, root: Path, start: int, until: int | None = None) -> dict[str, list[int]]:
        """The files are as they were when the evidence number `start` was the newest, so what came later counts no more.

        With `until` they are as they were a little later, and the evidence up to that number counts again.
        Returns the numbers of what stopped counting, by requirement, for `count_again`.
        """
        gone: dict[str, list[int]] = {}
        until = start if until is None else until
        _ = self.last_proof
        for rule in self.rules:
            for proof in rule.evidence:
                if proof.number > until and not proof.stale:
                    proof.stale = True
                    gone.setdefault(rule.id, []).append(proof.number)
                elif start < proof.number <= until:
                    proof.stale = False
        self.due(root)  # a line of code that is not there any more proves nothing either
        self.save()
        return gone

    def count_again(self, gone: dict[str, list[int]]) -> None:
        """Take `go_back` back, because the files are there again."""
        for rule in self.rules:
            for proof in rule.evidence:
                if proof.number in gone.get(rule.id, ()):
                    proof.stale = False
        self.save()

    def attach_test_run(self, root: Path, result: CheckResult, files: Iterable[str] = ()) -> list[str]:
        """Link a run of the tests to the requirements whose words a test name has. Returns the ids it changed.

        A linked test that fails makes a requirement fail. One that passed verifies it. Which tests passed is
        only known for the test files of the task, and only when the run named all failures.
        """
        if not result.ran or not self.rules:
            return []
        failing = list(result.failing)
        known_failures = result.ok or bool(failing)
        found = [] if not known_failures else _tests_in(root, [n for n in dict.fromkeys([*self.files, *files]) if _is_test(n)])
        passed = [(file, name) for file, name in found if not any(_same_test(name, f) for f in failing)]
        failed = [(f.split("::")[0] if "::" in f else "", f) for f in failing]
        changed: list[str] = []
        for rule in self.rules:
            bad = [(file, name) for file, name in failed if _fits(rule, name)]
            good = [] if bad else [(file, name) for file, name in passed if _fits(rule, name)]
            if not (bad or good):
                continue
            if bad:
                error = next((result.errors[name] for _, name in bad if name in result.errors), result.first_error)
                last = error.strip().rsplit("\n", 1)[-1] if error.strip() else ""
                text = f"{_names(bad)} failed" + (f": {last}" if last else "")
            else:
                text = f"{_names(good)} passed"
            rule.evidence = [*rule.evidence, Evidence("test", _one_line(text, _EVIDENCE_LETTERS), not bad)][-_MOST_EVIDENCE:]
            rule.files = list(dict.fromkeys([*rule.files, *(file for file, _ in bad or good if file)]))[-8:]
            changed.append(rule.id)
        if changed:
            self.save()
        return changed

    def checklist(self) -> list[dict[str, Any]]:
        """Every requirement as the interface shows it."""
        items = []
        for rule in self.rules:
            proofs = [{"method": e.method, "text": e.text, "passed": e.passed} for e in rule.live_evidence]
            if rule.state == "done" and rule.line and not any(e.method == "code" for e in rule.live_evidence):
                proofs.insert(0, {"method": "code", "text": _one_line(f"{rule.file}: {rule.line}", _EVIDENCE_LETTERS), "passed": True})
            concerns = [c for c in dict.fromkeys([*rule.concerns, rule.why, rule.blocked]) if c]
            items.append(
                {
                    "id": rule.id,
                    "text": rule.text,
                    "about": rule.about,
                    "status": self.status_of(rule),
                    "method": rule.method,
                    "files": rule.files or ([rule.file] if rule.file else []),
                    "symbols": rule.symbols,
                    "evidence": proofs,
                    "depends": rule.depends,
                    "concerns": concerns,
                }
            )
        return items

    def card(self) -> str:
        """The requirements in a few lines, for a summary of the chat: the user's words of all that is not verified."""
        if not self.rules:
            return ""
        lines, verified = [], []
        for rule in self.rules:
            status = self.status_of(rule)
            if status == "verified":
                verified.append(rule.id)
            else:
                lines.append(f"- {rule.id} [{status}] {rule.text}")
        if verified:
            lines.append(f"- Verified: {', '.join(verified)}")
        return f"{REQUIREMENTS_HEAD}\n" + "\n".join(lines)

    def relevant(self, about: str, last: bool = False) -> list[Rule]:
        """The requirements that one task of a long job is about, which are not verified. The last task gets all."""
        words = _words(about)
        left = [rule for rule in self.rules if self.status_of(rule) != "verified"]
        fit = [rule for rule in left if _is_about(rule, words)]
        return (fit + [rule for rule in left if rule not in fit]) if last else fit

    def for_task(self, about: str, last: bool = False, shown: str = "") -> str:
        """Those requirements in the user's words. What is in `shown` already, such as the job's description, is left out."""
        seen = _squeeze(shown)
        chosen = [rule for rule in self.relevant(about, last) if _squeeze(rule.text) not in seen]
        if not chosen:
            return ""
        lines = [f"- {rule.id}: {rule.text}" for rule in chosen[:_TASK_RULES]]
        return "Requirements of the user that belong to this, in their words:\n" + "\n".join(lines)

    def take_goal(self, goal: str) -> None:
        """Keep the rules of a long job's description. What was known about the same sentence stays."""
        found = split_rules(goal)
        if not _is_list(goal, found) or {r.text for r in found} <= {r.text for r in self.rules}:
            return
        old = {rule.text: rule for rule in self.rules}
        self.rules = [old.get(rule.text, rule) for rule in found]
        for at, rule in enumerate(self.rules, 1):
            rule.id = f"R{at}"
        self.save()

    @property
    def for_user(self) -> str:
        done, open_ones, doubtful = sum(r.state == "done" for r in self.rules), len(self.open), len(self.doubtful)
        unclear = len(self.rules) - done - open_ones - doubtful
        text = f"Compared with your task: {done} of {len(self.rules)} rules are done"
        if open_ones:
            text += f", {open_ones} missing"
        if doubtful:
            text += f", {doubtful} in doubt"
        return text + (f", {unclear} cannot be seen in the code" if unclear else "")

    @property
    def still_open(self) -> str:
        """The last word to the user when the model could not do all of them."""
        names = [rule.text if len(rule.text) <= 90 else rule.text[:88].rsplit(" ", 1)[0] + " …" for rule in self.open]
        more = f" And {len(names) - 5} more." if len(names) > 5 else ""
        return f"{len(names)} of {len(self.rules)} rules of your task are still open: {' '.join(names[:5])}{more}"


_TEST_NAME_RES = (
    re.compile(r"^\s*(?:async\s+)?def\s+(test\w*)\s*\(", re.M),  # Python
    re.compile(r"\b(?:it|test)(?:\.\w+)?\(\s*(['\"`])(.+?)\1"),  # JavaScript
    re.compile(r"^func\s+(Test\w+)\s*\(", re.M),  # Go
    re.compile(r"#\[test\]\s*(?:#\[[^\]]*\]\s*)*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)"),  # Rust
)


def _one_line(text: str, most: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= most else text[: most - 2].rsplit(" ", 1)[0] + " …"


def _words(text: str) -> set[str]:
    """The words that say what something is about: `saveBest` and `save_best` both give save and best."""
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    found = set()
    for word in re.findall(r"[^\W\d_]{3,}", spaced.lower()):
        if word.endswith("ies") and len(word) > 4:
            word = word[:-3] + "y"
        elif word.endswith("s") and not word.endswith("ss") and len(word) > 3:
            word = word[:-1]
        if word not in _FILLER:
            found.add(word)
    return found


def _is_about(rule: Rule, words: set[str]) -> bool:
    """Whether a task with these words is about a requirement."""
    own = _words(rule.text)
    return len(own & words) >= max(1, min(2, len(own)))


def _short_test(name: str) -> str:
    return re.split(r"::| > ", name)[-1].strip()


def _same_test(found: str, failing: str) -> bool:
    short = _short_test(found)
    return short == _short_test(failing) or (len(short) > 4 and short in failing)


# Words of nearly every browser assert, which say nothing about what it checks
_DOM_WORDS = frozenset(
    """document window query selector get element elements text content inner outer length value style computed
    class list contain contains true false null undefined number string json parse html node child children attribute
    dataset trim include math round width height""".split()
)


# Names in a script that do not come from the page
_OF_THE_LANGUAGE = frozenset(
    """true false null undefined NaN Infinity void typeof instanceof in of new delete return const let var if else async await
    function Math Number String Boolean Array Object JSON parseInt parseFloat""".split()
)
_QUOTED_OR_COMMENT_RE = re.compile(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|/\*.*?\*/|//[^\n]*", re.DOTALL)
_ALWAYS_TRUE_RE = re.compile(r"\|\|\s*(?:true|1)\s*(?:$|[)&|;])|(?:^|[(&|])\s*(?:true|1)\s*\|\|")


def checks_something(code: str) -> bool:
    """Whether a browser assert reads something from the page. `true` and `1 + 1 === 2` prove nothing."""
    bare = _QUOTED_OR_COMMENT_RE.sub(lambda found: "''" if found[0][0] in "'\"" else " ", code)
    names = {name for name in re.findall(r"(?<![\w$.])[A-Za-z_$][\w$]*", bare)}
    return bool(names - _OF_THE_LANGUAGE) and not _ALWAYS_TRUE_RE.search(bare)


def _names_rule(rule: Rule, code: str) -> bool:
    return bool(rule.id) and re.search(rf"(?<![A-Za-z0-9]){re.escape(rule.id)}(?![0-9])", code) is not None


def _has_its_words(rule: Rule, code: str) -> bool:
    return len((_words(code) - _DOM_WORDS) & _words(rule.text)) >= 2


def _fits(rule: Rule, test: str) -> bool:
    """Whether a test is about this requirement: it names its id, or has two of its words."""
    name = _short_test(test)
    if rule.id and re.search(rf"(?<![A-Za-z0-9]){re.escape(rule.id)}(?![0-9])", name, re.I):
        return True
    return len(_words(name) & _words(rule.text)) >= 2


def _names(tests: list[tuple[str, str]]) -> str:
    names = [_short_test(name) for _, name in tests[:_MOST_TESTS]]
    more = f" and {len(tests) - _MOST_TESTS} more" if len(tests) > _MOST_TESTS else ""
    return "Test " + ", ".join(names) + more if len(tests) == 1 else "Tests " + ", ".join(names) + more


def _tests_in(root: Path, names: list[str]) -> list[tuple[str, str]]:
    """The tests in these files: their file and name."""
    found = []
    for name in names:
        text = _read(root / name)
        for pattern in _TEST_NAME_RES:
            found += [(name, match[match.lastindex or 0]) for match in pattern.finditer(text)]
    return found


def _home_of(line: str, texts: dict[str, str], file: str = "") -> str:
    """Return the file that holds this line. Weak models join lines, shorten them, or only name the functions."""
    quote = _squeeze(line)[:400]
    if len(quote) < _MIN_QUOTE:
        return ""
    places = [file, *(name for name in texts if name != file)] if file else list(texts)
    if exact := next((name for name in places if quote[:60] in texts[name]), ""):
        return exact
    pieces = [quote[at : at + _PIECE] for at in range(max(len(quote) - _PIECE + 1, 0))]
    names = set(_NAME_RE.findall(line))
    for name in places:
        text = texts[name]
        if pieces and sum(piece in text for piece in pieces) >= len(pieces) * 0.6:
            return name
        if len(names) >= 2 and all(known in text for known in names):
            return name
    return ""


def _squeeze(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _read(path: Path) -> str:
    try:
        return path.read_text("utf-8", "replace")
    except OSError:
        return ""


def _is_test(name: str) -> bool:
    return bool(re.search(r"(?:^|[/._-])tests?(?:[/._-]|$)|\.spec\.", name))
