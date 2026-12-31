"""The words that lead to a place in the code: how a question says it, and how people who write programs say it.

"Where do we keep the passwords?" is answered by a file about secrets and credentials. A small list of words that
mean the same helps there. It is fixed and about programs in general, so nothing is looked up or worked out for it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

# Each line: words that stand for each other in programs. A word may be in several lines
_SAME = """
allow permit permission approve approval grant deny forbid block refuse
answer reply response
array list collection
ask request query prompt
background worker thread daemon
begin start launch boot
browser chromium page
build compile bundle
button click press
cancel stop abort interrupt
change edit modify update patch
chat conversation session thread
check verify validate test
choose pick select decide choice
close quit exit shutdown
colour color highlight theme
command shell terminal console bash
compare diff difference
computer machine system device host
connect connection socket
convert transform
copy duplicate clone
cost price billing money
count number amount total
crash error exception failure broken
create make generate new
database db sql sqlite store storage
date day time timestamp
delete remove erase drop discard
disk storage file
document pdf docx attachment
download fetch pull
draw render paint chart
error mistake fault bug mutation problem
estimate guess approximate
fast quick speed performance
file path
find search lookup query
folder directory path
font text
formula equation math katex
graphics gpu vram cuda video
hardware memory cpu ram
hide mask redact scrub secret
history log transcript
image picture photo screenshot
import load read
install setup package
internet web online http url network cloud
key token credential secret password auth
keyboard shortcut hotkey key
language locale translation
launch run execute spawn
limit budget maximum quota
login auth authenticate signin password
loop repeat repeated circle cycle
mail email smtp
memory remember recall
message chat post
microphone audio record voice sound
model llm
money payment invoice
move drag
name title label rename
open show display view
order sort rank
paper article publication scholar
parse read decode
password secret credential
permission access role
picture image icon svg
plugin extension addon tool mcp
print output log stdout
process program subprocess
progress status percent
project workspace repository
question query prompt
read parse load
repair fix heal mend
replace substitute
restart retry again
restore undo revert rollback snapshot
result outcome output
safe secure sandbox guard protect isolate
save store persist write keep
schedule timer cron
screen view window page panel dialog
send post submit
server backend daemon api
settings config configuration preferences options
short shorten compress summarize shrink summary compact
show display render view
size length width
sleep idle awake suspend
speech voice spoken speak audio transcribe
speed performance fast
split chunk divide
sum calculate compute add arithmetic
table row column
task job todo step
text string words
think reasoning thought effort
tokens tokenizer
type kind
update upgrade version release
upload attach send
user account profile person
version release upgrade newer
wait delay timeout sleep
warn notice alert notification
website site page server
write save type
wrong invalid error
"""
# Words of a question that say nothing about the place, beside those that no search takes
FILLING = frozenset(
    """
    actually always anybody anyone anything everybody everyone everything exactly happen happened happens instead itself
    never nobody nothing onto really seem seems somebody someone somehow somewhere stay toward unless until upon wanted
    wants whenever wherever whether whose within without
    """.split()
)
_TESTS_RE = re.compile(r"\b(?:un)?test(?:s|ed|ing)?\b|\bspecs?\b", re.IGNORECASE)
_QUOTES = ('"""', "'''")
# Text inside of code: strings, and what stands between the tags of a page. It is for people when it has several words
_SAID_RE = re.compile(r"""(["'`])((?:(?!\1)[^\\\n]|\\.){3,300})\1|>([^<>{}\n]{3,300})<""")
_WORDS_RE = re.compile(r"[A-Za-z]{2,} +\S*[A-Za-z]{2,}")
_LONG_LINE = 2_000  # a longer one is data


def _by_word() -> dict[str, tuple[str, ...]]:
    found: dict[str, list[str]] = {}
    for line in _SAME.split("\n"):
        words = line.split()
        for word in words:
            mine = found.setdefault(word, [])
            mine += [other for other in words if other != word and other not in mine]
    return {word: tuple(others) for word, others in found.items()}


_OTHERS = _by_word()


def _root_forms(word: str) -> Iterable[str]:
    """The word, and what it can be without its ending: "keys", "scientific" stays, "saved" is save, "typing" is type."""
    yield word
    for end, instead in (("ies", "y"), ("es", ""), ("es", "e"), ("s", ""), ("ing", ""), ("ing", "e"), ("ed", ""), ("ed", "e"), ("er", "")):
        if word.endswith(end) and len(word) - len(end) >= 3:
            yield word[: -len(end)] + instead


def other_words(words: Sequence[str]) -> list[str]:
    """Words with the same meaning in programs as these, without the ones that are there already."""
    found: list[str] = []
    for word in words:
        for form in _root_forms(word):
            if form in _OTHERS:
                found += [other for other in _OTHERS[form] if other not in found and other not in words]
                break
    return found


def is_about_tests(question: str) -> bool:
    return _TESTS_RE.search(question) is not None


def told_and_code(lines: Sequence[str], marks: tuple[str, ...]) -> tuple[str, str]:
    """Split a piece of code into what is written for people, such as comments, the text below a `def` and messages, and
    the rest."""
    told: list[str] = []
    code: list[str] = []

    def taken(found: re.Match[str]) -> str:
        said = found[2] or found[3]
        if _WORDS_RE.search(said) is None:
            return found[0]
        told.append(said)
        return " "

    inside = ""
    for line in lines:
        text = line.strip()
        if inside:
            told.append(line)
            inside = "" if inside in text else inside
        elif text.startswith(marks):
            told.append(line)
        elif quote := next((q for q in _QUOTES if text.lstrip("rRuUbBfF").startswith(q)), ""):
            told.append(line)
            inside = "" if text.count(quote) > 1 else quote
        else:
            code.append(_SAID_RE.sub(taken, line) if len(line) < _LONG_LINE else line)
    return "\n".join(told), "\n".join(code)
