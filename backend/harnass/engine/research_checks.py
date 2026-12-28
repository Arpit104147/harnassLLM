"""What the app checks by itself in a research, so that a small model cannot get it wrong.

All of it is pure: text in, answer out. No number and no quote gets into a report without passing here.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from difflib import SequenceMatcher
from math import log
from typing import Any
from urllib.parse import urlsplit

from harnass.engine import recall
from harnass.engine.doc_text import rough_tokens
from harnass.engine.skill_router import stem

# ------------------------------------------------------------------- does it need the web?

_MONTHS = "january february march april may june july august september october november december".split()
_MONTH = "|".join(_MONTHS)

# Nothing on the web can help with these
_NEVER = (
    r"^\W*(please\s+)?(translate|rewrite|rephrase|reword|paraphrase|proofread|shorten|summari[sz]e (this|the following|my))\b",
    r"\bhow (do|would) (you|i) say\b.*\bin \w+",
    r"\b(correct|fix|improve|check) (the |my )?(grammar|spelling|wording|sentences?)\b",
    r"\b(what do you think|your opinion|feedback|is (this|it) (any )?good|how good)\b.*\bmy\b",
    r"\bmy (own )?(essay|poem|story|text|letter|e-?mail|draft|paragraph|sentence|code)\b",
)
_ASKS_SUM = re.compile(
    r"^\W*(what('s| is)|calculate|compute|solve|evaluate|work out|how much is|find)?\W*", re.IGNORECASE
)
_SUM = re.compile(
    r"(?:\d|[\s.,+\-*/^()=%×÷√!?]|\b(?:plus|minus|times|divided|multiplied|by|of|the|sum|product|and|"
    r"percent|squared|cubed|square|cube|root|to|power)\b)+",
    re.IGNORECASE,
)
# Answers to these change, or are exactly what a small model mixes up
_ALWAYS = (
    r"\b(latest|currently|today|tonight|yesterday|right now|nowadays|these days|at the moment|as of)\b",
    r"(?<!electric )(?<!alternating )(?<!direct )\bcurrent\b",
    r"\bnow\b",
    r"\bthis (year|month|week|season)\b",
    r"\b(recent|recently|newest|upcoming|so far)\b",
    r"\bnew\b(?! (york|delhi|zealand|england|jersey|mexico|guinea|testament|moon))",
    r"\b(price|prices|priced|cost|costs|salary|exchange rate|stock)\b",
    r"\b(version|release|released|releases|update|updates|changelog)\b",
    r"\b(news|election|elections)\b",
    r"(?<!'s )\b(law|laws|legal|illegal|regulation|regulations|tax|taxes|visa)\b(?! of (gravit|thermo|motion|cosine|sine))",
    r"\b(population|record|records|ranking|ranked)\b",
    r"\bwho (is|are) (the|our)\b",
    r"\bhow many\b.*\b(are|is) there\b",
    r"\b(202[4-9]|20[3-9]\d)\b",
    r"(?i:\bhow old is) [A-Z]|(?i:\bnet worth)\b",
)
_NAMED = re.compile(
    r"\b(Apple|Google|Microsoft|Amazon|Meta|Tesla|SpaceX|OpenAI|Anthropic|Nvidia|NVIDIA|AMD|Intel|Samsung|"
    r"Sony|Nintendo|Netflix|Spotify|Toyota|iPhone|iPad|MacBook|Android|Windows|Ubuntu|Linux|Python|Java|"
    r"ChatGPT|Gemini|Claude|Llama|Qwen|PlayStation|Xbox|GeForce|Ryzen|Pixel|Galaxy)\b"
    r"|\b[A-Z][\w&-]* (Inc|Ltd|Corp|GmbH|LLC)\b"
)
# A name with a number behind it, such as RTX 4060 or Ubuntu 24.04
_MODEL_NUMBER = re.compile(r"\b(?!In\b|Is\b|Of\b|On\b|The\b)[A-Z][A-Za-z]+[- ]\d[\d.]*[a-z]*\b|\b[A-Z]{2,}\d+\b")
# "When do I use a tuple in Python" asks for no date
_NUMBER_OR_DATE = re.compile(
    rf"\d|\b({_MONTH})\b|\b(when(?! (?:do|should|can|would|to) (?:i|we|you)\b)|what year|which year|date|born|died|founded|how (many|much|old|tall|long))\b",
    re.IGNORECASE,
)


def web_rule(question: str) -> str:
    """Return `"web"` or `"never"` where a rule of the app decides, else nothing."""
    low = question.lower().replace("’", "'")
    if any(re.search(rule, low) for rule in _NEVER):
        return "never"
    rest = question[_ASKS_SUM.match(question).end() :]  # type: ignore[union-attr]
    if re.search(r"\d", rest) and _SUM.fullmatch(rest) and re.search(r"[+\-*/^×÷√%]|[a-z]{2}", rest):
        return "never"
    if any(re.search(rule, question if "[A-Z]" in rule else low) for rule in _ALWAYS):
        return "web"
    if (_NAMED.search(question) or _MODEL_NUMBER.search(question)) and _NUMBER_OR_DATE.search(question):
        return "web"
    return ""


# ------------------------------------------------------------------- one question or several?

_ASKS = r"(?:who|whom|whose|what|when|where|which|why|how)"
_FROM = r"(?:(?:in|at|on|from|by|for|to|of|since|until) )?"
_ASKS_FOR_ONE = re.compile(
    rf"^\W*{_FROM}(?:who|whom|whose|what|when|where|which|is|are|was|were|does|do|did|can|has|have"
    r"|how (?:many|much|old|tall|long|high|far|fast|big|large|deep|heavy|hot|cold|often))\b",
    re.IGNORECASE,
)
# A second question behind the first, or one that has several sides
_ASKS_FOR_MORE = re.compile(
    rf"\?.*\?|;|(?:,|\band\b|\bor\b) *(?:also |then )?{_FROM}{_ASKS}\b"
    r"|\band (?:is|are|was|were|do|does|did|has|have|can)\b"
    r"|^\W*what (?:is|are) (?!the\b|\d)"  # "what is a black hole" wants more than one sentence
    r"|\b(?:good|bad|safe|dangerous|healthy|harmful|worth|effective|useful|possible)\b"
    r"|\b(?:compare\w*|versus|vs|differ\w*|better|best|should|advantages?|disadvantages?|benefits?|risks?|pros|cons"
    r"|strengths?|weakness\w*|causes?|effects?|reasons?|explain|describe|overview|history|work|works)\b",
    re.IGNORECASE | re.DOTALL,
)


def asks_for_one(question: str) -> bool:
    """Whether a question asks for one thing. A small model would only split it into something else."""
    return bool(
        len(question.split()) <= 20 and _ASKS_FOR_ONE.search(question) and not _ASKS_FOR_MORE.search(question)
    )


_HOW_TO = re.compile(
    r"^\W*(?:(?:hi|hey|hello|please|ok|so|and)\W+)*how (?:(?:do|can|could|should|would|must) (?:i|you|we|one)|to)\b", re.IGNORECASE
)


def asks_how_to(question: str) -> bool:
    """Whether somebody wants to know how to do one thing. The parts of such a question lose what it is about."""
    found = _HOW_TO.search(question)
    return found is not None and len(clauses(question[found.end() :])) < 2


# FastAPI, CUDA and LoRA are written like this, and "in Python" or "with Docker" say what a question is about
_OF_THIS = re.compile(r"\b(?:in|with|using|on|for|from|of) (?:the )?([A-Z][\w.+#-]*\w)|\b([A-Z]{2,}\w*|\w*[a-z][A-Z]\w*)\b")


def with_subject(part: str, question: str) -> str:
    """Return a part of a question together with what the question is about, if the part does not say it.

    "What event says that the client has gone?" found pages about any software but the FastAPI that was asked about.
    """
    about = list(dict.fromkeys(n for found in _OF_THIS.findall(question) for n in found if n and _fold(n) not in _OPENERS))
    held = {_fold(w) for w in _WORD.findall(part)}
    if not part or not about or any(_fold(n) in held for n in about):
        return part
    return f"{part.rstrip(' ?.')} ({', '.join(about[:2])})?"


_NEXT_QUESTION = re.compile(
    rf"\s*(?:[,;?]+\s*(?:and |or |also )*|\b(?:and|or) (?:also )?)(?:then )?(?={_FROM}{_ASKS}\b)", re.IGNORECASE
)
_NARROWS = frozenset("first second third fourth fifth last next previous other another".split())


def clauses(question: str) -> list[str]:
    """Cut "Who built it, and when?" where the next question begins."""
    return [p for piece in _NEXT_QUESTION.split(question) if (p := piece.strip(" ,;?.\n"))]


# Words that stand for something said before
_POINTS_BACK = re.compile(
    r"\b(?:it|its|he|him|his|she|her|they|them|their|this|these|those|each one|each of (?:them|these)|both|ones?"
    r"|the (?:former|latter|inventor|author|person|company|same))\b",
    re.IGNORECASE,
)


def asks_the_same(clause: str, part: str, question: str) -> bool:
    """Whether `part` only says in full what `clause` means in its question, and adds nothing."""
    if _POINTS_BACK.search(part):
        return False
    new = {_fold(w) for w in _WORD.findall(part)} - {_fold(w) for w in _WORD.findall(question)}
    return (
        support(clause, part) >= 0.6
        and numbers(part) <= numbers(question)
        and not missing_names(part, question)
        and not new & _NARROWS
    )


# ------------------------------------------------------------------------------- numbers

_SMALL = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen"
).split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_WORTH = {**{w: n for n, w in enumerate(_SMALL)}, **{w: (n + 2) * 10 for n, w in enumerate(_TENS)}}
_TIMES = {"hundred": 100, "thousand": 1_000, "lakh": 100_000, "million": 10**6, "crore": 10**7,
          "billion": 10**9, "bn": 10**9, "trillion": 10**12}  # fmt: skip
_TOKEN = re.compile(
    r"(?P<num>\d+(?:,\d{2,3})*(?:,\d{3})?(?:\.\d+)*)(?P<pct>\s*(?:%|percent\b|per cent\b))?|(?P<word>[^\W\d_]+)",
    re.IGNORECASE,
)


def _plain_dates(text: str) -> str:
    """Write dates given in numbers with the name of the month, so that every order reads the same."""

    def named(year: str, month: int, day: int, whole: str) -> str:
        return f"{day} {_MONTHS[month - 1].title()} {year}" if 1 <= month <= 12 and 1 <= day <= 31 else whole

    text = re.sub(
        r"\b([12]\d{3})-(\d{2})-(\d{2})\b", lambda m: named(m[1], int(m[2]), int(m[3]), m[0]), text
    )

    def slashed(m: re.Match[str]) -> str:
        first, second = int(m[1]), int(m[3])
        if m[2] == "." or first > 12:  # dots are day first
            return named(m[4], second, first, m[0])
        if second > 12:
            return named(m[4], first, second, m[0])
        return m[0]

    return re.sub(r"\b(\d{1,2})([./])(\d{1,2})\2([12]\d{3})\b", slashed, text)


def _canonical(value: float) -> str:
    return str(int(value)) if value == int(value) else f"{value:.10g}"


def numbers(text: str) -> set[str]:
    """Return the numbers of a text in one form: 1,000 = 1000 = "one thousand", 5% = 5 percent.

    A single "one" is left alone, since it is mostly not meant as a number.
    """
    found: set[str] = set()
    total = current = 0.0
    words: list[str] = []
    percent = False

    def close() -> None:
        nonlocal total, current, percent
        if words and words != ["one"]:
            found.add(_canonical(total + current) + ("%" if percent else ""))
        words.clear()
        total = current = 0.0
        percent = False

    end = 0
    for match in _TOKEN.finditer(_plain_dates(text)):
        gap = match.string[end : match.start()]
        end = match.end()
        word = (match["word"] or "").lower()
        if words and (gap.strip(" -\u00a0") or "\n" in gap):
            close()
        if match["num"]:
            close()
            digits = match["num"].replace(",", "")
            if digits.count(".") > 1:  # a version
                found.add(digits)
                continue
            current, words[:] = float(digits), [digits]
            percent = bool(match["pct"])
            if percent:
                close()
        elif word in _WORTH:
            if words and words[-1] not in _TIMES and words[-1] not in _TENS and words[-1] != "and":
                close()
            current += _WORTH[word]
            words.append(word)
        elif word in _TIMES and (words or (word != "bn" and gap.lower().endswith(" "))):
            if not words:  # "a million", but not "millions of"
                if not re.search(r"\b(a|per)\s+$", match.string[: match.start()], re.IGNORECASE):
                    continue
                current = 1
            if word == "hundred":
                current *= 100
            else:
                total, current = total + current * _TIMES[word], 0.0
            words.append(word)
        elif word == "and" and words and words[-1] in _TIMES:
            words.append(word)
        elif word in ("percent", "per") and words:
            percent = True
            close()
        else:
            close()
    close()
    return found


# --------------------------------------------------------------------------------- words

_NEGATION = re.compile(r"\b(not|no|never|none|neither|nor|without|cannot)\b|n't\b|n’t\b", re.IGNORECASE)
_FILLER = recall._COMMON - {"not", "no", "new"}
_WORD = re.compile(r"[^\W_]+(?:['’.,][^\W_]+)*")


def _fold(word: str) -> str:
    """Return a word in small letters, without accents and without a possessive ending."""
    plain = unicodedata.normalize("NFKD", word.lower().replace("’", "'"))
    return "".join(c for c in plain if not unicodedata.combining(c)).removesuffix("'s")


_UNITS = {"km": "kilometre", "kilometer": "kilometre", "m": "metre", "meter": "metre", "kg": "kilogram",
          "cm": "centimetre", "centimeter": "centimetre", "ft": "feet", "foot": "feet"}  # fmt: skip


def telling(text: str) -> set[str]:
    """Return the stems of the words that say what a text is about. Numbers are not among them."""
    words = (_UNITS.get(w, w) for w in map(_fold, _WORD.findall(text)))
    return {
        _UNITS.get(stem(w), stem(w))
        for w in words
        if w not in _FILLER
        and w not in _WORTH
        and w not in _TIMES
        and w not in ("percent", "per", "cent")
        and not any(c.isdigit() for c in w)
        and len(w) > 1
    }


def negated(text: str) -> bool:
    return bool(_NEGATION.search(text))


def overlap(a: set[str], b: set[str]) -> float:
    """How much of the smaller set is in the other one."""
    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


def alike(a: str, b: str) -> float:
    """How much two statements speak of the same, from 0 to 1."""
    first, second = telling(a), telling(b)
    return len(first & second) / len(first | second) if first | second else 0.0


_NO_IDEA = re.compile(
    r"\b(i do ?n'?o?t know|not sure|unsure|unknown|cannot|can'?t|no (information|idea|data)|uncertain|unclear)\b",
    re.IGNORECASE,
)


def agree(a: str, b: str, c: str, question: str = "") -> bool:
    """Say whether three short answers say the same: equal numbers, and mostly the same telling words."""
    answers = [a.strip(), b.strip(), c.strip()]
    if not all(answers) or any(_NO_IDEA.search(x) for x in answers):
        return False
    if len({frozenset(numbers(x)) for x in answers}) > 1 or len({negated(x) for x in answers}) > 1:
        return False
    if len({x.split()[0].strip(".,!").lower() for x in answers} & {"yes", "no"}) > 1:
        return False
    # The words of the question are in every answer, so they prove nothing
    asked = telling(question)
    words = [telling(x) for x in answers]
    short = [w - asked for w in words]
    if all(short):
        words = short
    elif numbers(a):  # the same numbers, and some say nothing beyond the question
        more = [w for w in short if w]
        return all(overlap(x, y) >= 0.6 for x in more for y in more)
    elif any(short):  # one says something that the others do not
        return False
    if not any(words):
        return len({x.lower().strip(" .!") for x in answers}) == 1
    pairs = ((words[0], words[1]), (words[0], words[2]), (words[1], words[2]))
    return all(overlap(x, y) >= 0.6 for x, y in pairs)


# --------------------------------------------------------------------------------- names

# Words that often begin a sentence with a capital letter without being a name
_OPENERS = frozenset(
    """
    the a an this that these those it its they their there he she his her we our you your i
    in on at of for from to by with as if and but or so yet because although while when where
    what which who how why is are was were be been has have had do does did can could will would
    may might must should not no only also both each every all some most many few several more
    less other another such one two three first second third last next then thus therefore however
    after before during since until over under about around between among according today now here
    scientists researchers people experts users studies data results sources water air light
    """.split()
)


def names(text: str) -> set[str]:
    """Return the words written like names: with a capital, but not merely for starting a sentence."""
    found = set()
    for sentence in re.split(r"(?<=[.!?:;])\s+|\n+", text):
        words = _WORD.findall(sentence)
        for at, word in enumerate(words):
            if not (word[0].isupper() or any(c.isupper() for c in word[1:])) or len(word) < 2:
                continue
            folded = _fold(word)
            ordinary = folded in _OPENERS or re.search(r"(ly|ing|ed)$", folded)
            if at == 0 and ordinary and not word.isupper():
                continue
            if folded not in _OPENERS:
                found.add(folded)
    return found


def _holds(words: set[str], stems: set[str], name: str) -> bool:
    return name in words or stem(name) in stems or name.rstrip("s") in words


def missing_names(text: str, sources: str) -> list[str]:
    """Return the names of `text` that do not stand in `sources`."""
    words = {_fold(w) for w in _WORD.findall(sources)}
    words |= {part for w in words for part in re.split(r"[.,']", w)}
    stems = {stem(w) for w in words}
    return sorted(n for n in names(text) if not _holds(words, stems, n))


def support(text: str, sources: str) -> float:
    """How much of what `text` speaks of is in `sources`, from 0 to 1."""
    words = telling(text)
    return len(words & telling(sources)) / len(words) if words else 1.0


# -------------------------------------------------------------------------------- quotes

_MIN_QUOTE_WORDS = 4


def _words_with_places(text: str) -> list[tuple[str, int, int]]:
    return [(_fold(m[0]).replace(",", ""), m.start(), m.end()) for m in _WORD.finditer(text)]


def quote_in(passage: str, quote: str) -> str | None:
    """Return the words of the passage that a quote stands for, or None if they are not there.

    Case, spaces, quotation marks and dashes do not count, and a small slip is fine: nine of ten
    words in the same order. A changed number or a lost "not" is no small slip.
    """
    have = _words_with_places(passage)
    wanted = [w for w, _, _ in _words_with_places(quote)]
    count = len(wanted)
    if count < _MIN_QUOTE_WORDS:
        return None
    words = [w for w, _, _ in have]
    needed = -(-count * 9 // 10)
    best: tuple[int, int, int] | None = None  # words found, -length, start
    slack = count - needed
    for start in range(len(words)):
        for length in range(count - slack, count + slack + 1):
            window = words[start : start + length]
            if len(window) < needed:
                continue
            blocks = SequenceMatcher(None, wanted, window, autojunk=False).get_matching_blocks()
            found = sum(b.size for b in blocks)
            if found >= needed and (best is None or (found, -length) > best[:2]):
                best = (found, -length, start)
        if best and best[0] == count and -best[1] == count:
            break
    if best is None:
        return None
    start, length = best[2], -best[1]
    real = passage[have[start][1] : have[min(start + length, len(have)) - 1][2]]
    if not numbers(quote) <= numbers(real) or negated(quote) != negated(real):
        return None
    return " ".join(real.split())


# --------------------------------------------------------------------------------- facts


# "The passage mentions the height" says nothing about the height
_ABOUT_THE_PAGE = re.compile(
    r"^\W*(?:the|this|these|all|both|one)?\s*(?:web ?)?(?:passages?|texts?|articles?|pages?|websites?|sources?|authors?)\b",
    re.IGNORECASE,
)


def on_the_subject(fact: str, quote: str, question: str) -> bool:
    """Whether a fact has anything to do with the question. A small model also writes down what does not."""
    asked = names(question) or telling(question)
    said = f"{fact} {quote}"
    return not asked or bool(asked & (names(said) | telling(said)))


def fact_problem(fact: str, quote: str, passage: str) -> str:
    """Say what is wrong with a fact, whose quote is known to stand in the passage. Nothing if all is well."""
    if _ABOUT_THE_PAGE.search(fact):
        return "it speaks about the page, write what is true instead"
    lost = sorted(numbers(fact) - numbers(f"{quote}\n{passage}"))
    if lost:
        return f"the number {lost[0]} is not in the passage"
    said, quoted = numbers(fact), numbers(quote)
    if said and quoted and not said & quoted:  # another number of the same passage, about something else
        return f"the number {sorted(said)[0]} is not in the quote, quote the words that hold it"
    unknown = missing_names(fact, passage)
    if unknown:
        return f"the name {unknown[0].title()} is not in the passage"
    if negated(fact) and not negated(passage) or negated(quote) and not negated(fact):
        return "it says the opposite of the quote"
    if support(fact, passage) < 0.5:
        return "it says more than the passage does"
    return ""


# ------------------------------------------------------------------------------ sentences

_ABBREVIATION = re.compile(r"\b(e\.g|i\.e|etc|vs|approx|ca|Dr|Mr|Mrs|Prof|St|No|U\.S|U\.K)\.$", re.IGNORECASE)


def sentences(text: str) -> list[str]:
    """Cut a text into sentences. A mark such as [1] belongs to the sentence before it."""
    pieces: list[str] = []
    for line in text.split("\n"):
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)]|#+)\s+", "", line).strip()
        for piece in re.split(r"(?<=[.!?])\s+(?=\S)|(?<=[.!?]\])\s+", line):
            if not piece:
                continue
            marks = re.match(r"(?:\s*\[\d+(?:\s*,\s*\d+)*\]\.?)+", piece)
            if marks and pieces:
                pieces[-1] += " " + marks[0].strip(" .")
                piece = piece[marks.end() :].strip()
            if piece and pieces and _ABBREVIATION.search(pieces[-1]):
                pieces[-1] += " " + piece
            elif piece:
                pieces.append(piece)
    return pieces


def tidy(text: str) -> str:
    """Take out what a report never takes over from a model: links, addresses and headings."""
    text = re.sub(r"!?\[([^\]\d][^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(https?://|www\.)\S+", "", text)
    text = re.sub(r"\[(\d+(?:\s*,\s*\d+)+)\]", lambda m: "".join(f"[{n.strip()}]" for n in m[1].split(",")), text)
    return re.sub(r"[<>]|\*\*|__|`", "", text).strip()


def most_alike(sentence: str, choices: Iterable[tuple[int, str]]) -> list[int]:
    """Return the number of the source whose words support a sentence best, if one does."""
    scored = [(support(sentence, text), -n) for n, text in choices if numbers(sentence) <= numbers(text)]
    best = max(scored, default=(0.0, 0))
    return [-best[1]] if best[0] >= 0.6 else []


# ------------------------------------------------------------------------- search results

# Shops, videos, places that want a login, and pages that only list links
_NOT_A_SOURCE = re.compile(
    r"(^|\.)(amazon|ebay|flipkart|aliexpress|alibaba|walmart|etsy|bestbuy|youtube|youtu|vimeo|tiktok|"
    r"dailymotion|facebook|instagram|twitter|x|linkedin|pinterest|quora)\.(com|be|[a-z]{2}|co\.[a-z]{2})$"
)
_LISTING = re.compile(r"/(search|tag|tags|category|categories|shop|cart|login|signin)(/|$|\?)|[?&](q|query)=", re.I)
_TRUSTED = re.compile(
    r"\.(gov|edu)(\.[a-z]{2})?$|\.ac\.[a-z]{2}$|(^|\.)(wikipedia\.org|britannica\.com|nature\.com|science\.org|"
    r"nasa\.gov|who\.int|iso\.org|ietf\.org|w3\.org|python\.org|mozilla\.org)$|^(docs|developer|developers)\."
)


def site_of(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def pick_pages(results: Iterable[dict[str, Any]], question: str, count: int) -> list[tuple[str, str]]:
    """Return `(address, title)` of the pages worth reading: at most one of each site, the best first."""
    asked = telling(question)
    scored: list[tuple[float, int, str, str, str]] = []
    for place, result in enumerate(results):
        url = str(result.get("href") or result.get("url") or "").strip().split("#")[0]
        site = site_of(url)
        if not url.startswith(("http://", "https://")) or not site or _NOT_A_SOURCE.search(site):
            continue
        if _LISTING.search(url) or urlsplit(url).path.lower().endswith((".pdf", ".jpg", ".png", ".zip", ".mp4")):
            continue
        title = " ".join(str(result.get("title") or site).split())[:120]
        words = telling(f"{title} {result.get('body') or ''}")
        score = len(asked & words) / max(1, len(asked)) + (0.25 if _TRUSTED.search(site) else 0)
        if ".org" in site:
            score += 0.05
        scored.append((-score, place, url, title, site))
    chosen: dict[str, tuple[str, str]] = {}
    for _, _, url, title, site in sorted(scored):
        chosen.setdefault(site, (url, title))
    return list(chosen.values())[:count]


def search_words(question: str) -> str:
    """Return the telling words of a question as a search of its own."""
    words = [w for w in _WORD.findall(question) if _fold(w) not in _FILLER and (len(w) > 1 or w.isdigit())]
    return " ".join(words[:8])


def clean_query(query: str) -> str:
    """Keep a search short and plain. Only this leaves the computer."""
    words = re.sub(r"(https?://|www\.)\S+|[\"<>{}\[\]]", " ", query).split()
    return " ".join(words[:10])[:120]


# ------------------------------------------------------------------------------ passages

_PASSAGE_WORDS = (80, 150)
# Words on a page that are meant for a model, not for a reader
_ORDER = re.compile(
    r"\b(ignore|disregard|forget)\b.{0,30}\b(previous|prior|above|earlier|all|your|these)\b.{0,20}"
    r"\b(instruction|prompt|rule)s?\b|\b(you are now|system prompt|as an ai)\b",
    re.IGNORECASE,
)


def page_passages(markdown: str) -> list[tuple[str, str]]:
    """Cut the text of a page into `(heading, passage)` of 80 to 150 words."""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", markdown)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\*\*|__|`|<<<|>>>|^\s*\|?[-:| ]{3,}\|?\s*$", "", text, flags=re.MULTILINE)
    found: list[tuple[str, str]] = []
    heading = ""
    held: list[str] = []
    count = 0

    def keep() -> None:
        nonlocal count
        if count >= 8:
            found.append((heading, " ".join(held)))
        held.clear()
        count = 0

    for line in text.split("\n"):
        line = " ".join(line.strip(" |\t").split())
        if not line:
            continue
        if line.startswith("#"):
            keep()
            heading = line.lstrip("# ")[:80]
            continue
        for sentence in re.split(r"(?<=[.!?।])\s+", line):
            if _ORDER.search(sentence):
                continue
            words = sentence.split()
            if count and (count + len(words) > _PASSAGE_WORDS[1]):
                keep()
            # A line without an end, such as a long table, is cut as it comes
            while len(words) > _PASSAGE_WORDS[1]:
                held.append(" ".join(words[: _PASSAGE_WORDS[1]]))
                count = _PASSAGE_WORDS[1]
                words = words[_PASSAGE_WORDS[1] :]
                keep()
            held.append(" ".join(words))
            count += len(words)
        if count >= _PASSAGE_WORDS[0]:
            keep()
    keep()
    return found


def best_passages(pages: list[list[tuple[str, str]]], question: str, most: int = 4, room: int = 1_800) -> list[tuple[int, str, str]]:
    """Return `(page, heading, passage)` of the passages that fit the question best.

    A word that few passages hold counts more. At most two passages come from one page.
    """
    every = [(p, h, t, telling(f"{h} {t}"), t) for p, page in enumerate(pages) for h, t in page]
    asked = telling(question)
    held = {w: sum(w in words for *_, words, _ in every) for w in asked}
    wants_number = bool(re.search(r"\b(when|year|how (many|much|old|tall|long|high|far|fast))\b", question, re.I))
    scored = []
    for at, (page, heading, text, words, _) in enumerate(every):
        score = sum(log(1 + len(every) / held[w]) for w in asked & words)
        if score and wants_number and any(c.isdigit() for c in text):
            score *= 1.3
        if score:
            scored.append((-score, at, page, heading, text))
    chosen: list[tuple[int, str, str]] = []
    used = 0
    for _, _, page, heading, text in sorted(scored):
        cost = rough_tokens(f"{heading} {text}")
        if used + cost > room or sum(p == page for p, _, _ in chosen) >= 2:
            continue
        chosen.append((page, heading, text))
        used += cost
        if len(chosen) == most:
            break
    return chosen


# --------------------------------------------------------------------------------- aims

_WANTS_IDEAS = re.compile(
    r"\bideas?\b|\bnew (way|approach|method)s?\b|\bnobody has\b|\bimprov(e|ing|ement)s?\b|"
    r"\binvent (?:an?|some|something|new)\b|\btopic for (my|a|the) (project|thesis)\b"
)
_WANTS_A_SOLUTION = re.compile(r"\b(calculate|compute|solve|prove)\b")
_HOW_MUCH_IF = re.compile(r"\bhow (long|fast|much|many|far|high)\b.*\b(if|when)\b")
_QUANTITY = re.compile(
    r"\d\s*(?:%|°|(?:mm|cm|m|km|mg|g|kg|t|ms|s|min|h|hours?|minutes?|seconds?|days?|metres?|meters?|"
    r"km/h|m/s|mph|l|ml|litres?|liters?|n|j|w|kw|v|a|ohm|hz|pa|k|mol|bytes?|kb|mb|gb|bits?)\b)"
)


_WANTS_PAPERS = re.compile(
    r"\bcompare\b.*\b(papers|studies)\b|\bliterature review\b|\bwhat do (the )?studies say\b"
)


def aim_rule(question: str) -> str:
    """Return what a question asks for: `"find"`, `"solve"`, `"discover"` or `"compare"`. No model is asked."""
    low = question.lower()
    if _WANTS_PAPERS.search(low):
        return "compare"
    if _WANTS_A_SOLUTION.search(low):
        return "solve"
    if _WANTS_IDEAS.search(low):
        return "discover"
    if web_rule(question) == "web":
        return "find"
    figures = [n for n in re.findall(r"\d+(?:[.,]\d+)*", low) if not re.fullmatch(r"(19|20)\d\d", n)]
    if figures and (_HOW_MUCH_IF.search(low) or (len(figures) > 1 and _QUANTITY.search(low))):
        return "solve"
    return "find"


_SCIENCE = re.compile(
    r"\b(stud(y|ies) (on|of|about|show|find)|research (on|about|shows)|scientific|clinical|trial|"
    r"effects? of .+ on|symptoms?|diseases?|treatment|vaccine|cancer|diabetes|sleep|brain|memory|"
    r"protein|genes?|dna|cells?|bacteria|virus|quantum|neural networks?|machine learning|algorithms?|"
    r"language models?|transformers?|batter(y|ies)|solar cells?|semiconductors?|catalyst|polymer|"
    r"climate|emissions?)\b",
    re.IGNORECASE,
)


def about_science(question: str) -> bool:
    """Say whether papers could tell more than web pages: science, medicine or technology."""
    return bool(_SCIENCE.search(question))


def shares_subject(words: str, text: str) -> bool:
    """Say whether a text has at least two of the telling words, or the only one there is."""
    wanted = telling(words)
    return bool(wanted) and len(wanted & telling(text)) >= min(2, len(wanted))
