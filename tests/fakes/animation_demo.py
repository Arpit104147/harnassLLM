"""What a careful model answers about places and things, for eight kinds of topics.

A step is written as "what: from > to = becomes, note [level]". What is not needed is left out.
"""

from __future__ import annotations

import json
import re


TOPICS: dict[str, tuple[str, str, list[tuple[str, str, str]]]] = {
    "Virtual memory and swap": ("row", "Memory/memory, Swap/disk", [
        ("Many apps open", "Every open app keeps its data in memory, where the computer finds it fast.", "Mail app: Memory > Memory, in use [40 %]"),
        ("One more", "The browser needs much room, and memory gets fuller.", "Browser: nowhere > Memory, big [80 %]"),
        ("Memory is full", "Now you open a music app as well, and there is no room left.", "Music app: nowhere > Memory, no room [100 %]"),
        ("Out to the disk", "It moves the mail app to swap, a reserved part of the disk, because nobody has used it for a while.", "Mail app: Memory > Swap, not used"),
        ("Room again", "The other apps can go on, because memory has room again.", "Browser: Memory > Memory, goes on [70 %]"),
        ("Back when needed", "When you click on the mail app, its data comes back from the disk. This takes a moment.", "Mail app: Swap > Memory, needed"),
    ]),
    "The water cycle": ("circle", "Sea/water, Cloud/cloud, Mountains/mountain, River/fish", [
        ("The sun warms the sea", "The sun shines on the sea, and the water gets warm.", "Water: Sea > Sea, warm [25 °C]"),
        ("Water rises", "Some of the water turns into vapour and rises into the air.", "Water: Sea > Cloud = Vapour"),
        ("Drops form", "High up it is cold, and the vapour turns into small drops.", "Vapour: Cloud > Cloud = Drops [2 °C]"),
        ("It rains", "The drops get heavy and fall as rain on the mountains.", "Drops: Cloud > Mountains, rain"),
        ("Down the river", "The water runs down the mountains into a river.", "Drops: Mountains > River = Water"),
        ("Back to the sea", "The river brings it back to the sea, and everything starts again.", "Water: River > Sea"),
    ]),
    "A safe connection": ("row", "Browser/laptop, Server/server", [
        ("Hello", "The browser says hello and asks the server for a safe connection.", "Browser: Browser > Server, hello"),
        ("Who are you?", "The server shows its certificate, which proves its name.", "Certificate: Server > Browser"),
        ("A shared secret", "The browser makes a secret and locks it with the key of the server.", "Secret: Browser > Browser, locked"),
        ("Only one can open it", "It sends the locked secret, and only the server can open it.", "Secret: Browser > Server"),
        ("Nobody can read it", "From now on both lock every message with this secret.", "Browser: Browser > Server, locked page"),
    ]),
    "How a message is sent": ("tower", "App/phone, Transport/truck, Internet/earth, Cable/plug", [
        ("You press send", "The app takes your message and gives it to the layer below.", "Message: App > App, Hi!"),
        ("Packed into boxes", "The transport layer cuts it into numbered packets.", "Message: App > Transport = Packet"),
        ("Addresses", "The internet layer writes on every packet where it has to go.", "Packet: Transport > Internet, address"),
        ("Onto the wire", "The cable carries it as light or electricity.", "Packet: Internet > Cable = Signal"),
    ]),
    "How a plant makes food": ("row", "Sun/sun, Leaf/leaf, Air/wind", [
        ("What a leaf needs", "A leaf gets water from the roots.", "Water: Leaf > Leaf, from the roots"),
        ("Light arrives", "The sun gives the energy for the work.", "Light: Sun > Leaf"),
        ("Gas comes in", "The leaf takes a gas from the air, carbon dioxide.", "Gas: Air > Leaf, carbon dioxide"),
        ("Sugar is made", "With the light, the leaf turns water and gas into sugar.", "Water: Leaf > Leaf = Sugar"),
        ("Oxygen goes out", "What is left is oxygen, which we breathe.", "Gas: Leaf > Air = Oxygen, we breathe it"),
    ]),
    "Many servers, one address": ("row", "Users/group, Balancer/router, Server A/server, Server B/server, Server C/server", [
        ("Everybody comes at once", "Thousands of users open the same shop at the same time.", "Requests: Users > Balancer, 1000 a second"),
        ("It shares the work", "The balancer gives every server a part of the requests.", "Requests: Balancer > Server A [95 %]"),
        ("The second one", "The next requests go to another server.", "Requests: Balancer > Server B [40 %]"),
        ("The third one", "And others go to the last one, so nobody has too much.", "Requests: Balancer > Server C [35 %]"),
        ("One gets too much", "The first server is nearly full. So new requests go to the others.", "Requests: Server A > Server A, too much"),
    ]),
    "Three copies are safe": ("row", "Laptop/laptop, USB disk/disk, Cloud/cloud", [
        ("Only one copy", "Your photos are only on your laptop.", "Photos: Laptop > Laptop, only here"),
        ("A second one", "You copy them to a disk at home.", "Photos: Laptop > USB disk"),
        ("One far away", "One more copy goes to the cloud, in another town.", "Photos: Laptop > Cloud"),
        ("The laptop breaks", "Now the laptop falls into the water. The photos in the cloud are still there.", "Photos: Cloud > Cloud, still here"),
        ("Nothing is lost", "The photos come back from one of the copies.", "Photos: Cloud > Laptop"),
    ]),
    "How a heater knows when to stop": ("row", "Heater/fire, Room/house, Sensor/thermometer", [
        ("It is cold", "The room has only 16 degrees, and the sensor feels it.", "Room: Room > Sensor, 16 °C"),
        ("The heater starts", "The sensor tells the heater to start.", "Sensor: Sensor > Heater, start"),
        ("It gets warm", "Warm air flows into the room.", "Warm air: Heater > Room [21 °C]"),
        ("Enough", "The sensor sees 21 degrees, and the heater stops.", "Sensor: Sensor > Heater, stop"),
    ]),
}
_WORDS = {
    "water cycle": "The water cycle", "https": "A safe connection", "message": "How a message is sent", "plant": "How a plant makes food",
    "servers": "Many servers, one address", "backup": "Three copies are safe", "heater": "How a heater knows when to stop",
}
_STEP_RE = re.compile(r"(.+?): (.+?) > ([^=,\[]+?)(?: = ([^,\[]+?))?(?:, ([^\[]+?))?(?: \[(.+)\])?")


def told(title: str) -> dict[str, object]:
    """Return a topic in the form in which a model answers."""
    shape, places, steps = TOPICS[title]
    found = []
    for headline, say, happens in steps:
        what, start, to, becomes, note, level = _STEP_RE.fullmatch(happens).groups()
        found.append({"title": headline, "what": what, "from": start, "to": to, "becomes": becomes or "", "note": note or "", "level": level or "", "say": say})
    named = [dict(zip(("name", "picture"), p.split("/"), strict=True)) for p in places.split(", ")]
    return {"title": title, "shape": shape, "places": named, "steps": found}


def animation_answer(question: str) -> str:
    """Return the topic that the words of a question mean."""
    return json.dumps(told(next((t for word, t in _WORDS.items() if word in question.lower()), "Virtual memory and swap")))
