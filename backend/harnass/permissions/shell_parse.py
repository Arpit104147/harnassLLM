"""Splits a shell command line into simple commands without running anything.

The terminal policy uses this to judge what a command does instead of how it is spelled:
quotes are removed, operators inside quotes do not split, and code hidden in `$(...)`,
backticks and `<(...)` is listed so it can be judged too.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


# Longest first, so ">>" is not read as ">" twice
_REDIRECTS = ("&>>", "<<<", "<<-", "&>", ">>", ">|", ">&", "<&", "<>", "<<", ">", "<")
_OPERATORS = ("&&", "||", "|&", ";;", "|", "&", ";", "\n", "(", ")")
# Letters that only stand for themselves
_PLAIN_RE = re.compile(r"[\w./:=,+@%^~!\]}-]+")
_PLAIN_IN_QUOTES_RE = re.compile(r'[^"\\$`]+')


@dataclass
class ShellWord:
    """One argument after quote removal."""

    text: str = ""
    expands: bool = False  # holds $VAR, $(...), `...`, <(...) or {a,b}: the shell rewrites it
    globs: bool = False  # holds an unquoted * ? or [
    quoted: bool = False  # holds a quote or a backslash


@dataclass
class ShellCommand:
    """One command of a list or pipeline."""

    joined_by: str = ""  # the operator before it, such as "|" or "&&"
    words: list[ShellWord] = field(default_factory=list)
    redirects: list[tuple[str, str]] = field(default_factory=list)  # (">", "out.txt")
    # Commands inside $(...), `...` and <(...), one list per substitution
    nested: list[list[ShellCommand]] = field(default_factory=list)
    heredocs: list[str] = field(default_factory=list)

    @property
    def argv(self) -> list[str]:
        """The plain argument texts."""
        return [w.text for w in self.words]


class _Parser:
    def __init__(self, text: str, start: int = 0) -> None:
        self.text = text
        self.pos = start
        self.depth = 0  # open "(" of subshells
        self.commands: list[ShellCommand] = []
        self.command = ShellCommand()
        self.word: ShellWord | None = None
        self.redirect: str | None = None  # operator still waiting for its target
        self.heredocs: list[tuple[ShellCommand, ShellWord, bool]] = []

    def parse(self, *, until_paren: bool = False) -> list[ShellCommand]:
        """Parse to the end, or with `until_paren` to the `)` that closes a substitution."""
        text = self.text
        while self.pos < len(text):
            ch = text[self.pos]
            if ch in " \t\r":
                self._end_word()
                self.pos += 1
            elif ch == "#" and self.word is None:
                newline = text.find("\n", self.pos)
                self.pos = len(text) if newline == -1 else newline
            elif ch == "\\":
                if text[self.pos + 1 : self.pos + 2] != "\n":  # else a continued line
                    self._add(text[self.pos + 1 : self.pos + 2] or "\\", quoted=True)
                self.pos += 2
            elif ch == "'":
                end = text.find("'", self.pos + 1)
                if end == -1:
                    raise ValueError("No closing quotation")
                self._add(text[self.pos + 1 : end], quoted=True)
                self.pos = end + 1
            elif ch == '"':
                self._double_quoted()
            elif ch in "$`":
                self._expansion()
            elif text.startswith(("<(", ">("), self.pos):
                self._substitution(self.pos + 1)
            elif operator := self._match(_REDIRECTS):
                self._start_redirect(operator)
            elif operator := self._match(_OPERATORS):
                if operator == ")" and until_paren and self.depth == 0:
                    self._end_command("")
                    return self.commands
                self.depth += {"(": 1, ")": -1}.get(operator, 0)
                self.pos += len(operator)
                self._end_command(operator)
                if operator == "\n":
                    self._read_heredocs()
            elif plain := _PLAIN_RE.match(text, self.pos):  # a long text is read much faster in one piece
                self._add(plain[0])
                self.pos = plain.end()
            else:
                self._add(ch)
                assert self.word is not None
                self.word.globs |= ch in "*?["
                self.word.expands |= ch == "{"
                self.pos += 1
        if until_paren:
            raise ValueError("No closing parenthesis")
        self._end_command("")
        return self.commands

    def _match(self, operators: tuple[str, ...]) -> str | None:
        return next((op for op in operators if self.text.startswith(op, self.pos)), None)

    def _add(self, text: str, *, quoted: bool = False) -> None:
        if self.word is None:
            self.word = ShellWord()
        self.word.text += text
        self.word.quoted |= quoted

    def _double_quoted(self) -> None:
        self._add("", quoted=True)
        self.pos += 1
        while self.pos < len(self.text):
            if plain := _PLAIN_IN_QUOTES_RE.match(self.text, self.pos):
                self._add(plain[0])
                self.pos = plain.end()
                continue
            ch = self.text[self.pos]
            if ch == '"':
                self.pos += 1
                return
            if ch == "\\" and self.text[self.pos + 1 : self.pos + 2] in tuple('$`"\\\n'):
                self._add(self.text[self.pos + 1].replace("\n", ""))
                self.pos += 2
            elif ch in "$`":
                self._expansion(in_quotes=True)
            else:
                self._add(ch)
                self.pos += 1
        raise ValueError("No closing quotation")

    def _expansion(self, *, in_quotes: bool = False) -> None:
        text, start = self.text, self.pos
        following = text[start + 1 : start + 2]
        if text[start] == "`":
            cur = start + 1
            buf: list[str] = []
            while cur < len(text) and text[cur] != "`":
                if text[cur] == "\\" and text[cur + 1 : cur + 2] in ("`", "\\", "$"):
                    buf.append(text[cur + 1])
                    cur += 2
                else:
                    buf.append(text[cur])
                    cur += 1
            if cur >= len(text):
                raise ValueError("No closing backtick")
            end = cur
            self.command.nested.append(parse_shell("".join(buf)))
        elif following == "(":
            self._substitution(start + 1)
            return
        elif following == "{":
            end = self._find_code(self.command, text, start + 2, until="}", in_quotes=in_quotes)
            if end == len(text):
                raise ValueError("No closing brace")
        elif following == "'" and not in_quotes:
            decoded, end = _read_ansi_c_quote(text, start + 2)
            self._add(decoded, quoted=True)
            self.pos = end + 1
            return
        elif following.isalnum() or (following and following in "_?!@*#$-"):
            end = start + 1
            while text[end + 1 : end + 2].isalnum() or text[end + 1 : end + 2] == "_":
                end += 1
        else:  # a lone "$", as in the pattern "end$"
            self._add("$")
            self.pos += 1
            return
        self._add(text[start : end + 1])
        assert self.word is not None
        self.word.expands = True
        self.pos = end + 1

    @staticmethod
    def _find_code(
        command: ShellCommand, text: str, start: int, *, until: str = "", in_quotes: bool = True
    ) -> int:
        """List the commands that bash runs inside `${x:-$(...)}` or a text block. Returns its end."""
        inner = _Parser(text, start)
        inner.command = command
        quote_char = ""
        while inner.pos < len(text):
            ch = text[inner.pos]
            if quote_char:
                if ch == "\\" and quote_char == '"':
                    inner.pos += 2
                    continue
                if ch == quote_char:
                    quote_char = ""
                    inner.pos += 1
                    continue
                if quote_char == '"' and ch in "$`":
                    inner._expansion(in_quotes=True)
                    continue
                inner.pos += 1
                continue
            if until and ch == until:
                break
            if until and ch in ("'", '"'):
                quote_char = ch
                inner.pos += 1
            elif ch in "$`":
                inner._expansion(in_quotes=in_quotes)
            else:
                inner.pos += 2 if ch == "\\" else 1
        return min(inner.pos, len(text))

    def _substitution(self, paren: int) -> None:
        """Handle `$(...)`, `<(...)` and `>(...)`; `paren` is the index of the `(`."""
        inner = _Parser(self.text, paren + 1)
        self.command.nested.append(inner.parse(until_paren=True))
        end = inner.pos
        self._add(self.text[self.pos : end + 1])
        assert self.word is not None
        self.word.expands = True
        self.pos = end + 1

    def _start_redirect(self, operator: str) -> None:
        # In "2>file" the word so far is a file descriptor, not an argument
        if self.word is not None and self.word.text.isdigit():
            operator_text = self.word.text + operator
            self.word = None
        else:
            operator_text = operator
        self._end_word()
        self.redirect = operator_text
        self.pos += len(operator)

    def _end_word(self) -> None:
        word, self.word = self.word, None
        if word is None:
            return
        if word.text in ("{", "}", "{}"):  # grouping or a placeholder, not {a,b}
            word.expands = False
        if self.redirect is None:
            self.command.words.append(word)
            return
        operator, self.redirect = self.redirect, None
        if operator.lstrip("0123456789") in ("<<", "<<-"):
            self.heredocs.append((self.command, word, operator.endswith("-")))
        else:
            self.command.redirects.append((operator, word.text))

    def _end_command(self, operator: str) -> None:
        self._end_word()
        self.redirect = None
        current = self.command
        if current.words or current.redirects or current.nested:
            self.commands.append(current)
            self.command = ShellCommand(joined_by=operator)
        elif operator != "\n" or current.joined_by not in ("|", "|&", "&&", "||"):
            current.joined_by = operator

    def _read_heredocs(self) -> None:
        """Read here-document bodies. They are text for a program, but bash still runs `$(...)` in them.

        Only a quoted end word, as in `<<'EOF'`, keeps the text as it is.
        """
        for command, delimiter, strip_tabs in self.heredocs:
            body: list[str] = []
            while self.pos < len(self.text):
                newline = self.text.find("\n", self.pos)
                end = len(self.text) if newline == -1 else newline
                line = self.text[self.pos : end]
                self.pos = end + 1
                if (line.lstrip("\t") if strip_tabs else line) == delimiter.text:
                    break
                body.append(line)
            command.heredocs.append("\n".join(body))
            if not delimiter.quoted:
                self._find_code(command, command.heredocs[-1], 0)
        self.heredocs.clear()


_ANSI_ESCAPES = {
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "?": "?",
}


def _read_ansi_c_quote(text: str, pos: int) -> tuple[str, int]:
    """Decode bash `$'...'` starting after `$'`, returning `(decoded_text, closing_quote_index)`."""
    out: list[str] = []
    while pos < len(text):
        ch = text[pos]
        if ch == "'":
            return "".join(out), pos
        if ch != "\\":
            out.append(ch)
            pos += 1
            continue
        pos += 1
        if pos >= len(text):
            raise ValueError("No closing quotation")
        esc = text[pos]
        if esc in _ANSI_ESCAPES:
            out.append(_ANSI_ESCAPES[esc])
            pos += 1
        elif esc == "x":
            hex_digits = text[pos + 1 : pos + 3]
            taken = 0
            while taken < len(hex_digits) and hex_digits[taken] in "0123456789abcdefABCDEF":
                taken += 1
            if taken:
                out.append(chr(int(hex_digits[:taken], 16)))
                pos += 1 + taken
            else:
                out.append("\\x")
                pos += 1
        elif esc in "01234567":
            oct_digits = text[pos : pos + 3]
            taken = 0
            while taken < len(oct_digits) and oct_digits[taken] in "01234567":
                taken += 1
            out.append(chr(int(oct_digits[:taken], 8) & 0xFF))
            pos += taken
        else:
            out.append("\\" + esc)
            pos += 1
    raise ValueError("No closing quotation")


def parse_shell(command: str) -> list[ShellCommand]:
    """Split `command` into simple commands. Raises ValueError on unbalanced quotes."""
    return _Parser(command).parse()
