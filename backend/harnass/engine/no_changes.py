"""Tell whether the user wants no file changed at all.

"Explain the bug, don't change anything" says so. But the same words are in many orders: "a sorted copy without changing
the list" says what a function does, and "don't touch the header" what has to stay as it is. A small model does what its
skill says. So when such a wish is missed, it changes files, and when an order is taken for one, it only explains.
"""

from __future__ import annotations

import re
from collections.abc import Sequence


def _pattern(text: str) -> re.Pattern[str]:
    """A space also stands for a line break, because a sentence may go on in the next line."""
    return re.compile(text.replace(" ", r"\s"))


# What is said and not built
_ANSWER = (
    r"(?:plans?|reports?|overview|summary|summaries|explanations?|comparisons?|analysis|proposals?|estimates?|audits?|reviews?|suggestions?|recommendations?"
    r"|ideas?|notes?|descriptions?|feedback|opinions?|assessment|evaluation|thoughts?|outline|breakdown|walkthrough|critique|diagnos[ei]s|advice|tips)"
)
_NO_THING = r"(?!(?:function|script|program|page|component|class|method|button|app|tool|command|endpoint|table|test|that|which|to|for|with|and)\b)"

# ---------------------------------------------------------------- words that forbid a change

_NOT = r"(?:do ?n[o']?t|dont)"
_CHANGE = r"(?:change|changing|(?:edit|touch|modify|alter)(?:ing)?)"
_FORBIDS_RE = _pattern(
    rf"\b(?:(?P<without>without(?: you| u)?) {_CHANGE}|(?P<never>never) {_CHANGE}"
    rf"|(?:{_NOT}|(?:i )?{_NOT} want (?:you|u) to|avoid|(?:you|u) (?:must|should|may|can|shall)(?: ?not|n't)) (?:\w+,? (?:(?:or|and) )?){{0,2}}?{_CHANGE}"
    rf"|{_NOT} (?:make|do)(?: any| code| file)* (?:changes|edits|modifications)"
    rf"|(?P<noun>(?:(?:make )?no|without(?: you| u)?|(?:i )?{_NOT} want)(?: any| making| file|(?P<code> code))* (?:changes|edits|modifications?|alterations)"
    r"|change nothing|nothing (?:should|shall|must|may|can) (?:be )?(?:changed?|edited|touched|modified|altered))"
    r"|(?:leave|keep) (?:it|them|(?P<all>everything)|(?:the|this|my|all|these)(?: \w+)? (?:files?|code|project))"
    r" (?P<left>as (?:it is|they are|is)|the way (?:it is|they are)|in (?:its|their) current state|alone|untouched|unchanged)"
    r"|(?:the|this|my) (?:code|files?|project) (?:should|must|has to|have to) (?P<stay>(?:stay|remain|be left|not be) (?:untouched|unchanged|alone|changed|touched|edited|modified|as it is)))\b"
    # "Without changing the logic" is how people ask for a clean-up
    r"(?! (?:to |in |of |any )*(?:the |its |my |our |any )?(?:logic|behaviou?r|function|functionality|features?|output|result|api|what|how))"
)
# Whatever was ordered, it has to wait: "don't write any code yet"
_NOT_YET_RE = _pattern(
    rf"\b(?:{_NOT}|never|no)(?: (?:start|begin|write|code|coding|implement|implementation|build|make|create|fix|apply|do"
    r"|change|changes|edit|edits|touch|modify|alter|it|them|this|that|anything|any|the|some|a|single|actual|real|files?|project|thing|of|to|in)){1,6}"
    r" (?:yet|for now|right now|(?:until|till|before) (?:i|we))\b"
)
_ONLY_LOOK_RE = _pattern(
    r"\b(?:only|just) (?:explain|describe|(?P<weak>look|tell|show)(?P<me> (?:me|us))?"
    r"(?! (?:an? |the )?(?:[\w.]+ ){0,3}(?:script|code|example|function|program|query|command)\b))\b"
)
_ONLY_A_PLAN_RE = _pattern(
    rf"\b(?:only|just) (?:an?|the|your|some) (?:[\w-]+ )?(?:plan|ideas?|explanation|outline|proposal|estimate)(?=$|[^\w\s'-]| (?:for now|first|please|pls|of|for|about)\b)"
    rf"|{_NOT} write (?:(?:any|the|a single line of) )?code(?=$|[^\w\s'-]|\n| (?:please|pls|only|just|and|but)\b)"
)
# These only count when nothing is ordered
_ONLY_AN_ANSWER_RE = _pattern(
    r"\b(?:(?:i'?m |i am )?not asking (?:for|you to) (?!much\b|a lot\b)"
    rf"|(?:i )?(?:only|just) (?:(?:need|want) )?(?:(?:an?|the|some|your) )?(?:{_NO_THING}[\w'-]+ ){{0,3}}{_ANSWER}(?=$|[^\w\s'-]| (?:of|for|about|on|with)\b)"
    r"|(?:only|just) (?:confirm|analy[sz]e|compare|summari[sz]e|clarify|answer|list|name|suggest|say|give me|point (?:me|out))\b)"
)
_DO_NOT_DO_IT_RE = _pattern(
    rf"\b(?:(?:(?P<without>without)|{_NOT})"
    r" (?:fix|solv|repair|correct|implement|apply|writ|creat|delet|updat|rewrit|refactor)(?:e|ing)?"
    r"(?: (?:it|them|this|that|anything|(?:any |the )?code|any files?))?"
    r"|no (?:code|fix(?:es|ing)?|refactor(?:s|ing)?|rewrit(?:es?|ing)|patch(?:es)?|restructuring|renaming))"
    r"(?=$|[^\w\s'-]|\n| (?:yet|please|pls|and|but|only|just)\b)"
)

