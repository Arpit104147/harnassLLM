"""Biology, chemistry and the sky."""

from __future__ import annotations

import math
import re
from itertools import product

from harnass.engine.animation_board import WIDTH, Board, Plot, Table, listed, number
from harnass.engine.animation_methods.base import Ask, method


_RNA = {"A": "U", "T": "A", "C": "G", "G": "C"}
_PAIR = {"A": "T", "T": "A", "C": "G", "G": "C"}
_ACIDS = "FFLLSSSSYY..CC.WLLLLPPPPHHQQRRRRIIIMTTTTNNKKSSRRVVVVAAAADDEEGGGG"
_NAMES = {"M": "Met", "F": "Phe", "L": "Leu", "S": "Ser", "Y": "Tyr", "C": "Cys", "W": "Trp", "P": "Pro", "H": "His", "Q": "Gln", "R": "Arg", "I": "Ile", "T": "Thr", "N": "Asn", "K": "Lys", "V": "Val", "A": "Ala", "D": "Asp", "E": "Glu", "G": "Gly", ".": "stop"}


def _strand(b: Board, key: str, letters: str, y: float, tone: str = "", shown: int = 99) -> list[float]:
    w = min(46, 640 / len(letters))
    left = WIDTH / 2 - w * len(letters) / 2 + 20
    for i, letter in enumerate(letters[:shown]):
        b.box(f"{key}{i}", left + i * w, y, w - 4, 34, letter, tone, deep=False, round=5)
    return [left + i * w for i in range(len(letters))]


