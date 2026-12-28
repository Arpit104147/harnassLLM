"""An animation that explains something: places, things in them, and what changes with every step.

The model never draws and never writes code. It names the parts and says what changes, in fixed words. This
module keeps the state of the stage and checks every change against it, so a picture can never show
something that is not there. The interface draws it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from difflib import get_close_matches
from typing import Any, Literal

from pydantic import BaseModel, Field


# Every picture the interface can draw, by a word that small models know
PICTURES = tuple(
    """computer laptop phone server database disk memory chip network router cloud browser window mail photo video music
    document folder code key lock shield user group robot brain book school hospital house factory shop bank money card
    cart truck car bus train plane ship rocket satellite earth sun moon star rain water fire wind snow mountain tree leaf
    flower seed fish bird cat dog heart blood bone cell dna virus pill atom molecule magnet battery lightning bulb plug
    gear tool clock calendar bell message question check cross number letter list box bag cup food gas ball eye ear hand
    thermometer scale flag
    insect camera oven microscope hammer pen ruler umbrella anchor crown gift court building tractor wheat milk
    egg apple drum guitar headphones radio antenna tv printer mouse keyboard wallet chart map compass telescope
    flask syringe stethoscope baby footprints swords bomb trophy ticket recycle trash puzzle handshake vote scissors castle
    church bike sea sprout bed door siren dumbbell palette shirt glasses sailboat calculator fan rabbit turtle
    paw bread fruit vegetable meat sweets cookie wine glass chair road bridge pyramid tent""".split()
)
# Which picture stands for other words. A model often picks a strange one, or none
_ALSO = {
    word: picture
    for picture, words in {
        "computer": "pc desktop monitor screen display client", "laptop": "notebook", "phone": "smartphone mobile caller handset app device gadget",
        "server": "host backend datacenter cdn cluster node pod", "database": "storage table sql records archive warehouse",
        "disk": "drive ssd hdd swap harddisk", "memory": "ram cache buffer heap stack register page pages",
        "chip": "cpu processor gpu core transistor circuit mainboard motherboard alu microprocessor kernel sensor resistor",
        "network": "internet lan wan topology blockchain hub", "router": "gateway modem balancer switch wifi bluetooth",
        "cloud": "clouds fog vapour vapor steam mist smoke atmosphere troposphere", "browser": "website webpage site web url",
        "window": "program windows", "mail": "email inbox newsletter post", "photo": "image picture pixel", "video": "film movie stream youtube",
        "music": "sound song audio noise melody tone", "document": "file paper report contract bill form certificate text article proposal draft",
        "folder": "directory project repository", "code": "software script compiler function algorithm interpreter programming variable",
        "key": "password token pin", "lock": "security encryption secret https", "shield": "firewall antibody immune protection defense ozone stratosphere insurance",
        "user": "person human man woman patient customer consumer shopper visitor guest employee manager reader viewer listener buyer seller student teacher doctor driver player you body citizen farmer worker voter owner client author forager",
        "group": "people team users crowd family population community society voters staff employees tribe class", "robot": "machine bot ai mixer grinder press",
        "brain": "mind neuron nerve cortex intelligence model", "book": "library lesson story dictionary novel knowledge", "school": "university college academy",
        "hospital": "clinic lab laboratory", "house": "home room hive honeycomb nest cottage", "factory": "industry mill refinery roaster manufacturer assembly plantation",
        "shop": "store market retailer supermarket merchant seller vendor", "bank": "treasury finance", "money": "cash price payment tax profit currency loan wage salary cost inflation budget rupee",
        "card": "credit debit identity", "cart": "basket order purchase", "truck": "delivery transport van lorry shipping logistics", "car": "vehicle taxi",
        "train": "metro railway tram locomotive", "plane": "airplane aircraft wing flight airport jet", "ship": "boat harbour port cargo navy", "rocket": "spacecraft launch thermosphere spaceship startup",
        "satellite": "gps orbit exosphere space", "earth": "world globe planet ground soil crust mantle continent land core climate",
        "sun": "sunlight light solar summer daylight photon photons", "moon": "night lunar sleep", "star": "stars galaxy mesosphere universe",
        "rain": "rainfall monsoon precipitation storm weather", "water": "liquid river lake drop drops moisture nectar oil sap juice sweat urine",
        "fire": "heat flame furnace boiler heater combustion lava magma burning warmth", "wind": "air breeze breath oxygen dioxide lungs lung ventilation",
        "snow": "ice cold freezer frost glacier winter", "mountain": "rock stone hill volcano", "tree": "forest wood trunk root roots branch",
        "leaf": "leaves plant grass stem sepal sepals crop plants bud", "flower": "petal petals blossom pollen stamen stamens pistil rose nectary",
        "seed": "bean beans cocoa grain nut coffee", "bird": "eagle chicken crow", "cat": "lion tiger", "dog": "wolf", "heart": "love pulse",
        "blood": "plasma artery vein vessel vessels", "bone": "bones skeleton joint tooth teeth", "cell": "cells nucleus bacteria mitochondria membrane kidney liver egg-cell",
        "dna": "gene genes chromosome chromosomes rna genetics", "virus": "viruses germ germs pathogen antigen disease infection malware", "pill": "medicine drug tablet hormone insulin enzyme",
        "atom": "electron electrons proton neutron neutrons ion ions particle uranium quantum", "molecule": "molecules compound chemical protein proteins sugar glucose acid salt crystal honey polymer",
        "magnet": "magnetic coil", "battery": "charge anode cathode accumulator", "lightning": "electricity current power voltage spark thunder shock energy", "bulb": "lamp idea led invention innovation theory",
        "plug": "socket cable wire outlet cord", "gear": "engine motor turbine mechanism process operation gears system", "tool": "tools repair maintenance",
        "clock": "time timer hour watch wait minute duration speed", "calendar": "date day month year deadline schedule week", "bell": "alarm notification warning alert",
        "message": "chat comment speech request answer response packet talk", "question": "problem doubt hypothesis", "check": "test approval success verification quality",
        "cross": "error failure rejection death", "number": "count amount sum data", "letter": "envelope word", "list": "queue menu plan recipe checklist register steps",
        "box": "package parcel container product goods material", "bag": "luggage sack stomach pouch", "cup": "tea mug", "food": "meal restaurant kitchen rice curry nutrition lunch dinner cook",
        "gas": "petrol fuel diesel carbon methane", "ball": "football cricket sphere game sport match", "eye": "vision sight retina view iris pupil cornea", "ear": "hearing",
        "hand": "finger touch grip", "thermometer": "temperature fever", "scale": "balance weight justice comparison equality", "flag": "country goal finish nation victory independence republic",
        "insect": "bee bees ant butterfly mosquito spider pollinator hornet", "camera": "lens scanner photograph", "oven": "pot pan stove cooking baking microwave", "microscope": "research science observation study experiment",
        "hammer": "construction builder", "pen": "writing writer signature essay pencil", "crown": "king queen emperor empire monarchy dynasty kingdom", "court": "judge trial lawyer verdict law justice",
        "building": "company government office parliament ministry city tower skyscraper senate house-of-commons organization institution headquarters", "tractor": "farm agriculture farming", "wheat": "flour dough harvest corn",
        "sea": "ocean wave waves tide tides tsunami coast", "sprout": "growth seedling growing germination", "chart": "statistics graph sales trend economy stock stocks", "map": "location route navigation region",
        "flask": "chemistry reaction solution mixture electrolyte paste liquid", "syringe": "vaccine vaccination injection", "swords": "war battle army conflict soldiers revolution", "handshake": "agreement deal treaty peace partnership",
        "vote": "election ballot democracy", "trophy": "winner award champion prize", "puzzle": "strategy module integration", "recycle": "recycling cycle reuse", "trash": "waste garbage rubbish",
        "calculator": "calculation maths formula", "wallet": "budget savings income", "bread": "bakery toast loaf", "sweets": "chocolate candy caramel", "milk": "cheese butter dairy", "bed": "rest dream sleeping",
        "door": "entry entrance exit gate", "siren": "emergency police ambulance", "dumbbell": "muscle muscles exercise gym fitness", "palette": "art painting color colour design", "radio": "broadcast signal frequency",
        "tv": "television", "road": "path street way track journey", "footprints": "walk step", "baby": "birth child infant fetus", "wine": "alcohol", "glass": "mirror", "pyramid": "hierarchy",
    }.items()
    for word in words.split()
}
NOWHERE = "nowhere"
Do = Literal["move", "copy", "turn", "remove", "send", "value", "mark"]
MOST_PLACES, MOST_THINGS, MOST_STEPS = 5, 7, 8
_LONGEST_NAME, _LONGEST_WORDS, _LONGEST_SENTENCE = 22, 34, 230


class Place(BaseModel):
    """Something that stays where it is, such as a server. Things can be in it."""

    name: str
    picture: str = "box"


class Thing(BaseModel):
    """Something small that can move from place to place."""

    name: str
    picture: str = "box"
    # The place it is in before the first step
    start: str = NOWHERE


class Change(BaseModel):
    """One change of the picture. The names are those of places and things.

    `copy` puts one more of a thing into a place, and with `turn` a thing becomes another one where it is.
    """

    do: Do
    what: str
    to: str = ""
    words: str = ""


class Step(BaseModel):
    """A headline, one sentence, and what changes in the picture."""

    title: str
    say: str
    changes: list[Change] = Field(default_factory=list)
    # On a drawing board instead of places: what is new or different there, by name, and what is gone
    put: dict[str, dict[str, Any]] | None = None
    gone: list[str] = Field(default_factory=list)


class Animation(BaseModel):
    """Everything the interface needs to draw and play it."""

    title: str
    shape: Literal["row", "circle", "tower"] = "row"
    places: list[Place] = Field(default_factory=list)
    things: list[Thing] = Field(default_factory=list)
    steps: list[Step] = Field(default_factory=list)
    # So many steps can be shown already
    ready: int = 0
    # Of the drawing board, see `animation_board.py`
    height: int = 0

    def block(self) -> str:
        """Return it as the interface reads it in an answer."""
        return f"```animation\n{self.model_dump_json(exclude_none=True)}\n```"

    def as_text(self) -> str:
        """Return what it says, for a model that reads the conversation later."""
        lines = "\n".join(f"{n}. {step.title}: {step.say}" for n, step in enumerate(self.steps, 1))
        return f"[An animation was shown: {self.title}]\n{lines}"

    def where(self, steps: int) -> dict[str, list[str]]:
        """Return in which places each thing is after so many steps. There can be several of one thing."""
        found = {thing.name: [thing.start] if thing.start != NOWHERE else [] for thing in self.things}
        for step in self.steps[:steps]:
            for change in step.changes:
                _apply(change, found)
        return found


def _apply(change: Change, where: dict[str, list[str]]) -> None:
    """Change the state of the stage. The interface does the same in `scene.ts`."""
    at = where.get(change.what, [])
    match change.do:
        case "move":
            others = [place for place in at if place != change.to]
            if others:
                at.remove(others[-1])
            at.append(change.to)
        case "copy":
            at.append(change.to)
        case "turn":
            where[change.to].append(at.pop())
        case "remove":
            at.clear()


_BLOCK_RE = re.compile(r"```animation\n(\{.*?\})\n```", re.DOTALL)


def without_scenes(text: str) -> str:
    """Replace the data of animations by what they say, because a model needs no positions of boxes."""

    def said(found: re.Match[str]) -> str:
        try:
            return Animation.model_validate_json(found[1]).as_text()
        except ValueError:
            return ""

    return _BLOCK_RE.sub(said, text) if "```animation" in text else text


def clip(text: Any, most: int) -> str:
    text = " ".join(str(text or "").split()).strip(" \"'`")
    return text if len(text) <= most else text[:most].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"


def named(text: Any) -> str:
    """Return the name of a place or a thing, with a capital letter at the beginning."""
    name = clip(text, _LONGEST_NAME)
    return name[:1].upper() + name[1:] if name[:2].islower() else name


def headline(title: Any, say: Any, most: int = 48) -> str:
    """Return the title of a step. "Step 3" says nothing, so the sentence has to give one."""
    said = clip(title, most)
    return said if said and not re.fullmatch(r"(?i)(?:step|schritt|part|no\.?)?\s*\d*[.:]?", said) else clip(say, 34)


# Words that count only if no other word of the name says something: the body of a bee is a bee
_WEAK = frozenset({"body"})
# A word with a second meaning. Which one is meant only the model knows: a plant can be a factory
_SECOND = {"plant": "factory"}


def picture_for(wanted: Any, name: str) -> str:
    """Return a picture that exists: one that stands for the name, else the wanted one."""
    asked = str(wanted or "").strip().lower()
    asked = _ALSO.get(asked, asked)
    # The last word says what it is: a worker bee is a bee
    for word in sorted(reversed(re.findall(r"[a-z]+", name.lower())), key=_WEAK.__contains__):
        for form in (word, word.rstrip("s"), word.removesuffix("es")):
            if form in PICTURES or form in _ALSO:
                return asked if asked == _SECOND.get(form) else form if form in PICTURES else _ALSO[form]
    return asked if asked in PICTURES else next(iter(get_close_matches(asked, PICTURES, 1, 0.74)), "box")


def known_name(name: Any, names: Iterable[str]) -> str:
    """Return the name that was meant, or an empty string."""
    names = list(names)
    by_lower = {n.lower(): n for n in names}
    asked = " ".join(str(name or "").lower().split())
    if asked in by_lower:
        return by_lower[asked]
    near = get_close_matches(asked, by_lower, 1, 0.75)
    return by_lower[near[0]] if near else ""


def read_object(answer: str) -> dict[str, Any]:
    """Read the JSON of an answer, also if a model wrote something around it."""
    start, end = answer.find("{"), answer.rfind("}")
    try:
        found = json.loads(answer[start : end + 1]) if start >= 0 else {}
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _amount(words: str) -> str:
    """Return a number with its unit, such as "80 %" or "37 °C". Percent never go over 100."""
    found = re.search(r"[-+]?\d[\d.,]*\s*(%|percent\b|[^\s\d]{1,6})?", words)
    if not found:
        return ""
    if found[1] in ("%", "percent"):
        return f"{min(100, abs(int(float(re.sub(r'[^0-9.]', '', found[0]) or 0))))} %"
    return found[0].strip()[:12]


# Words that say that an amount has something to do with a step
_LEVEL_RE = re.compile(
    r"\d|\b(?:full|empty|fill\w*|room|space|warm\w*|hot\w*|heat\w*|cold\w*|cool\w*|temperature|degrees|percent|pressure|charge\w*|level|half|"
    r"high\w*|low\w*|more|less|rises?|falls?|drops?|grows?|shrinks?|speed|slow\w*|fast\w*|busy|overload\w*|free)\b|%|°",
    re.IGNORECASE,
)


class _Builder:
    """Puts places, things and changes together out of steps that say what goes from where to where."""

    def __init__(self, title: str, shape: str, places: list[Place]) -> None:
        self.animation = Animation(title=title, places=places)
        if shape in ("circle", "tower"):
            self.animation.shape = shape
        self.where: dict[str, list[str]] = {}

    def place(self, said: Any) -> str:
        """Return the name of a place. One that was forgotten in the list is added."""
        name = named(said)
        places = self.animation.places
        known = known_name(name, [p.name for p in places])
        if name and not known and name.lower() not in (NOWHERE, "none", "-") and len(places) < MOST_PLACES and not known_name(name, self.where):
            places.append(Place(name=name, picture=picture_for("", name)))
            return name
        return known

    def thing(self, said: Any, start: str = NOWHERE) -> str:
        """Return the name of a thing. One that is new stands where it begins."""
        name = named(said)
        if not name or name.lower() in (NOWHERE, "none", "-", "nothing"):
            return ""
        if known := known_name(name, self.where):
            return known
        if len(self.where) >= MOST_THINGS:
            return ""
        self.animation.things.append(Thing(name=name, picture=picture_for("", name), start=start))
        self.where[name] = [start] if start != NOWHERE else []
        return name

    def add(self, step: Step, item: dict[str, Any], later: list[dict[str, Any]]) -> bool:
        """Add a step, and tell whether something really happens in it."""
        start, end = self.place(item.get("from")), self.place(item.get("to"))
        note, level = str(item.get("note") or "").strip(" ."), _amount(str(item.get("level") or ""))
        # A small model writes the sentence once more, or makes up how full something is
        note = clip(note, _LONGEST_WORDS) if len(note.split()) < 6 else ""
        level = level if _LEVEL_RE.search(f"{step.title} {step.say}") else ""
        said = str(item.get("what") or "")
        names = [p.name for p in self.animation.places]
        changes: list[Change] = []
        own = known_name(said, names)
        start = start or own
        if own and end and start != end:
            # A place does not walk away. It does something to the other one
            changes.append(Change(do="send", what=start, to=end, words=note or step.title[:_LONGEST_WORDS]))
        elif not own and (what := self.thing(said, start or NOWHERE)):
            changes += self._moves(what, start, end or start, note, item, later)
        if level and (at := end or start):
            changes.append(Change(do="value", what=at, words=level))
        moved = any(c.do != "value" for c in changes)
        if not moved:
            # Nothing goes anywhere, so the step points at what it is about
            about = next((n for n in (known_name(said, self.where), end, start) if n and self.where.get(n, [n])), names[0])
            changes.append(Change(do="mark", what=about, words=note or step.title[:_LONGEST_WORDS]))
        step.changes = changes
        self.animation.steps.append(step)
        return moved

    def _moves(self, what: str, start: str, end: str, note: str, item: dict[str, Any], later: list[dict[str, Any]]) -> list[Change]:
        found = []
        at = self.where[what]
        if end and at != [end]:
            # If it leaves the same place once more, something of it stayed there
            stays = start and start in at and any(known_name(i.get("what"), [what]) and self.place(i.get("from")) == start and self.place(i.get("to")) != start for i in later)
            found.append(Change(do="copy" if stays else "move", what=what, to=end, words=note))
        # "Nectar in the hive" is still nectar
        becomes = re.sub(r"\s+(?:in|on|at|inside|into|to|from|with)\s.*", "", str(item.get("becomes") or "").strip())
        new = self.thing(becomes) if becomes.lower() != what.lower() else ""
        for change in found:
            _apply(change, self.where)
        if new and new != what and self.where[what]:
            found.append(Change(do="turn", what=what, to=new))
            _apply(found[-1], self.where)
        return found


def read_moves(found: dict[str, Any]) -> tuple[Animation, int] | None:
    """Return an animation of places and things, and in how many of its steps something happens."""
    places: list[Place] = []
    for item in found.get("places") or []:
        name = named(item.get("name")) if isinstance(item, dict) else ""
        if name and name.lower() not in [p.name.lower() for p in places] and len(places) < MOST_PLACES:
            places.append(Place(name=name, picture=picture_for(item.get("picture"), name)))
    steps = [s for s in found.get("steps") or [] if isinstance(s, dict) and str(s.get("say") or "").strip()][:MOST_STEPS]
    # What only moves, and is never a goal, is a thing, even if the model has listed it with the places
    ends = {known_name(s.get(key), [p.name for p in places]) for s in steps for key in ("from", "to")}
    walkers = {known_name(s.get("what"), [p.name for p in places]) for s in steps} - ends
    places = [p for p in places if p.name not in walkers]
    if len(places) < 2 or len(steps) < 3:
        return None
    build = _Builder(clip(found.get("title"), 60) or "Step by step", str(found.get("shape")), places)
    busy = 0
    for i, item in enumerate(steps):
        step = Step(title=headline(item.get("title"), item["say"]), say=clip(item.get("say"), _LONGEST_SENTENCE))
        busy += build.add(step, item, steps[i + 1 :])
    build.animation.ready = len(steps)
    return build.animation, busy