# ---------------------------------------------------------------- what they are about

_LAST_WORD = (
    r"yet|please|pls|plz|for now|now|at all|until|till|before|and|but|or|first|myself|thanks|thx|because|unless (?:i|we|you)|while (?:you|u)"
    r"|i|i'?m|i'?ll|so (?:that )?i|just|only"
)
# "Anything in the header" is not everything
_END = rf"(?=$|[^\w\s'-]|\n(?!(?:in|on|of|else|that|which|except|besides|about|from|outside|other)\b)| (?:{_LAST_WORD})\b)"
_WHOLE = r"(?:source|project|whole|entire|actual|existing|current|original|real|main|single)"
_ANYTHING_RE = _pattern(
    r"(?: (?:to|in))? (?:anything|(?:a|any|one)(?: single)? (?:(?!existing|other|old|current|original)\w+ )?(?:thing|files?|lines?)"
    rf"|any of (?:it|them|the files)|(?:project |source )?files){_END}"
)
# The code itself, for a message that orders nothing, and for one such as "fix the crash, don't touch the code"
_THE_CODE_RE = _pattern(
    rf"(?: (?:to|in))? (?:(?:the|my|our|this|that|these|those|all(?: the)?|any(?: of the)?)(?: {_WHOLE})*"
    rf" (?:code|codebase|files?|lines?|project|repo|repository|app|program|script)|(?:{_WHOLE} )?(?:files|code)|(?:an?|any|one)(?: single)? lines? of (?:the |my |your )?code"
    rf"|[\w/.-]*\w\.[a-z]\w{{0,4}}|it|them|this|that|these|those){_END}"
)
_THIS_CODE_RE = _pattern(rf"(?: (?:to|in))? (?:(?:the|this|my) (?:code|files?)|(?:any )?code|(?:a|any)(?: single)? lines? of (?:the |my )?code){_END}")
_NOTHING_MORE_RE = _pattern(rf" ?(?:$|[^\w\s'-])| (?:{_LAST_WORD})\b")

# ---------------------------------------------------------------- to whom they are said

