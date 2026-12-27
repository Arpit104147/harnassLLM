"""Numbers inside of a computer: bits, gates, checks against errors, secrets and addresses."""

from __future__ import annotations

import hashlib
import re
import struct

from harnass.engine.animation_board import WIDTH, Board, Lanes, Row, Table, listed
from harnass.engine.animation_methods.base import Ask, method


_DIGITS = "0123456789ABCDEF"


def _bits(b: Board, key: str, bits: str, y: float, *, size: float = 0, left: float | None = None, tone: str = "") -> Row:
    return Row(b, key, list(bits), y, size=size or min(46, 640 / len(bits) - 6), left=left, numbers=False, gap=6, tone=tone)


@method("Decimal to binary", r"(?:decimal|dec|denary)(?: numbers?)? to (?:binary|bin|hex\w*|octal|oct)|(?:convert\w* )?(?:decimal )?\d+ (?:in)?to (?:binary|hex\w*|octal)|(?:binary|hex\w*|octal) (?:numbers?|number system|conversion)|number systems?", "to")
def decimal_to_binary(b: Board, ask: Ask) -> None:
    base, name = (16, "hexadecimal") if ask.has(r"hex\w*") else (8, "octal") if ask.has(r"octal|oct") else (2, "binary")
    given = [int(n) for n in re.findall(r"\b\d{1,6}\b", ask.text) if int(n) > 1]
    value = next((n for n in given if n < base**9), 43 if base == 2 else 430)
    rows, rest = [], value
    while rest:
        rows.append((rest, rest // base, rest % base))
        rest //= base
    table = Table(b, "t", len(rows), 3, y=20, w=150, h=32, head=("number", f": {base}", "rest"))
    b.step(f"Divide by {base}", f"We divide {value} by {base} again and again. What is left each time gives the digits.")
    for r, (number, half, left) in enumerate(rows):
        table.set(r, 0, number)
        table.set(r, 1, half)
        table.set(r, 2, _DIGITS[left], "soft")
        table.look((r, 2))
        b.step(f"{number} : {base} = {half}", f"The rest is {left}{f', written as {_DIGITS[left]}' if left > 9 else ''}." + (" Nothing is left to divide, so we stop." if not half else ""))
    said = "".join(_DIGITS[left] for _, _, left in reversed(rows))
    table.tone("done", *((r, 2) for r in range(len(rows))))
    b.line("up", table.right + 26, table.bottom - 6, table.right + 26, table.top + 6, tone="done", arrow=True)
    b.step("Read from below", f"Read the rests from the last one to the first one: {said}.")
    places = [f"{_DIGITS.index(d)}·{base ** (len(said) - 1 - i)}" for i, d in enumerate(said) if d != "0"]
    b.result({"Decimal": value, name.title(): said})
    b.step("Check it", f"{' + '.join(places[:5])}{' + …' if len(places) > 5 else ''} = {value}. So {value} is {said} in the {name} system.")


@method("Binary to decimal", r"(?:binary|bin|hex\w*|octal)(?: numbers?)? to (?:decimal|dec|denary)|convert\w* [01]{3,} (?:in)?to decimal", "to")
def binary_to_decimal(b: Board, ask: Ask) -> None:
    base = 16 if ask.has(r"hex\w*") else 8 if ask.has("octal") else 2
    found = re.findall({2: r"\b[01]{2,12}\b", 8: r"\b[0-7]{2,6}\b", 16: r"\b(?=[0-9A-Fa-f]*\d)[0-9A-Fa-f]{2,6}\b"}[base], ask.raw)
    said = (found[0] if found else {2: "101101", 8: "157", 16: "2F"}[base]).upper()
    row = _bits(b, "d", said, 40, size=min(60, 620 / len(said)))
    n = len(said)
    for i in range(n):
        b.text(f"p{i}", row.middle(i), 112, base ** (n - 1 - i), "accent", 14)
    b.step("What each place is worth", f"The last place is worth 1. Each place further to the left is worth {base} times as much.")
    total = 0
    for i, digit in enumerate(said):
        worth = _DIGITS.index(digit) * base ** (n - 1 - i)
        total += worth
        row.look(i)
        if worth:
            b.box(f"w{i}", row.x(i), 130, row.size, 36, worth, "soft")
        else:
            row.tone("faint", i)
        b.text("sum", WIDTH / 2, 208, f"together: {total}", "", 17)
        b.step(f"Digit {digit}", f"{_DIGITS.index(digit)} · {base ** (n - 1 - i)} = {worth}." if worth else "A 0 adds nothing.", minor=n > 8)
    b.result({"As written": said, "Decimal": total})
    b.step("Add them up", f"{said} is {total}.")


@method("Binary addition", r"(?:binary addition|add(?:ing|ition)?(?: of)? (?:two )?binary(?: numbers?)?|add [01]{2,} and [01]{2,})")
def binary_addition(b: Board, ask: Ask) -> None:
    found = re.findall(r"\b[01]{2,10}\b", ask.raw)
    first, second = found[:2] if len(found) > 1 else ("1011", "110")
    n = max(len(first), len(second)) + 1
    first, second = first.zfill(n), second.zfill(n)
    size = min(50, 560 / n)
    left = WIDTH / 2 - n * (size + 6) / 2
    carry = Row(b, "c", [""] * n, 24, size=size, left=left, numbers=False, gap=6, tone="flat")
    rows = [_bits(b, key, bits, y, size=size, left=left) for key, bits, y in (("a", first, 76), ("b", second, 134))]
    result = Row(b, "r", [""] * n, 208, size=size, left=left, numbers=False, gap=6)
    b.text("plus", left - 26, 134 + size / 2 + 5, "+", "", 22)
    b.text("cr", left - 16, 24 + size / 2 + 5, "carry", "soft", 13, "right")
    b.line("l", left - 30, 196, left + n * (size + 6), 196)
    b.step("Like on paper", "We add from right to left, as with normal numbers. But 1 + 1 is 10: write 0 and carry 1.")
    over = 0
    for i in range(n - 1, -1, -1):
        x, y = int(first[i]), int(second[i])
        total = x + y + over
        for row in rows:
            row.look(i)
        carry.look(i)
        result.set(i, str(total % 2), "done")
        parts = f"{x} + {y}" + (f" + {over} (carried)" if over else "")
        over = total // 2
        if i and over:
            carry.set(i - 1, "1", "warn")
        b.step(f"Place {n - i}", f"{parts} = {total}, in binary {total:b}. We write {total % 2}{' and carry 1' if over else ''}.")
    a, c = int(first, 2), int(second, 2)
    b.result({"Binary": f"{a + c:b}", "Decimal": f"{a} + {c} = {a + c}"})
    b.step("Check it", f"{a} + {c} = {a + c}, and {a + c:b} is {a + c}. Right!")


@method("Two's complement", r"(?:two'?s|2'?s)[- ]complement|negative (?:binary )?numbers? in (?:binary|computers?)|binary subtraction|signed (?:binary|integers?)")
def twos_complement(b: Board, ask: Ask) -> None:
    value = abs(int(next((n for n in re.findall(r"-?\b\d{1,3}\b", ask.text) if 0 < abs(int(n)) < 128), "5")))
    plus = f"{value:08b}"
    turned = "".join("1" if c == "0" else "0" for c in plus)
    minus = f"{256 - value:08b}"
    row = _bits(b, "a", plus, 30)
    b.text("t1", row.left - 14, 56, f"{value}", "soft", 14, "right")
    b.step("How to write a minus?", f"A computer only has 0 and 1. This is {value} with 8 bits. How can it write −{value}?")
    second = _bits(b, "b", turned, 100)
    second.look(*range(8))
    b.text("t2", row.left - 14, 126, "turned", "soft", 14, "right")
    b.step("Turn all bits around", "Every 0 becomes a 1, and every 1 becomes a 0.")
    third = _bits(b, "c", minus, 170)
    b.text("t3", row.left - 14, 196, "+ 1", "soft", 14, "right")
    third.look(*(i for i in range(8) if minus[i] != turned[i]))
    b.step("Add 1", f"One more, and we have −{value}: {minus}. If the first bit is 1, the number is negative.")
    third.tone("done", *range(8))
    b.result({f"{value}": plus, f"−{value}": minus, "8 bits hold": "−128 to 127"})
    b.step("Why it is clever", f"{plus} + {minus} gives nothing but zeros in 8 bits. So the computer can subtract by adding.")


_GATES = {
    "AND": (lambda x, y: x & y, "1 only if both are 1"),
    "OR": (lambda x, y: x | y, "1 if at least one is 1"),
    "XOR": (lambda x, y: x ^ y, "1 if they are different"),
    "NAND": (lambda x, y: 1 - (x & y), "the opposite of AND"),
    "NOR": (lambda x, y: 1 - (x | y), "the opposite of OR"),
    "XNOR": (lambda x, y: 1 - (x ^ y), "1 if both are the same"),
}


@method("Logic gates", r"(?:(?:and|or|not|nand|nor|xor|xnor)(?:,? (?:and )?(?:or|not|nand|nor|xor|xnor))* gates?|(?:basic |universal |digital )?logic(?:al)? gates?|truth tables?|boolean (?:algebra|logic))")
def gates(b: Board, ask: Ask) -> None:
    named = [g for g in _GATES if re.search(rf"\b{g.lower()}\b(?! the\b)", re.sub(r"\band (?=\w+ gates?)|(?<=\w) and (?!gate)", " ", ask.text))]
    if ask.has("and gate"):
        named = ["AND", *(g for g in named if g != "AND")]
    shown = named or ["AND", "OR", "XOR", "NAND"]
    table = Table(b, "t", 4, 2 + len(shown), y=50, w=100, h=40, head=("A", "B", *shown))
    for r in range(4):
        for c in range(2):
            table.set(r, c, r >> (1 - c) & 1)
    rules = "; ".join(f"{g}: {_GATES[g][1]}" for g in shown[:4])
    b.step("Yes or no", f"A gate gets two signals, each 0 or 1, and gives one back. {rules}.")
    for r in range(4):
        x, y = r >> 1, r & 1
        table.look((r, 0), (r, 1))
        out = []
        for c, gate in enumerate(shown):
            value = _GATES[gate][0](x, y)
            table.set(r, 2 + c, value, "done" if value else "")
            out.append(f"{gate} gives {value}")
        b.step(f"A = {x}, B = {y}", f"{listed(out)}.")
    b.result({"Made of": "transistors", "NAND alone": "can build all others"})
    b.step("The bricks of a computer", "Every processor consists of billions of such gates. Together they add, compare and remember.")


@method("Adder circuits", r"(?:half|full)[- ]adders?(?: circuits?| truth table)*|ripple[- ]carry adder")
def adder(b: Board, ask: Ask) -> None:
    full = ask.has("full|ripple")
    count = 8 if full else 4
    head = ("A", "B", *(["carry in"] if full else []), "sum", "carry")
    table = Table(b, "t", count, len(head), y=24, w=104, h=30, head=head)
    b.step("Adding with gates", "How can switches add? With only two gates: XOR gives the sum, AND gives the carry." if not full else "A full adder adds three bits: A, B and the carry from the place before.")
    for r in range(count):
        bits = [int(c) for c in f"{r:0{3 if full else 2}b}"]
        for c, bit in enumerate(bits):
            table.set(r, c, bit)
        table.set(r, len(bits), sum(bits) % 2, "done" if sum(bits) % 2 else "")
        table.set(r, len(bits) + 1, sum(bits) // 2, "warn" if sum(bits) // 2 else "")
        table.look(*((r, c) for c in range(len(bits))))
        b.step(f"{' + '.join(map(str, bits))} = {sum(bits)}", f"In binary that is {sum(bits):02b}: the sum is {sum(bits) % 2}, and the carry is {sum(bits) // 2}.")
    b.result({"Sum": "A xor B" + (" xor C" if full else ""), "Carry": "A and B" + (" or C and (A xor B)" if full else "")})
    b.step("Many in a row", "One full adder for each bit, side by side, and a processor can add numbers of any size.")


@method("IEEE 754 floating point", r"(?:ieee[- ]?754|floating[- ]point(?: numbers?| representation)?|floats? in (?:memory|binary))(?: format| representation)?")
def floating(b: Board, ask: Ask) -> None:
    value = float(next((n for n in re.findall(r"-?\d+\.\d+", ask.text)), "-6.25"))
    raw = struct.unpack(">I", struct.pack(">f", value))[0]
    bits = f"{raw:032b}"
    sign, power, rest = bits[0], int(bits[1:9], 2), bits[9:]
    size, left = 20.5, 27
    tones = ["bad"] + ["warn"] * 8 + ["soft"] * 23
    b.big(str(value))
    b.step("32 bits for a number", f"How does a computer store {value}? With one bit for the sign, 8 for the size and 23 for the digits.")
    whole = f"{int(abs(value)):b}"
    after, part = "", abs(value) - int(abs(value))
    while part and len(after) < 10:
        part *= 2
        after += str(int(part))
        part -= int(part)
    b.text("l1", WIDTH / 2, 50, f"{abs(value)} = {whole}{'.' + after if after else ''} in binary", "", 17)
    b.step("In binary", f"The part before the point is {whole}, and after it {after or '0'}.")
    b.text("l2", WIDTH / 2, 88, f"= {'1.' + (rest[:10].rstrip('0') or '0')} · 2^{power - 127}", "", 17)
    b.step("Move the point", "The point moves until only one 1 stands before it. We remember by how many places it moved.")

    def show(start: int, end: int) -> None:
        for i in range(start, end):
            b.box(f"b{i}", left + i * 22, 130, size, 34, bits[i], tones[i])

    show(0, 1)
    b.text("t0", left + 8, 186, "sign", "bad", 12)
    b.step("The sign", f"{'1 means minus' if sign == '1' else '0 means plus'}.")
    show(1, 9)
    b.text("t1", left + 5 * 22, 186, f"{power - 127} + 127 = {power}", "accent", 12)
    b.step("The size", f"The point moved by {power - 127}. Computers add 127 so that it is never negative: {power}.")
    show(9, 32)
    b.text("t2", left + 20 * 22, 186, "digits after the point", "soft", 12)
    b.step("The digits", "The 1 before the point is always there, so it is not even stored. The rest are the digits.")
    b.result({"Hex": f"0x{raw:08X}", "Exact": "yes" if struct.unpack(">f", struct.pack(">f", value))[0] == value else "no, rounded"})
    b.step("Not every number fits", "0.1 has endless digits in binary, so it is rounded. That is why 0.1 + 0.2 is not exactly 0.3.")


@method("Bitwise operations", r"bitwise(?: operat(?:ions?|ors?))?|bit (?:shift\w*|manipulation|masks?)|(?:left|right) shift")
def bitwise(b: Board, ask: Ask) -> None:
    x, y = (int(v) & 255 for v in ask.numbers([12, 10], least=2, most=2, low=0, high=255))
    n = 8 if max(x, y) > 15 else 4
    size = 48 if n == 4 else 40
    left = WIDTH / 2 - n * (size + 6) / 2
    rows = [_bits(b, "a", f"{x:0{n}b}", 24, size=size, left=left), _bits(b, "b", f"{y:0{n}b}", 82, size=size, left=left)]
    b.text("ta", left - 16, 24 + size / 2 + 5, x, "soft", 15, "right")
    b.text("tb", left - 16, 82 + size / 2 + 5, y, "soft", 15, "right")
    b.line("l", left - 50, 142, left + n * (size + 6), 142)
    b.step("Bit by bit", f"{x} and {y} in binary. These operations look at every column by itself.")
    for name, sign, value, rule in (("AND", "&", x & y, "1 if both are 1"), ("OR", "|", x | y, "1 if one of them is 1"), ("XOR", "^", x ^ y, "1 if they are different")):
        result = _bits(b, "r", f"{value:0{n}b}", 154, size=size, left=left, tone="soft")
        result.look(*(i for i in range(n) if value >> (n - 1 - i) & 1), tone="done")
        b.text("tr", left - 16, 154 + size / 2 + 5, f"{x} {sign} {y}", "accent", 15, "right")
        b.text("te", left + n * (size + 6) + 10, 154 + size / 2 + 5, f"= {value}", "accent", 15, "left")
        b.step(f"{name}: {x} {sign} {y} = {value}", f"{name} gives {rule}.")
    b.remove("b*", "tb")
    _bits(b, "r", f"{x << 1 & (2**n - 1):0{n}b}", 154, size=size, left=left, tone="done")
    b.text("tr", left - 16, 154 + size / 2 + 5, f"{x} << 1", "accent", 15, "right")
    b.text("te", left + n * (size + 6) + 10, 154 + size / 2 + 5, f"= {x << 1 & (2**n - 1)}", "accent", 15, "left")
    for row in rows[:1]:
        row.look(*range(n))
    b.step("Shift to the left", "All bits move one place to the left, and a 0 comes in. " + ("That is the same as times 2." if x << 1 < 2**n else "The first bit falls out."))


@method("Subnetting", r"subnet(?:ting|s)?(?: masks?)?|cidr(?: notation)?|ip address(?:es|ing)?(?: classes)?")
def subnetting(b: Board, ask: Ask) -> None:
    found = re.search(r"\b((?:\d{1,3}\.){3}\d{1,3})\s*/\s*(\d{1,2})\b", ask.text)
    address, prefix = (found[1], int(found[2])) if found else ("192.168.10.77", 26)
    parts = [int(p) for p in address.split(".")]
    if any(p > 255 for p in parts) or not 8 <= prefix <= 30:
        parts, prefix = [192, 168, 10, 77], 26
    value = int.from_bytes(bytes(parts))
    mask = (0xFFFFFFFF << (32 - prefix)) & 0xFFFFFFFF

    def dotted(v: int) -> str:
        return ".".join(str(p) for p in v.to_bytes(4))

    def show(key: str, v: int, y: float, name: str) -> None:
        for i in range(32):
            b.box(f"{key}{i}", 86 + i * 19.6 + i // 8 * 8, y, 18.4, 28, v >> (31 - i) & 1, "soft" if i < prefix else "warn", size=12)
        b.text(f"{key}t", 78, y + 19, name, "soft", 13, "right")
        b.text(f"{key}d", 410, y + 46, dotted(v), "", 14)

    show("a", value, 20, "address")
    b.step("32 bits", f"{dotted(value)}/{prefix} means: the first {prefix} bits name the network, and the other {32 - prefix} name the computer in it.")
    show("m", mask, 92, "mask")
    b.step("The mask", f"The mask has {prefix} ones. As numbers, it is {dotted(mask)}.")
    show("n", value & mask, 164, "network")
    b.step("The network", f"Where the mask is 0, all bits become 0. So the network is {dotted(value & mask)}.")
    last = value & mask | ~mask & 0xFFFFFFFF
    show("l", last, 236, "last one")
    b.step("The last address", f"With ones instead, we get {dotted(last)}. It speaks to all computers of the network at once: the broadcast.")
    b.result({"Network": f"{dotted(value & mask)}/{prefix}", "Computers": f"2^{32 - prefix} − 2 = {2 ** (32 - prefix) - 2}", "From": dotted((value & mask) + 1), "To": dotted(last - 1)})
    b.step("Who fits in", f"{2 ** (32 - prefix)} addresses, minus the first and the last one: {2 ** (32 - prefix) - 2} computers.")


@method("CRC", r"crc(?: error)?(?: detection| check| calculation| algorithm)*|cyclic redundancy check\w*")
def crc(b: Board, ask: Ask) -> None:
    found = re.findall(r"\b[01]{3,14}\b", ask.raw)
    data, key = found[:2] if len(found) > 1 and found[1][0] == "1" and len(found[1]) < 6 else ("1101011011", "10011")
    n = len(key) - 1
    size = min(42, 640 / (len(data) + n))
    left = WIDTH / 2 - (len(data) + n) * (size + 5) / 2
    row = Row(b, "a", list(data + "0" * n), 40, size=size, left=left, numbers=False, gap=5)
    row.tone("warn", *range(len(data), len(data) + n))
    b.step("Add zeros", f"The data is {data}, and the key is {key}. We put {n} zeros behind the data.")
    work = [int(c) for c in data + "0" * n]
    for i in range(len(data)):
        if not work[i]:
            continue
        before = "".join(map(str, work[i : i + n + 1]))
        for k, c in enumerate(key):
            b.box(f"k{k}", row.x(i + k), 40 + size + 26, size, size, c, "active", deep=True)
            work[i + k] ^= int(c)
        for k in range(n + 1):
            row.set(i + k, str(work[i + k]), "faint" if i + k < len(data) and not work[i + k] and k == 0 else "")
        row.frame("w", i, i + n)
        after = "".join(map(str, work[i : i + n + 1]))
        b.step(f"At the 1 in place {i + 1}", f"{before} xor {key} = {after}. The key always starts at the next 1.")
    rest = "".join(map(str, work[-n:]))
    b.remove("k*")
    for i, c in enumerate(data + rest):
        row.set(i, c, "" if i < len(data) else "done")
    b.result({"Rest": rest, "Sent": data + rest})
    b.step("The rest goes along", f"The rest {rest} is sent behind the data. The receiver divides again. If its rest is 0, nothing was changed on the way.")


@method("Hamming code", r"hamming(?: code| distance)?(?: error (?:correction|detection))?|error[- ]correct(?:ion|ing)(?: codes?)?|parity bits?(?: check)?")
def hamming(b: Board, ask: Ask) -> None:
    data = next((d for d in re.findall(r"\b[01]{4}\b", ask.raw)), "1011")
    code = [0] * 8
    for place, bit in zip((3, 5, 6, 7), data, strict=True):
        code[place] = int(bit)
    row = Row(b, "a", [str(code[i]) if i in (3, 5, 6, 7) else "?" for i in range(1, 8)], 50, size=64, first=1)
    row.tone("warn", 0, 1, 3)
    b.step("Four bits and three guards", f"The data {data} goes to the places 3, 5, 6 and 7. The places 1, 2 and 4 are guards.")
    for p in (1, 2, 4):
        group = [i for i in range(1, 8) if i & p]
        code[p] = sum(code[i] for i in group) % 2
        row.set(p - 1, str(code[p]), "warn")
        row.look(*(i - 1 for i in group if i != p), tone="soft")
        row.look(p - 1)
        b.step(f"Guard {p}", f"It watches the places {listed(group)}. The number of ones must be even, so the guard is {code[p]}.")
    wrong = 5
    code[wrong] ^= 1
    row.set(wrong - 1, str(code[wrong]), "bad")
    b.step("Something goes wrong", f"On the way, the bit at place {wrong} is turned around. Nobody tells the receiver.")
    bad = [p for p in (1, 2, 4) if sum(code[i] for i in range(1, 8) if i & p) % 2]
    row.look(*(p - 1 for p in bad), tone="bad")
    b.step("The guards raise the alarm", f"The guards {listed(bad)} count an odd number of ones. {' + '.join(map(str, bad))} = {sum(bad)}: the mistake is at place {sum(bad)}!")
    code[wrong] ^= 1
    row.set(wrong - 1, str(code[wrong]), "done")
    b.result({"Code word": "".join(map(str, code[1:])), "Repairs": "one wrong bit"})
    b.step("Repaired", "The receiver turns the bit back. Memory in servers and messages from space probes repair themselves like this.")


@method("Caesar cipher", r"c(?:ae|e)sar'?s?(?: ciphers?| encryption| code| shift)?|shift cipher|rot13|substitution cipher|(?:how )?encryption basics|simple encryption")
def caesar(b: Board, ask: Ask) -> None:
    word = ask.word("HELLO", most=10).upper()
    word = word if word.isalpha() else "HELLO"
    shift = int(ask.number("shift|key|by|move", 13 if ask.has("rot13") else 3, 1, 25))
    row = Row(b, "a", list(word), 40, numbers=False)
    out = Row(b, "o", ["?"] * len(word), 160, numbers=False, tone="faint")
    b.step("Move the alphabet", f"Every letter is replaced by the one {shift} places further on. {shift} is the secret key.")
    for i, c in enumerate(word):
        new = chr((ord(c) - 65 + shift) % 26 + 65)
        out.set(i, new, "done")
        row.look(i)
        b.line("way", row.middle(i), 90, row.middle(i), 150, text=f"+{shift}", tone="accent", arrow=True, once=True)
        b.step(f"{c} becomes {new}", f"{shift} letters after {c} comes {new}." + (" After Z it goes on with A." if ord(c) + shift > 90 else ""))
    b.result({"Secret": "".join(out.values), "Possible keys": 25})
    b.step("Easy to break", "There are only 25 keys, so anybody can try them all. A modern one, such as AES-256, has more keys than there are atoms on earth.")


@method("RSA encryption", r"rsa(?: algorithm| encryption| cryptosystem| key\w*)*|public[- ]key (?:cryptography|encryption)|asymmetric (?:encryption|cryptography)")
def rsa(b: Board, ask: Ask) -> None:
    p, q = int(ask.number("p", 5, 3, 97)), int(ask.number("q", 11, 3, 97))
    if p == q or any(v % d == 0 for v in (p, q) for d in range(2, int(v**0.5) + 1)):
        p, q = 5, 11
    n, phi = p * q, (p - 1) * (q - 1)
    from math import gcd

    e = next(k for k in range(3, phi) if gcd(k, phi) == 1)
    d = pow(e, -1, phi)
    message = int(ask.number("message|m", 9, 2, n - 1))
    secret = pow(message, e, n)

    def line(i: int, left: str, right: str, tone: str = "") -> None:
        b.box(f"l{i}", 90, 20 + i * 42, 270, 36, left, tone or "head")
        b.box(f"r{i}", 366, 20 + i * 42, 304, 36, right, tone)

    line(0, "two secret primes", f"p = {p},  q = {q}")
    b.step("Two primes", "It begins with two prime numbers that nobody may know. Real ones have hundreds of digits.")
    line(1, "n = p · q", f"{p} · {q} = {n}")
    b.step("Multiply", f"n = {n} may be known by everybody. With huge primes, nobody can find out which two were multiplied.")
    line(2, "(p − 1) · (q − 1)", f"{p - 1} · {q - 1} = {phi}")
    b.step("One more number", f"This one, {phi}, stays secret. It helps to find both keys.")
    line(3, "public key: e, n", f"{e}, {n}", "soft")
    line(4, "private key: d, n", f"{d}, {n}", "warn")
    b.step("Two keys", f"They belong together: {e} · {d} = {e * d}, and that is 1 more than a multiple of {phi}. One key locks, only the other one opens.")
    line(5, "lock: message^e mod n", f"{message}^{e} mod {n} = {secret}", "active")
    b.step("Lock it", f"Anybody can lock the message {message} with the public key. Out comes {secret}.")
    line(6, "open: secret^d mod n", f"{secret}^{d} mod {n} = {pow(secret, d, n)}", "done")
    b.step("Open it", f"Only the private key turns {secret} back into {message}.")


@method("Diffie–Hellman", r"diffie[- –]?hellman(?: key exchange| algorithm)*|key exchange")
def diffie_hellman(b: Board, ask: Ask) -> None:
    p, g, a, c = 23, 5, 6, 15
    lanes = Lanes(b, [("Asha", "user"), ("Spy", "eye"), ("Ravi", "user")], down=38)
    b.step("A secret in public", f"Asha and Ravi want a common secret number, but the spy hears everything. All know the numbers {p} and {g}.")
    lanes.note("Asha", f"secret: {a}")
    lanes.note("Ravi", f"secret: {c}")
    b.step("Everybody thinks of a number", "Both choose a secret number and tell it to nobody.")
    lanes.send("Asha", "Ravi", f"{g}^{a} mod {p} = {pow(g, a, p)}")
    b.step("Asha sends", f"She calculates {g} to the power of {a}, and sends only the rest when dividing by {p}: {pow(g, a, p)}.")
    lanes.send("Ravi", "Asha", f"{g}^{c} mod {p} = {pow(g, c, p)}")
    b.step("Ravi sends", f"He does the same with his number: {pow(g, c, p)}.".replace("He does", "Ravi does").replace("his", "the other secret"))
    lanes.note("Asha", f"{pow(g, c, p)}^{a} mod {p} = {pow(g, a * c, p)}", "done")
    lanes.note("Ravi", f"{pow(g, a, p)}^{c} mod {p} = {pow(g, a * c, p)}", "done")
    b.step("The same result", f"Both use what they got with their own secret, and both get {pow(g, a * c, p)}.")
    lanes.note("Spy", "?", "bad")
    b.step("The spy cannot do it", f"The spy knows {p}, {g}, {pow(g, a, p)} and {pow(g, c, p)}, but no secret. With huge numbers, it would take longer than the world exists.")


@method("Hash functions", r"(?:cryptographic )?hash functions?|sha[- ]?(?:1|2|256|512)|md5|password hashing|hash(?:es)? of passwords?")
def hashing(b: Board, ask: Ask) -> None:
    word = ask.word("hello", most=12)
    other = word[:-1] + ("p" if word[-1] != "p" else "q")
    b.big(f"{word}  →  ?")
    b.step("A fingerprint", "A hash function turns any text into a number of always the same length. It is like a fingerprint.")

    def show(i: int, text: str, tone: str) -> str:
        found = hashlib.sha256(text.encode()).hexdigest()
        b.box(f"w{i}", 30, 24 + i * 78, 150, 44, text, tone, deep=True)
        b.line(f"a{i}", 194, 46 + i * 78, 246, 46 + i * 78, arrow=True, tone="accent")
        b.box(f"h{i}", 250, 24 + i * 78, 480, 44, f"{found[:32]}\n{found[32:]}", "soft", size=13)
        return found

    first = show(0, word, "")
    b.step(f"The hash of “{word}”", "64 signs come out, for every text. The same text always gives the same ones.")
    second = show(1, other, "warn")
    same = sum(x == y for x, y in zip(first, second, strict=True))
    b.step("One letter is different", f"Only one letter has changed, but the whole fingerprint is another one. Just {same} of 64 signs are the same, by chance.")
    show(2, "a whole book", "")
    b.step("Any length", "It does not matter whether it is a word or a whole book. The hash is always 64 signs long.")
    b.line("back", 246, 270, 194, 270, tone="bad", dash=True, arrow=True)
    b.text("no", 220, 262, "✕", "bad", 16)
    b.step("There is no way back", "Nobody can calculate the text from the hash. So websites store the hash of your password, and not the password.")


@method("Blockchain", r"block ?chains?(?: technology| basics)?|bitcoin(?: mining)?|proof of work")
def blockchain(b: Board, ask: Ask) -> None:
    texts = ["Asha → Ravi: 5", "Ravi → Meera: 2", "Meera → Asha: 1"]

    def block(i: int, text: str, before: str, tone: str = "") -> str:
        own = hashlib.sha256(f"{before}{text}".encode()).hexdigest()[:8]
        x = 24 + i * 246
        b.box(f"b{i}", x, 40, 208, 150, "", tone or "head", round=8)
        b.text(f"n{i}", x + 104, 62, f"block {i + 1}", "soft", 13, bold=True)
        b.box(f"t{i}", x + 10, 74, 188, 32, text, "", size=13)
        b.text(f"p{i}", x + 12, 132, f"before: {before}", "faint", 13, "left")
        b.text(f"h{i}", x + 12, 160, f"own: {own}", "accent", 13, "left")
        return own

    before, all_hashes = "00000000", []
    for i, text in enumerate(texts):
        own = block(i, text, before)
        b.look(f"b{i}", tone="soft")
        if i:
            b.line(f"l{i}", 24 + i * 246 - 4, 130, 24 + (i - 1) * 246 + 212, 158, tone="accent", arrow=True)
        b.step(f"Block {i + 1}", "A block holds data, here a payment, and its own fingerprint. The first one has nothing before it." if not i else f"It also holds the fingerprint of the block before: {before}. So the blocks are chained together.")
        all_hashes.append(own)
        before = own
    fake = block(0, "Asha → Ravi: 500", "00000000", "bad")
    b.step("Somebody cheats", f"Someone changes 5 to 500. But then the fingerprint of block 1 is another one: {fake} instead of {all_hashes[0]}.")
    b.tone("bad", "b1", "l1")
    b.look("p1", tone="bad")
    b.step("The chain breaks", f"Block 2 still says {all_hashes[0]}. It does not fit any more, and everybody sees it.")
    b.result({"Copies": "on thousands of computers", "To cheat": "change all of them at once"})
    b.step("Why it is trusted", "Everybody has a copy of the chain. A change would have to be made in all blocks after it, and on most computers.")
