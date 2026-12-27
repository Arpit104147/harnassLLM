"""What a careful model answers for every kind of picture that it fills in one go."""

from __future__ import annotations

from typing import Any


def _rows(names: str, *rows: tuple) -> list[dict[str, Any]]:
    return [dict(zip(names.split(), row, strict=True)) for row in rows]


ANSWERS: dict[str, tuple[str, dict[str, Any]]] = {
    "timeline": ("the history of the internet", {
        "title": "How the internet began",
        "events": _rows(
            "when title say picture",
            ("1969", "Four computers", "ARPANET connects four universities in the USA.", "computer"),
            ("1971", "The first e-mail", "Ray Tomlinson sends a message and uses the @ sign.", "mail"),
            ("1983", "One language", "All networks begin to speak TCP/IP.", "network"),
            ("1989", "The World Wide Web", "Tim Berners-Lee has the idea of pages with links.", "earth"),
            ("1998", "Google", "A new search engine sorts pages by their links.", "browser"),
            ("2007", "In every pocket", "Smartphones bring the internet everywhere.", "phone"),
        ),
    }),
    "comparison": ("TCP vs UDP", {
        "title": "TCP or UDP",
        "things": _rows("name picture", ("TCP", "letter"), ("UDP", "lightning")),
        "points": [
            {"title": "Connection", "cells": ["says hello first", "just starts sending"], "say": "TCP makes a connection first, and UDP does not."},
            {"title": "Lost data", "cells": ["is sent again", "is gone"], "say": "TCP notices what is missing, UDP does not care."},
            {"title": "Order", "cells": ["always right", "may be mixed up"], "say": "With TCP, everything arrives in the right order."},
            {"title": "Speed", "cells": ["slower", "faster"], "say": "UDP is faster because it does less."},
            {"title": "Used for", "cells": ["web pages, mail, files", "calls, games, live video"], "say": "Files must be complete, but a call must be quick."},
        ],
        "result": "Take TCP when nothing may be lost, and UDP when it has to be fast.",
    }),
    "calculation": ("how much paint do I need for a wall", {
        "title": "Paint for a wall",
        "steps": _rows(
            "title line say",
            ("The wall", "4 m * 2.5 m = 10 m²", "Width times height gives the area."),
            ("Without the window", "10 - 1.5 = 8.5 m²", "The window has 1.5 square metres and is not painted."),
            ("Two coats", "8.5 * 2 = 17 m²", "One coat is not enough, so we count it twice."),
            ("Paint", "17 / 8 = 2.13 litres", "One litre is enough for 8 square metres."),
        ),
    }),
    "bars": ("the tallest mountains", {
        "title": "The highest mountain of each continent",
        "unit": "m",
        "bars": _rows(
            "name value say",
            ("Everest, Asia", 8849, "Nothing on earth is higher."),
            ("Aconcagua, South America", 6961, "The highest one outside of Asia."),
            ("Denali, North America", 6190, "It stands in Alaska."),
            ("Kilimanjaro, Africa", 5895, "An old volcano with snow near the equator."),
            ("Elbrus, Europe", 5642, "It lies in the Caucasus."),
        ),
    }),
    "flow": ("how an online order works", {
        "title": "From click to door",
        "parts": _rows("name picture", ("You", "user"), ("Shop", "shop"), ("Bank", "bank"), ("Warehouse", "factory"), ("Driver", "truck")),
        "steps": _rows(
            "from to words title say",
            ("You", "Shop", "order", "You order", "You put a book into the basket and press Buy."),
            ("Shop", "Bank", "is it paid?", "Ask the bank", "The shop asks the bank for the money."),
            ("Bank", "Shop", "paid", "The bank says yes", "The money is there, so the order counts."),
            ("Shop", "Warehouse", "pack one book", "To the warehouse", "Somebody takes the book out of the shelf and packs it."),
            ("Warehouse", "Driver", "parcel", "Into the van", "The parcel gets a label and goes to the driver."),
            ("Driver", "You", "parcel", "At your door", "The driver rings, and you have your book."),
        ),
    }),
    "parts": ("the parts of a computer", {
        "title": "What is inside of a computer",
        "middle": {"name": "Computer", "picture": "computer"},
        "intro": "A computer has only a few important parts, and each one has its own job.",
        "parts": _rows(
            "name picture say",
            ("Processor", "chip", "It calculates and gives orders to all the others."),
            ("Memory", "memory", "It holds what is used right now, and forgets it without power."),
            ("Disk", "disk", "It keeps your files, also when the power is off."),
            ("Graphics card", "video", "It draws the picture, millions of dots at once."),
            ("Mainboard", "network", "It connects all parts with each other."),
            ("Power supply", "plug", "It turns the power from the wall into what the parts need."),
        ),
    }),
    "layers": ("the layers of the atmosphere", {
        "title": "The air above us",
        "begin": "bottom",
        "layers": _rows(
            "name picture note say",
            ("Exosphere", "satellite", "above 700 km", "Here the air ends, and satellites fly."),
            ("Thermosphere", "rocket", "85 to 700 km", "The space station flies here, and the northern lights shine."),
            ("Mesosphere", "star", "50 to 85 km", "Shooting stars burn up in this layer."),
            ("Stratosphere", "shield", "12 to 50 km", "The ozone in it protects us from the sun."),
            ("Troposphere", "cloud", "0 to 12 km", "We live here, and all the weather happens here."),
        ),
    }),
    "tree": ("types of machine learning", {
        "title": "Kinds of machine learning",
        "nodes": _rows(
            "name under say",
            ("Machine learning", "", "A computer learns from examples instead of fixed rules."),
            ("Supervised", "Machine learning", "Every example comes with the right answer."),
            ("Unsupervised", "Machine learning", "There are no answers, it looks for patterns by itself."),
            ("Reinforcement", "Machine learning", "It tries things out and gets points for them."),
            ("Classification", "Supervised", "The answer is a group, such as spam or no spam."),
            ("Regression", "Supervised", "The answer is a number, such as a price."),
            ("Clustering", "Unsupervised", "It finds groups that belong together."),
            ("Robots and games", "Reinforcement", "This is how computers learned to play chess and Go."),
        ),
    }),
    "curve": ("how awake we are during the day", {
        "title": "Awake and tired",
        "x": "time of day",
        "y": "how awake",
        "points": _rows(
            "at value title say",
            ("6 am", 20, "Waking up", "The body slowly gets warm."),
            ("10 am", 90, "The best time", "Now most people can think best."),
            ("2 pm", 50, "After lunch", "Many get tired for an hour or two."),
            ("6 pm", 80, "Once more", "In the evening, the muscles are at their best."),
            ("10 pm", 35, "Getting tired", "The body makes melatonin, and we want to sleep."),
            ("3 am", 5, "Deep asleep", "This is the lowest point of the day."),
        ),
    }),
    "code": ("how a for loop works in C", {
        "title": "A loop in C",
        "lines": ["int sum = 0;", "for (int i = 1; i <= 3; i++) {", "    sum = sum + i;", "}", 'printf("%d", sum);'],
        "steps": _rows(
            "line say values",
            (1, "sum begins with 0.", "sum = 0"),
            (2, "i begins with 1, and 1 is not more than 3.", "sum = 0, i = 1"),
            (3, "1 is added to sum.", "sum = 1, i = 1"),
            (2, "i becomes 2, so there is one more round.", "sum = 1, i = 2"),
            (3, "2 is added.", "sum = 3, i = 2"),
            (3, "In the last round, 3 is added.", "sum = 6, i = 3"),
            (5, "i is 4 now, so the loop ends, and 6 is printed.", "sum = 6"),
        ),
    }),
}  # fmt: skip
