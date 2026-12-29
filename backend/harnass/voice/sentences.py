"""Cut a written answer into sentences to speak, while it is still being written."""

from __future__ import annotations

import re
import unicodedata


CODE_HINT = "The code is on the screen."
TABLE_HINT = "The table is on the screen."
FORMULA_HINT = "The formula is on the screen."
# The first words should be heard soon, so the first sentence may end at a comma
_FIRST_AT_LEAST = 40
_LONG = 140

_FENCE_RE = re.compile(r"\s*(?:```|~~~)")
_FORMULA_LINE_RE = re.compile(r"\s*(?:\$\$|\\\[|\\\])\s*$")
_SENTENCE_RE = re.compile(r"(?<=[.!?…।॥])[\"'”’)\]*_]*\s+")
_COMMA_RE = re.compile(r"[,;:]\s+")
# A dot after these does not end a sentence
_SHORT_RE = re.compile(r"(?:^|[\s(])(?:e\.g|i\.e|etc|vs|dr|mr|mrs|ms|prof|st|no|fig|approx|resp|z\.b|\d+)\.$", re.IGNORECASE)

_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s)>\]]+")
_SOURCE_MARK_RE = re.compile(r"\s?(?:\[\d+\]|【\d+[^】]*】)")
_CODE_RE = re.compile(r"`+([^`]+)`+")
_FORMULA_RE = re.compile(r"\$\$.+?\$\$|\\\[.+?\\\]|\\\(.+?\\\)|(?<![\w$])\$[^$\s][^$]*[\\^_{=][^$]*\$")
_TAG_RE = re.compile(r"</?[a-zA-Z][^<>]*>")
_LINE_START_RE = re.compile(r"^\s*(?:>\s*)*(?:#{1,6}\s+|[-*+•]\s+(?:\[[ xX]\]\s+)?|\d+[.)]\s+)?")
_RULE_RE = re.compile(r"\s*(?:[-*_=]\s*){3,}$")
_STARS_RE = re.compile(r"\*{1,3}|~~|(?<!\w)_{1,3}|_{1,3}(?!\w)")
_PATH_RE = re.compile(r"(?<![\w/])[~.]{0,2}/?(?:[\w.@-]+/){2,}([\w.@-]+)")


def spoken(text: str) -> str:
    """Return a piece of prose as one would read it out, without its Markdown."""
    out = _IMAGE_RE.sub("", text)
    out = _LINK_RE.sub(r"\1", out)
    out = _URL_RE.sub("a link", out)
    out = _SOURCE_MARK_RE.sub("", out)
    out = _FORMULA_RE.sub(" a formula ", out)
    out = _CODE_RE.sub(lambda m: m[1].replace("_", " ").replace("()", ""), out)
    out = _TAG_RE.sub(" ", out)
    out = _STARS_RE.sub("", out)
    out = _PATH_RE.sub(r"\1", out)  # of a long path, only the name of the file
    out = re.sub(r"(?<=\w)_(?=\w)", " ", out)
    out = re.sub(r"\s*(?:→|=>|->)\s*", ", ", out)
    out = "".join(c for c in out if unicodedata.category(c) not in ("So", "Sk", "Cs", "Co") and c != "\ufe0f")
    return re.sub(r"\s+", " ", out).replace(" .", ".").replace(" ,", ",").strip(" \t|\\")


def _pieces(sentence: str) -> list[str]:
    """Cut a very long sentence at a comma, so that nobody waits until all of it is made."""
    pieces = []
    while len(sentence) > _LONG:
        cut = max((m.end() for m in _COMMA_RE.finditer(sentence, _FIRST_AT_LEAST, _LONG)), default=0)
        if not cut:
            break
        pieces.append(sentence[:cut].strip())
        sentence = sentence[cut:]
    return [*pieces, sentence]


def _sayable(text: str) -> bool:
    return any(c.isalnum() for c in text)


class Sentences:
    """Takes an answer piece by piece, and gives back what can be spoken already.

    Code, tables and formulas are not read out. A short sentence says that they are on the screen.
    """

    def __init__(self) -> None:
        self._rest = ""
        self._skipping = ""  # what the rest is inside of: code, formula or table
        self._line_begins = True  # whether the rest is the beginning of its line
        self._spoke = False

    def take(self, text: str) -> list[str]:
        """Add the next piece of the answer."""
        self._rest += text
        out: list[str] = []
        while "\n" in self._rest:
            line, self._rest = self._rest.split("\n", 1)
            out += self._whole_line(line)
            self._line_begins = True
        out += self._part_of_line()
        return self._note(out)

    def end(self) -> list[str]:
        """The answer is complete: return what is left of it."""
        line, self._rest = self._rest, ""
        out = self._whole_line(line) if line else []
        self._skipping, self._line_begins = "", True
        return self._note(out)

    def _note(self, out: list[str]) -> list[str]:
        self._spoke |= bool(out)
        return out

    def _whole_line(self, line: str) -> list[str]:
        if self._line_begins:
            if self._skipping == "code":
                if _FENCE_RE.match(line):
                    self._skipping = ""
                return []
            if self._skipping == "formula":
                if _FORMULA_LINE_RE.match(line):
                    self._skipping = ""
                return []
            if _FENCE_RE.match(line):
                self._skipping = "code"
                return [CODE_HINT]
            if _FORMULA_LINE_RE.match(line):
                self._skipping = "formula"
                return [FORMULA_HINT]
            if line.lstrip().startswith("|"):
                begun, self._skipping = self._skipping == "table", "table"
                return [] if begun else [TABLE_HINT]
            self._skipping = ""
            if _RULE_RE.match(line):
                return []
            line = _LINE_START_RE.sub("", line, count=1)
        ended = self._sentences(line)
        # A heading or a point of a list ends without a full stop, but the voice should pause there
        return [s if s[-1] in ".!?…।॥,;:" else f"{s}." for s in ended]

    def _part_of_line(self) -> list[str]:
        """Speak the finished sentences of a line that is still being written."""
        rest = self._rest
        begins = rest.lstrip()
        if self._skipping in ("code", "formula") or not begins:
            return []
        if self._line_begins and (begins[0] in "|`~$\\" or not begins[0].isalnum() and len(begins) < 4):
            return []  # it can still become code, a table or a formula
        cut = 0
        for match in _SENTENCE_RE.finditer(rest):
            if not _SHORT_RE.search(rest[: match.start()].rstrip("\"'”’)]*_")):
                cut = match.end()
        if not cut and not self._spoke and len(rest) > _FIRST_AT_LEAST:
            cut = max((m.end() for m in _COMMA_RE.finditer(rest)), default=0)
        ready = rest[:cut]
        # A pair of ` or ** or [ ] that is still open belongs together
        if not cut or ready.count("`") % 2 or ready.count("**") % 2 or ready.count("[") > ready.count("]"):
            return []
        self._rest = rest[cut:]
        if self._line_begins:
            ready = _LINE_START_RE.sub("", ready, count=1)
        self._line_begins = False
        return self._sentences(ready)

    @staticmethod
    def _sentences(text: str) -> list[str]:
        """Split a piece of prose, and read out each part."""
        parts, start = [], 0
        for match in _SENTENCE_RE.finditer(text):
            if not _SHORT_RE.search(text[: match.start()].rstrip("\"'”’)]*_")):
                parts.append(text[start : match.end()])
                start = match.end()
        parts.append(text[start:])
        return [piece for part in parts for piece in _pieces(spoken(part)) if _sayable(piece)]


def sentences_of(text: str) -> list[str]:
    """All sentences of a finished text."""
    cutter = Sentences()
    return cutter.take(text) + cutter.end()