@method("DNA to protein", r"(?:dna )?(?:transcription and translation|transcription(?! of (?:audio|speech|a ))|translation of (?:m?rna|dna)|protein synthesis|dna to (?:rna|protein)|central dogma|genetic code|codons?|gene expression|m?rna(?: vaccines?)?)")
def protein(b: Board, ask: Ask) -> None:
    found = re.search(r"\b[ACGT]{6,15}\b", ask.raw)
    dna = found[0] if found else "TACAAAGTCATT"
    dna = dna[: len(dna) // 3 * 3]
    places = _strand(b, "d", dna, 30, "soft")
    b.text("dt", places[0] - 14, 52, "DNA", "soft", 14, "right")
    b.step("The plan", "DNA is the plan of life, written with four letters: A, C, G and T. It stays safely in the nucleus of the cell.")
    rna = "".join(_RNA[c] for c in dna)
    for shown in (3, len(rna)):
        _strand(b, "r", rna, 100, "warn", shown)
        b.text("rt", places[0] - 14, 122, "mRNA", "soft", 14, "right")
        b.look(*(f"d{i}" for i in range(shown)))
        b.step("A copy" if shown == 3 else "The copy is ready", f"An enzyme copies it letter by letter: {', '.join(f'{dna[i]} becomes {rna[i]}' for i in range(3))}." if shown == 3 else "This copy is called messenger RNA. It has U instead of T, and leaves the nucleus.")
    w = places[1] - places[0]
    chain = []
    for k in range(0, len(rna), 3):
        codon = rna[k : k + 3]
        index = "UCAG".index(codon[0]) * 16 + "UCAG".index(codon[1]) * 4 + "UCAG".index(codon[2])
        name = _NAMES[_ACIDS[index]]
        chain.append(name)
        b.look(*(f"r{i}" for i in range(k, k + 3)))
        x = places[k] + 1.5 * w - 2
        b.dot(f"a{k}", x, 206, name, "bad" if name == "stop" else "done", 26)
        if k and name != "stop":
            b.line(f"c{k}", places[k - 3] + 1.5 * w + 24, 206, x - 28, 206)
        b.step(f"{codon} means {name}", "The ribosome reads three letters at a time. " + ("This word says: the end. The protein is finished." if name == "stop" else "Each word stands for one amino acid." + (" AUG is always the beginning." if codon == "AUG" else "")))
        if name == "stop":
            break
    b.result({"Protein": "–".join(c for c in chain if c != "stop"), "Letters per word": 3})
    b.step("From plan to body", "The chain folds up and becomes a protein: a muscle, an enzyme or a hair. Real ones have hundreds of parts.")


@method("DNA replication", r"dna(?: replication| copying| structure| double helix)?|replication of dna|double helix")
def replication(b: Board, ask: Ask) -> None:
    found = re.search(r"\b[ACGT]{5,12}\b", ask.raw)
    top = found[0] if found else "ATCGGATC"
    low = "".join(_PAIR[c] for c in top)

    def strand(key: str, letters: str, y: float, tone: str, shown: int = 99) -> None:
        _strand(b, key, letters, y, tone, shown)

    strand("a", top, 100, "soft")
    strand("z", low, 138, "warn")
    b.step("Two strands", "DNA has two strands. A always stands opposite of T, and C opposite of G.")
    strand("a", top, 40, "soft")
    strand("z", low, 208, "warn")
    b.step("Unzip", "Before a cell divides, an enzyme called helicase opens the DNA like a zip.")
    for shown in (3, len(top)):
        strand("n", low, 78, "done", shown)
        strand("m", top, 170, "done", shown)
        b.step("Find the partners" if shown == 3 else "Two copies", "To each letter comes the one that fits: T to A, G to C. There is only one possibility." if shown == 3 else "Now there are two DNA molecules, exactly the same. Each one has an old and a new strand.")
    b.result({"Old strand": top, "New partner": low, "Mistakes": "about 1 in a billion"})
    b.step("Why it is clever", "Because each letter has only one partner, one half is enough to build the other one. So life copies itself.")


@method("Punnett square", r"punnett squares?|mendel(?:'s|ian)?(?: laws?| genetics| inheritance| pea\w*)*|(?:monohybrid|dihybrid) cross|dominant and recessive(?: genes| alleles)?|inheritance of (?:traits|eye colou?r)")
def punnett(b: Board, ask: Ask) -> None:
    found = re.search(r"\b([A-Z])([A-Za-z])\s*(?:x|×|and|with)\s*([A-Za-z])([A-Za-z])\b", ask.raw)
    good = found and len({g.lower() for g in found.groups()}) == 1
    mother, father = (found[1] + found[2], found[3] + found[4]) if good else ("Aa", "Aa")
    big = mother[0].upper()
    table = Table(b, "t", 2, 2, y=70, w=110, h=70, head=list(father), side=list(mother), side_w=70)
    b.text("f", table.left + 110, 54, "from the father", "soft", 13)
    b.text("m", table.left - 88, 160, "from the mother", "soft", 13, "right")
    b.step("Two genes each", f"Every plant has two genes for the colour. Both parents are {mother} and {father}. {big} means purple, {big.lower()} means white.")
    kinds = []
    for r in range(2):
        for c in range(2):
            pair = "".join(sorted(mother[r] + father[c]))
            kinds.append(pair)
            purple = big in pair
            table.set(r, c, pair, "active" if purple else "")
            table.look((r, c), tone="active" if purple else "soft")
            b.look(f"th{c}", f"ts{r}", tone="warn")
            b.step(f"{mother[r]} and {father[c]}", f"The child gets {mother[r]} from the mother and {father[c]} from the father: {pair}. " + ("It is purple, because one " + big + " is enough." if purple else "It is white, because there is no " + big + "."))
    purple = sum(big in k for k in kinds)
    b.result({"Purple": f"{purple} of 4", "White": f"{4 - purple} of 4", "Genes": ", ".join(f"{kinds.count(k)}× {k}" for k in sorted(set(kinds)))})
    b.step("The chances", f"{purple * 25} % are purple, and {100 - purple * 25} % white. So two purple parents can have a white child." if mother == father == big + big.lower() else f"{purple * 25} % are purple, and {100 - purple * 25} % white.")


_ELEMENTS = "hydrogen helium lithium beryllium boron carbon nitrogen oxygen fluorine neon sodium magnesium aluminium silicon phosphorus sulfur chlorine argon potassium calcium scandium titanium vanadium chromium manganese iron cobalt nickel copper zinc".split()
_SHORT = "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn".split()
_SHELLS = {21: (2, 8, 9, 2), 22: (2, 8, 10, 2), 23: (2, 8, 11, 2), 24: (2, 8, 13, 1), 25: (2, 8, 13, 2), 26: (2, 8, 14, 2), 27: (2, 8, 15, 2), 28: (2, 8, 16, 2), 29: (2, 8, 18, 1), 30: (2, 8, 18, 2)}


def shells(n: int) -> tuple[int, ...]:
    """Return how many electrons each shell of an element has."""
    if n in _SHELLS:
        return _SHELLS[n]
    found = []
    for room in (2, 8, 8, 2):
        if n > 0:
            found.append(min(room, n))
            n -= room
    return tuple(found)


@method("Structure of an atom", rf"(?:structure of (?:an? |the )?)?(?:{'|'.join(_ELEMENTS)}|aluminum|sulphur) atom|(?:atomic|atom'?s?|electronic|electron) (?:structure|model|configuration|shells?)(?: of (?:{'|'.join(_ELEMENTS)}))?|bohr(?:'s)?(?: atomic)? model|structure of (?:an |the )?atom|electron shells?|(?:parts of an? )?atoms?")
def atom(b: Board, ask: Ask) -> None:
    n = next((i for i, name in enumerate(_ELEMENTS, 1) if ask.has(name)), 11)
    name, short, rings = _ELEMENTS[n - 1], _SHORT[n - 1], shells(n)
    cx, cy = 300, 158
    b.dot("core", cx, cy, short, "active", 26)
    b.step("The nucleus", f"In the middle of a {name} atom is a tiny nucleus with {n} protons. They are positive, and make it {name}.")
    k = 0
    for ring, count in enumerate(rings):
        r = 52 + ring * 30
        b.path(f"o{ring}", [(cx + r * math.cos(math.radians(t)), cy + r * math.sin(math.radians(t))) for t in range(0, 361, 6)], "soft")
        for i in range(count):
            angle = 2 * math.pi * i / count - math.pi / 2
            b.dot(f"e{k}", cx + r * math.cos(angle), cy + r * math.sin(angle), "", "done", 6)
            k += 1
        b.text(f"t{ring}", 560, 90 + ring * 34, f"shell {ring + 1}: {count}", "accent", 16)
        room = (2, 8, 18, 32)[ring]
        b.step(f"Shell {ring + 1}", f"{count} electron{'s' if count > 1 else ''} move in this shell. " + (f"It has room for {room}." if count < room else "It is full, so the next ones go further out."))
    last = rings[-1]
    b.look(*(f"e{i}" for i in range(n - last, n)))
    want = "It gives away" if last <= 3 and n > 2 else "It has a full outer shell and reacts with hardly anything" if last == 8 or n == 2 else "It takes in or shares"
    say = f"{want}." if "full" in want else f"{want} electrons, because atoms want a full outer shell."
    b.result({"Protons": n, "Electrons": n, "Shells": ", ".join(map(str, rings))})
    b.step("The outer electrons", f"The {last} electron{'s' if last > 1 else ''} on the outside decide{'' if last > 1 else 's'} how it reacts. {say}")


@method("Ionic bond", r"ionic bond(?:ing|s)?|(?:sodium chloride|nacl|table salt)(?: formation| bond\w*)?|formation of (?:nacl|salt|sodium chloride)")
def ionic(b: Board, ask: Ask) -> None:
    def ring(key: str, cx: float, r: float) -> None:
        b.path(key, [(cx + r * math.cos(math.radians(t)), 140 + r * math.sin(math.radians(t))) for t in range(0, 361, 8)], "soft")

    left, right = 220, 540
    b.dot("na", left, 140, "Na", "active", 26)
    b.dot("cl", right, 140, "Cl", "done", 26)
    ring("r1", left, 74)
    ring("r2", right, 74)
    b.dot("e", left + 74, 140, "", "warn", 8)
    for i in range(7):
        a = math.radians(60 + i * 40)
        b.dot(f"c{i}", right + 74 * math.cos(a + math.pi / 2 - 0.52), 140 + 74 * math.sin(a + math.pi / 2 - 0.52), "", "warn", 8)
    b.step("One too many, one too few", "Sodium has one electron on its outer shell. Chlorine has seven, and would like to have eight.")
    b.change("e", x=right - 74, y=140)
    b.step("It jumps over", "Sodium gives its electron to chlorine. Now both have a full outer shell.")
    b.remove("r1")
    b.change("na", text="Na⁺")
    b.change("cl", text="Cl⁻")
    b.step("Plus and minus", "Sodium has lost a minus, so it is positive now. Chlorine got one, so it is negative.")
    b.change("na", x=390)
    b.look("na", "cl")
    b.step("They attract each other", "Plus and minus pull each other close. This is an ionic bond, and the result is table salt.")
    b.remove("*r2", "r2", "e", "c0", "c1", "c2", "c3", "c4", "c5", "c6", "na", "cl")
    for r in range(4):
        for c in range(8):
            plus = (r + c) % 2 == 0
            b.dot(f"g{r}{c}", 205 + c * 50, 60 + r * 50, "Na⁺" if plus else "Cl⁻", "active" if plus else "done", 21)
    b.step("A crystal", "Billions of them build a grid. That is why grains of salt are little cubes.")


@method("pH scale", r"ph(?: scale| value| level)?(?: of \w+)?|acids? and bases?|acids? and alkalis?|neutrali[sz]ation(?: reaction)?")
def ph_scale(b: Board, ask: Ask) -> None:
    things = [(1, "stomach acid"), (2, "lemon"), (5, "coffee"), (7, "pure water"), (8, "sea water"), (10, "soap water"), (13, "bleach")]
    w = 46
    left = WIDTH / 2 - 7.5 * w
    for value in range(15):
        tone = "bad" if value < 4 else "warn" if value < 7 else "" if value == 7 else "soft" if value < 11 else "done"
        b.box(f"p{value}", left + value * w, 120, w - 3, 44, value, tone)
    b.text("l", left, 186, "acid", "bad", 14, "left")
    b.text("m", left + 7.5 * w, 186, "neutral", "soft", 14)
    b.text("r", left + 15 * w - 3, 186, "base", "done", 14, "right")
    b.step("From 0 to 14", "The pH value says how acid something is. 7 is the middle: neither acid nor base.")
    for value, name in things:
        b.pointer("at", left + (value + 0.5) * w, 112, name)
        b.look(f"p{value}")
        extra = {1: "It is so acid that it dissolves meat.", 2: "That is why it tastes sour.", 5: "Only a little acid.", 7: "Exactly in the middle.", 8: "A little on the other side.", 10: "Bases feel slippery, and dissolve fat.", 13: "Very strong bases burn the skin as well."}[value]
        b.step(name.capitalize(), f"About pH {value}. {extra}")
    b.pointer("at", left + 7.5 * w, 112, "acid + base")
    b.result({"One step": "10 times as acid", "pH 3 and pH 6": "1,000 times"})
    b.step("Each step counts ten times", "pH 3 is ten times as acid as pH 4. If you mix an acid and a base, you get salt and water: they neutralize each other.")


def _atoms(formula: str) -> dict[str, int]:
    count: dict[str, int] = {}
    for part, n in re.findall(r"([A-Z][a-z]?)(\d*)", formula):
        count[part] = count.get(part, 0) + int(n or 1)
    return count


def balance(left: list[str], right: list[str]) -> list[int] | None:
    """Find the smallest numbers that make both sides of a reaction equal."""
    sides = [_atoms(f) for f in left] + [_atoms(f) for f in right]
    kinds = {k for s in sides for k in s}
    signs = [1] * len(left) + [-1] * len(right)
    most = 8 if len(sides) < 5 else 6
    fits = (n for n in product(range(1, most + 1), repeat=len(sides)) if all(sum(k * s * a.get(kind, 0) for k, s, a in zip(n, signs, sides, strict=True)) == 0 for kind in kinds))
    return list(min(fits, key=sum, default=())) or None


@method("Balancing an equation", r"balanc(?:e|ing) (?:of )?(?:the |a |an )?(?:chemical )?(?:equations?|reactions?)?(?: of)?(?: [A-Z][A-Za-z0-9]*(?: ?\+ ?[A-Z][A-Za-z0-9]*)* ?(?:->|→|=) ?[A-Z][A-Za-z0-9]*(?: ?\+ ?[A-Z][A-Za-z0-9]*)*)?|chemical equations?|conservation of mass")
def balancing(b: Board, ask: Ask) -> None:
    found = re.search(r"([A-Z][A-Za-z0-9]*(?:\s*\+\s*[A-Z][A-Za-z0-9]*){0,2})\s*(?:->|→|=|-->)\s*([A-Z][A-Za-z0-9]*(?:\s*\+\s*[A-Z][A-Za-z0-9]*){0,2})", ask.raw)
    left, right = ([p.strip() for p in side.split("+")] for side in found.groups()) if found else (["CH4", "O2"], ["CO2", "H2O"])
    left, right = list(left), list(right)
    factors = balance(left, right)
    if not factors:
        left, right = ["CH4", "O2"], ["CO2", "H2O"]
        factors = balance(left, right) or [1, 2, 1, 2]
    parts = left + right
    kinds = sorted({k for p in parts for k in _atoms(p)})
    low = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")

    def show(numbers: list[int]) -> tuple[dict[str, int], dict[str, int]]:
        x = 380 - (len(parts) * 120 + 40) / 2
        for i, (part, n) in enumerate(zip(parts, numbers, strict=True)):
            b.box(f"m{i}", x, 30, 104, 46, f"{n if n > 1 else ''} {part.translate(low)}".strip(), "soft" if i < len(left) else "warn", size=19)
            x += 120
            if i == len(left) - 1:
                b.line("arrow", x - 10, 53, x + 32, 53, arrow=True, tone="accent")
                x += 40
            elif i < len(parts) - 1:
                b.text(f"plus{i}", x - 8, 60, "+", "", 18)
        sums = [{k: sum(n * _atoms(p).get(k, 0) for p, n in side) for k in kinds} for side in (list(zip(left, numbers, strict=False)), list(zip(right, numbers[len(left) :], strict=True)))]
        for r, kind in enumerate(kinds):
            same = sums[0][kind] == sums[1][kind]
            table.set(r, 0, sums[0][kind], "done" if same else "bad")
            table.set(r, 1, sums[1][kind], "done" if same else "bad")
        return sums[0], sums[1]

    table = Table(b, "t", len(kinds), 2, y=106, w=110, h=34, head=("before", "after"), side=kinds, side_w=60)
    now = [1] * len(parts)
    before, after = show(now)
    wrong = [k for k in kinds if before[k] != after[k]]
    b.step("Count the atoms", f"No atom may get lost, and none may appear. But {listed(wrong)} {'is' if len(wrong) == 1 else 'are'} not the same on both sides." if wrong else "All atoms are there on both sides. It is balanced already.")
    for i in sorted(range(len(parts)), key=lambda i: factors[i]):
        if factors[i] == 1:
            continue
        now[i] = factors[i]
        before, after = show(now)
        b.look(f"m{i}")
        wrong = [k for k in kinds if before[k] != after[k]]
        b.step(f"{factors[i]} × {parts[i].translate(low)}", f"We take {factors[i]} of {parts[i].translate(low)}. " + (f"Now {listed(wrong)} still {'does' if len(wrong) == 1 else 'do'} not fit." if wrong else "Now everything fits."))
    said = " + ".join(f"{n if n > 1 else ''}{p.translate(low)}" for p, n in zip(left, factors, strict=False)) + " → " + " + ".join(f"{n if n > 1 else ''}{p.translate(low)}" for p, n in zip(right, factors[len(left) :], strict=True))
    b.result({"Balanced": said})
    b.step("Balanced", f"{said}. Only the numbers in front may be changed, never the small ones.")


@method("Solar system", r"(?:the )?solar system|planets?(?: of the solar system| in order| around the sun)?|order of (?:the )?planets")
def solar_system(b: Board, ask: Ask) -> None:
    planets = [("Mercury", 88, 0.39, 4), ("Venus", 225, 0.72, 6), ("Earth", 365, 1, 6), ("Mars", 687, 1.52, 5), ("Jupiter", 4333, 5.2, 13), ("Saturn", 10759, 9.58, 11), ("Uranus", 30687, 19.2, 9), ("Neptune", 60190, 30.1, 9)]
    cx, cy = 380, 176
    b.icon("sun", cx, cy, "sun", 50, "active")
    b.step("The sun", "In the middle is the sun. It has 99.8 % of all the mass, and holds everything together.")
    says = {"Mercury": "The smallest and fastest one. A year there has only 88 days.", "Venus": "The hottest planet, about 465 °C. Its thick air keeps the heat in.", "Earth": "Our home, and the only place where we know of life.", "Mars": "The red planet. It has the highest mountain, 22 km high.", "Jupiter": "The biggest one. All the others would fit into it.", "Saturn": "Famous for its rings of ice and stone.", "Uranus": "It lies on its side, and rolls around the sun.", "Neptune": "The last one. The wind there blows with 2,000 km/h, and a year takes 165 years."}
    for i, (name, days, far, size) in enumerate(planets):
        rx, ry = 48 + i * 42, 22 + i * 19.5
        angle = math.radians(35 + i * 67)

        def at(a: float, rx: float = rx, ry: float = ry) -> tuple[float, float]:
            return cx + rx * math.cos(a), cy + ry * math.sin(a)

        b.path(f"o{i}", [at(2 * math.pi * k / 60) for k in range(61)], "soft")
        b.dot(f"p{i}", *at(angle), "", "done", size)
        b.look(f"p{i}")
        x, y = at(angle)
        b.text("name", min(max(x, 50), 700), y - size - 8, name, "accent", 14, once=True)
        b.step(f"{i + 1}. {name}", f"{says[name]} It is {number(far)} times as far from the sun as the earth.")
    b.remove("p*")
    for i, (_, days, _, _) in enumerate(planets):
        rx, ry = 48 + i * 42, 22 + i * 19.5
        start = math.radians(35 + i * 67)
        b.mover(f"f{i}", [(cx + rx * math.cos(start + 2 * math.pi * k / 48), cy + ry * math.sin(start + 2 * math.pi * k / 48)) for k in range(49)], round(3 * (days / 88) ** 0.55, 1))
    b.step("All together", "The nearer to the sun, the faster. The distances are drawn much smaller here, or the last ones would be far outside of the picture.")


@method("Phases of the moon", r"(?:phases? of (?:the )?moon|moon phases?|lunar (?:phases?|cycle)|full moon|new moon)")
def moon(b: Board, ask: Ask) -> None:
    names = ["New moon", "Waxing crescent", "First quarter", "Waxing gibbous", "Full moon", "Waning gibbous", "Last quarter", "Waning crescent"]
    ex, ey, r = 260, 160, 112
    b.icon("sun", 700, ey, "sun", 58, "active")
    for i in range(4):
        b.line(f"ray{i}", 662, 70 + i * 60, 612, 70 + i * 60, tone="warn", arrow=True)
    b.icon("earth", ex, ey, "earth", 50)
    b.path("way", [(ex + r * math.cos(math.radians(t)), ey + r * 0.98 * math.sin(math.radians(t))) for t in range(0, 361, 6)], "soft", dash=True)
    b.step("Only the light changes", "The sun always lights one half of the moon. But from the earth, we see that half from different sides.")
    size = 44
    x0, y0 = 500, 160
    for i, name in enumerate(names):
        angle = math.radians(-45 * i)
        mx, my = ex + r * math.cos(angle), ey + r * 0.98 * math.sin(angle)
        b.dot("moon", mx, my, "", "", 13)
        b.path("lit", [(mx + 13 * math.cos(math.radians(t)), my + 13 * math.sin(math.radians(t))) for t in range(-90, 91, 10)], "warn", area=True, over=True)
        # What is seen from the earth: the bright part between the edge and a bent line
        share = (1 - math.cos(math.radians(45 * i))) / 2
        side = 1 if i <= 4 else -1
        edge = [(x0 + side * size * math.cos(math.radians(t)), y0 + size * math.sin(math.radians(t))) for t in range(-90, 91, 9)]
        inner = [(x0 + side * size * (1 - 2 * share) * math.cos(math.radians(t)), y0 + size * math.sin(math.radians(t))) for t in range(90, -91, -9)]
        b.dot("face", x0, y0, "", "head", size)
        b.path("seen", edge + inner, "warn", area=True, over=True)
        b.text("n", x0, y0 + size + 24, name, "accent", 15)
        say = {0: "The moon stands between us and the sun. We look at its dark side.", 2: "After a week we see one half of the bright side.", 4: "After two weeks the earth is in between, and we see all of it.", 6: "After three weeks, the other half is left."}.get(i, "Every evening we see a little more of it." if i < 4 else "Every evening a little less is left.")
        b.step(name, say)
    b.result({"One turn": "27.3 days", "From new moon to new moon": "29.5 days"})
    b.step("After about a month", "Then it all starts again. It has nothing to do with the shadow of the earth, that would be an eclipse.")


@method("Solar and lunar eclipse", r"(?:solar|lunar)(?: and (?:solar|lunar))? eclipses?|eclipses?(?: of the (?:sun|moon))?")
def eclipse(b: Board, ask: Ask) -> None:
    y = 140
    b.dot("sun", 90, y, "Sun", "warn", 56)
    b.dot("earth", 580, y, "Earth", "done", 30)
    b.path("way", [(580 + 110 * math.cos(math.radians(t)), y + 88 * math.sin(math.radians(t))) for t in range(0, 361, 6)], "soft", dash=True)
    b.dot("moon", 580, y - 88, "", "", 11)
    b.step("Three balls", "The moon goes around the earth. Mostly it is above or below the line to the sun, and nothing happens.")
    b.path("s", [(470, y - 11), (556, y - 3), (556, y + 3), (470, y + 11)], "head", area=True)
    b.dot("moon", 470, y, "", "", 11)
    b.line("r1", 146, y - 40, 466, y - 12, tone="warn")
    b.line("r2", 146, y + 40, 466, y + 12, tone="warn")
    b.step("Solar eclipse", "Sometimes the moon stands exactly between them. Its small shadow falls on the earth, and there it gets dark at noon.")
    b.remove("s", "r1", "r2")
    b.path("s", [(580, y - 30), (735, y - 14), (735, y + 14), (580, y + 30)], "head", area=True)
    b.dot("moon", 690, y, "", "bad", 11)
    b.line("r1", 146, y - 40, 576, y - 32, tone="warn")
    b.line("r2", 146, y + 40, 576, y + 32, tone="warn")
    b.step("Lunar eclipse", "Two weeks earlier or later, the moon can go through the shadow of the earth. It gets dark red.")
    b.step("Why not every month?", "The path of the moon is tilted by 5 degrees. So it mostly passes above or below the shadow.")


@method("Spread of an infection (SIR)", r"sir model|spread of (?:a |an )?(?:disease|virus|infection|epidemic)s?|epidemics?(?: model| curve)?|flatten(?:ing)? the curve|herd immunity|pandemics?")
def epidemic(b: Board, ask: Ask) -> None:
    def run(rate: float) -> list[tuple[float, float, float]]:
        s, i, r, days = 0.99, 0.01, 0.0, []
        for _ in range(121):
            days.append((s, i, r))
            new, gone = rate * s * i, 0.1 * i
            s, i, r = s - new, i + new - gone, r + gone
        return days

    plot = Plot(b, (0, 120), (0, 105), names=("days", "% of the people"), h=240)
    wild, calm = run(0.3), run(0.16)

    def curve(name: str, days: list[tuple[float, float, float]], k: int, tone: str, end: int = 120) -> None:
        b.path(name, [plot.at(d, days[d][k] * 100) for d in range(0, end + 1, 2)], tone)

    b.step("Three groups", "People are healthy, ill or cured. Each ill person infects others, until they are cured after about 10 days.")
    for end in (20, 40, 120):
        curve("s", wild, 0, "done", end)
        curve("i", wild, 1, "bad", end)
        curve("r", wild, 2, "soft", end)
        plot.dot("p", end, wild[end][1] * 100, f"{wild[end][1] * 100:.0f} % ill", "bad", dx=-30 if end == 120 else 0)
        b.step(f"Day {end}", {20: "At first it looks harmless. But the number of ill people doubles every few days.", 40: "Suddenly very many are ill at the same time. The hospitals are full.", 120: "Then the virus hardly finds anybody who can still get ill, and it stops."}[end])
    peak = max(d[1] for d in wild)
    low = max(d[1] for d in calm)
    b.tone("faint", "s", "r")
    b.remove("p", "p~")
    curve("i2", calm, 1, "active")
    b.result({"Most ill at once": f"{peak * 100:.0f} %", "With fewer contacts": f"{low * 100:.0f} %"})
    b.step("Flatten the curve", f"If people meet less, the curve is flatter: at most {low * 100:.0f} % instead of {peak * 100:.0f} % are ill at once. Then there is a bed for everybody.")


@method("Predator and prey", r"predators?(?: and |[- ])prey(?: model| relationship| cycle)?|lotka[- –]?volterra(?: model| equations)*|foxes and rabbits")
def predators(b: Board, ask: Ask) -> None:
    x, y, days = 30.0, 6.0, []
    for _ in range(4001):
        days.append((x, y))
        x, y = x + (0.6 * x - 0.03 * x * y) * 0.01, y + (0.012 * x * y - 0.5 * y) * 0.01
    plot = Plot(b, (0, 40), (0, 120), names=("years", "animals"), ticks=(True, False), h=240)

    def show(end: int) -> None:
        for k, tone in ((0, "done"), (1, "bad")):
            b.path(f"c{k}", [plot.at(d / 100, days[d][k]) for d in range(0, end * 100 + 1, 20)], tone)
            plot.dot(f"d{k}", end, days[end * 100][k], ("rabbits", "foxes")[k], tone)

    show(1)
    b.step("Rabbits and foxes", "Rabbits eat grass and have many children. Foxes eat rabbits.")
    peak = next(d for d in range(100, 4000) if days[d][0] > days[d + 1][0]) // 100
    after = next(d for d in range(peak * 100, 4000) if days[d][1] > days[d + 1][1]) // 100
    for end, title, say in ((peak, "Many rabbits", "The rabbits multiply. Now the foxes find a lot to eat."), (after, "Many foxes", "So there are more foxes. They eat faster than new rabbits are born."), (min(39, after + 4), "Few of both", "Hardly any rabbits are left, and the foxes starve."), (39, "And again", "With few foxes, the rabbits come back, and everything starts again.")):
        show(end)
        b.step(title, say)
    b.step("A balance that swings", "Neither of them wins. The foxes always follow the rabbits, a little later. This was really seen in nature, with lynx and hares.")