# To the model, and not about the new program: at the start of a sentence, or after "but"
_STARTS_HERE_RE = re.compile(
    r"(?:^|[.,;!?()\n–—]|\s-|\b(?:but|please|pls|plz|also|(?:important|note|rules?|ps|btw|remember|attention|warning|careful):?))\s*$"
)
_IN_SOME_CASE_RE = re.compile(
    r"(?:^|[:;,\n]\s?)(?:and |but )?(?:if|when|whenever|for(?! now)|on|in case|while|unless|once|after|before|as soon as|as long as)\b"
    r"(?!\s(?:you|u)\b)"
)
# "It reads all files. Do not change them." and "print the names, don't change anything"
_A_PROGRAM_DOES_RE = re.compile(
    r"(?:^|[.!?\n]\s?)(?:it|the (?:program|script|tool|function|command|page|button))\s(?!is\b|was\b|has\b)\w+"
    r"|(?:^|[.:;,!?\n]\s?|\b(?:and|then|only|just|should|must|it)\s)(?:prints?|returns?|exits?|outputs?|displays?|logs?|warns?|raises?|throws?"
    r"|skips?|ignores?|shows|lists|reports|asks|tells)\b(?!\s(?:me|us)\b)[^.\n]*$"
)
# "If you find a bug don't change anything"
_WHEN_YOU_RE = re.compile(r"^\s*(?:if|when|once|while|before|after)\s(?:you|u)\s.*\s(?!(?:you|u)\s)\S+\s$", re.DOTALL)
# "Git shows no changes", "no changes added to commit" and "the numbers don't change" report something
_REPORTS_AFTER_RE = re.compile(r"\s(?:added|detected|found|made|were|was|are|have|after|when|since|appear|visible|to commit)\b")
_REPORTS_BEFORE_RE = re.compile(
    r"(?:^|[.!?,;:\n]\s?|\b(?:but|and|that|why|when|because)\s)(?:(?:my|the|these|those|our|all|some|both|most|its|their)\s(?:\w+\s){0,3}?\w+s|they|we|people|users)\s$"
)
_HAS_NONE_RE = re.compile(r"\b(?:shows?|sees?|sa(?:ys?|id)|ha[sd]|have|is|are|was|were|detect(?:s|ed)?|finds?|found|g[eo]ts?|reports?|there(?:'s)?|made|still)\s$")
# "Fix it, and only show me the diff when you are done"
_AFTERWARDS_RE = _pattern(r" (?:when|if|once|after|(?:the |your )?(?:diff|results?|changes|changed|final|end))\b")

# ---------------------------------------------------------------- what is ordered

# Orders that are answered in the chat: "make a plan", "write down what is wrong". A "notes page" is built
_ANSWERED_RE = _pattern(
    r"\b(?:make|write|create|generate|add|put together|prepare|give|get|send|show|do|i (?:need|want|would like)|i'd like)(?: (?:me|us|up|out|together))?"
    r" (?:(?:an?|the|some|any|your|my|one|two|three|\d+) )?"
    rf"(?:(?:{_NO_THING}[\w'-]+ ){{0,2}}{_ANSWER}(?=$|\W*$| (?:of|for|about|on|with|without|how|why|what|where|whether|first|before|please|pls|and)\b)"
    r"|(?:(?:short|quick|small|brief|full|complete|detailed|simple|rough|long|sorted|numbered) ){0,3}(?:lists?|tables?|diagrams?|sketch(?:es)?)"
    r" (?:of (?!contents\b)|with all\b|about\b))"
    r"|\b(?:write|note|put) (?:it |this |them |that )?down\b|\b(?:update|teach) (?:me|us)\b|\bmake sense\b|^\w+ nothing\b"
)
_INTO_A_FILE_RE = _pattern(
    r"\b(?:to|into|as|called|named) (?:the |my |our |an? )?(?:[\w./-]+ )?(?:[\w/-]+\.(?:md|txt|rst|html|csv|json|pdf|docx?)|readme|docs?|file|wiki|changelog)\b"
)
# "Give me a function that …"
_GIVE_ME_CODE_RE = _pattern(
    r"^(?:give|get|send|show) (?:me|us) (?!how|what|where|why|the|all|your|which)(?:(?:an?|some|one) (?:[\w-]+ ){0,3}|(?:[\w+#]+ )?)"
    r"(?:functions?|scripts?|programs?|code|class|quer(?:y|ies)|commands?|examples?|snippets?|methods?|components?|regex|pages?|app|game|algorithm|sql|tests?)\b"
)
_EXERCISE_RE = _pattern(
    r"^(?:solve|given|find|calculate|compute|count|determine|check (?:if|whether))\b.{0,60}\b(?:an?|two|the given|the input) (?:[\w-]+ ){0,2}"
    r"(?:array|list|string|matrix|number|integer|tree|graph|sequence|dictionary|tuple|word|sentence)s?\b"
)
# These are about the code itself, so "fix the crash, don't touch the code" leaves nothing but an answer
_REWORKS_RE = _pattern(r"(?:rewrite|refactor|fix|improve|optimi[sz]e|correct|simplify|shorten|clean)\b")
_BESIDE_THE_CODE_RE = _pattern(
    r"\b(?:readme|docs?|documentation|tests?|comments?|changelog|config\w*|settings|texts?|messages?|strings?|translations?|css|styles?|design|colou?rs?"
    r"|images?|icons?|data|database|version|licen[cs]e|dockerfile|workflow|[\w/-]+\.(?:md|txt|json|ya?ml|toml|csv|html|css|ini))\b"
)
# A question, or something the model shall look at. The wish can stand before it: "don't touch the config. why does it fail"
_LOOKS_RE = _pattern(
    r"(?:^|[.!?\n] ?)(?:(?:hey|hi|ok|okay|so|and|but|also|please|pls|now|just|only|(?:can|could|would) (?:you|u)|i (?:only |just )?(?:want|need)(?: (?:you|u))? to),? )*"
    r"(?:why|what|how|where|who|which|is|are|does|do(?! ?n[o']?t\b)|should|can i|could i|look|check|review|explain|read|analy[sz]e|go (?:through|over)|walk|compare|find|tell|show|list|debug|describe|inspect|study|see|investigate|trace|plan|think"
    r"|understand|know|learn|confirm|verify (?:if|whether)|figure out|i'?m (?:wondering|curious|trying to (?:understand|figure|find|learn)))\b"
    r"|\b(?:(?:why|how|what) (?:is|are|does|do|did|can|to|should)|what'?s|(?:should|can|could) i|is (?:this|my|it))\b"
)


def _answered(order: str) -> bool:
    """Whether an order such as "make a plan" is carried out without a change in the files."""
    return bool(_ANSWERED_RE.match(order)) and not _INTO_A_FILE_RE.search(order)


def _builds(parts: Sequence[str], orders: Sequence[str], makes: bool) -> bool:
    if orders:
        return not all(map(_answered, orders))
    return any(_GIVE_ME_CODE_RE.match(p) or _EXERCISE_RE.match(p) for p in parts) or (makes and not any(map(_answered, parts)))


def wants_no_changes(said: str, parts: Sequence[str], orders: Sequence[str], makes: bool, asks: bool) -> bool:
    """Tell it from the words of the user, in which line breaks are kept.

    `parts` are the parts of the sentences, `orders` those that begin with an order to change something. `makes`: there
    is a wish for something new, wherever it stands. `asks`: it is a question.
    """
    builds = _builds(parts, orders, makes and not asks)
    looks = asks or bool(_LOOKS_RE.search(said))
    reworks = bool(orders) and all(map(_REWORKS_RE.match, orders)) and not _BESIDE_THE_CODE_RE.search(said)

    def sentence_before(found: re.Match[str]) -> str:
        return re.split(r"[.!?]\s", said[: found.start()])[-1]

    def to_the_model(found: re.Match[str], joined: bool = False) -> bool:
        before, sentence = said[: found.start()], sentence_before(found)
        if _IN_SOME_CASE_RE.search(sentence):
            return False
        return bool(_STARTS_HERE_RE.search(before) or (joined and before.endswith("and ")) or _WHEN_YOU_RE.match(sentence))

    if any(to_the_model(found, joined=True) for pattern in (_NOT_YET_RE, _ONLY_A_PLAN_RE) for found in pattern.finditer(said)):
        return True
    for found in _ONLY_LOOK_RE.finditer(said):
        # "Only show the names" can say what a page does, "only show me the names" not
        if not builds:
            return True
        if to_the_model(found) and (found["me"] or not found["weak"]) and not _AFTERWARDS_RE.match(said, found.end()):
            return True
    if not builds:
        if any(to_the_model(found, joined=True) for found in _ONLY_AN_ANSWER_RE.finditer(said)):
            return True
        if any(found["without"] or to_the_model(found, joined=True) for found in _DO_NOT_DO_IT_RE.finditer(said)):
            return True
    for found in _FORBIDS_RE.finditer(said):
        before, end = said[: found.start()], found.end()
        if (_HAS_NONE_RE.search(before) or _REPORTS_AFTER_RE.match(said, end)) if found["noun"] else _REPORTS_BEFORE_RE.search(before):
            continue
        kept = bool(found["left"] or found["stay"])
        nothing_more = not kept and bool(_NOTHING_MORE_RE.match(said, end))
        if found["never"] and nothing_more:
            continue  # "the titles never change"
        everything = bool(found["all"] or nothing_more or _ANYTHING_RE.match(said, end))
        if builds:
            # A rule for the program, or a part that has to stay
            if found["without"] or found["never"] or _A_PROGRAM_DOES_RE.search(before):
                continue
            # "Update the readme, no code changes" orders something beside the code
            about_code = bool(found["code"] or _THIS_CODE_RE.match(said, end))
            if (reworks if about_code else everything) and to_the_model(found):
                return True
            continue
        clear = bool(found["without"] or found["noun"] or kept) or to_the_model(found, joined=True)
        named = bool(kept or _THE_CODE_RE.match(said, end)) or (everything and not nothing_more)
        # Without a comma: "explain this file dont change it". But "why do the numbers never change" is no wish
        if clear and (looks or named or everything) or (looks and named and not _IN_SOME_CASE_RE.search(sentence_before(found))):
            return True
    return False
