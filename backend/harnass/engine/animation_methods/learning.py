"""Machine learning and AI, with real numbers."""

from __future__ import annotations

import math
import random

from harnass.engine.animation_board import WIDTH, Board, Net, Plot, Table, listed, number
from harnass.engine.animation_methods.base import Ask, method


@method("Gradient descent", r"(?:stochastic |batch )?gradient descent|learning rate|loss (?:curve|function|landscape)|cost function|sgd|optimi[sz]ers?")
def gradient_descent(b: Board, ask: Ask) -> None:
    rate = float(ask.number("learning rate|rate|lr|alpha", 0.2, 0.001, 1.2))
    plot = Plot(b, (-0.5, 6.5), (0, 10), names=("weight", "error"), ticks=(True, False), h=230)

    def f(x: float) -> float:
        return (x - 3) ** 2 + 0.6

    plot.curve("c", f, "accent")
    x, lost = 5.8, False
    plot.dot("p", x, f(x), "start")
    b.step("Down into the valley", "The curve shows how wrong a model is for each value of its weight. We want to get to the lowest point, but we cannot see it.")
    for k in range(1, 7):
        slope = 2 * (x - 3)
        new = x - rate * slope
        if not -0.4 < new < 6.4:
            lost = True
            plot.dot("p", max(-0.4, min(6.4, new)), 9.6, "", "bad")
            b.step("Too far", f"With the learning rate {number(rate)}, the step jumps over the valley and lands higher than before. It never arrives.")
            break
        plot.curve("t", lambda v, s=slope, at=x: f(at) + s * (v - at), "warn", max(-0.5, x - 1.2), min(6.5, x + 1.2))
        plot.line(f"w{k}", x, f(x), new, f(new), "soft", dash=True)
        old, x = x, new
        plot.dot("p", x, f(x), f"{number(round(x, 2))}")
        b.step(f"Step {k}", f"The slope is {number(round(slope, 2))}. New weight: {number(round(old, 2))} − {number(rate)} · {number(round(slope, 2))} = {number(round(x, 2))}.", minor=k > 4)
    b.remove("t")
    if lost:
        b.result({"Learning rate": rate, "Better": "below 1"})
        b.step("Take smaller steps", "With a rate of 0.2, it would walk down calmly. If the rate is far too small, it needs forever.")
        return
    b.result({"Learning rate": rate, "Weight now": round(x, 2), "Best": 3})
    b.step("Smaller and smaller steps", "Near the bottom the slope gets flat, so the steps get smaller. A model learns like this, with billions of weights at once.")


@method("Linear regression", r"linear regression|least squares|line of best fit|best fit line|regression line")
def regression(b: Board, ask: Ask) -> None:
    points = [(1, 2.1), (2, 2.9), (3, 4.6), (4, 4.4), (5, 6.3), (6, 6.6), (7, 8.2)]
    plot = Plot(b, (0, 8), (0, 10), names=("hours of study", "marks"), h=240)
    for i, (x, y) in enumerate(points):
        plot.dot(f"p{i}", x, y, tone="soft")
    b.step("Is there a rule?", "Each point is a student. Whoever studies longer gets better marks. Can we draw a line that fits?")
    n = len(points)
    mx, my = sum(x for x, _ in points) / n, sum(y for _, y in points) / n
    best = sum((x - mx) * (y - my) for x, y in points) / sum((x - mx) ** 2 for x, _ in points)
    base = my - best * mx
    for k, (m, c) in enumerate(((0.2, 5.5), (0.6, 3.4), (best, base))):
        plot.curve("l", lambda x, m=m, c=c: m * x + c, "active")
        for i, (x, y) in enumerate(points):
            plot.line(f"e{i}", x, y, x, m * x + c, "bad")
        error = sum((y - m * x - c) ** 2 for x, y in points)
        b.text("s", 420, 34, f"error: {number(round(error, 2))}", "accent", 17)
        b.step(("A first try", "Better", "The best line")[k], ("The red lines are the mistakes. We square them and add them up." if not k else "We turn and move the line. The red lines get shorter." if k == 1 else "No other line has a smaller error."))
    plot.dot("new", 7.6, best * 7.6 + base, f"{number(round(best * 7.6 + base, 1))}", "done")
    b.result({"Line": f"y = {number(round(best, 2))} · x + {number(round(base, 2))}", "Error": round(sum((y - best * x - base) ** 2 for x, y in points), 2)})
    b.step("Now we can predict", f"For 7.6 hours, the line says {number(round(best * 7.6 + base, 1))}. This is the simplest kind of machine learning.")


def _cloud(seed: int, groups: list[tuple[float, float]], each: int, wide: float) -> list[tuple[float, float]]:
    dots = random.Random(seed)
    return [(x + dots.uniform(-wide, wide), y + dots.uniform(-wide, wide)) for x, y in groups for _ in range(each)]


@method("K-means clustering", r"k[- ]?means(?: clustering| algorithm)*|clustering(?: algorithms?)?|unsupervised learning")
def k_means(b: Board, ask: Ask) -> None:
    k = int(ask.number("k|clusters?|groups", 3, 2, 4))
    points = _cloud(5, [(180, 80), (560, 90), (370, 220), (600, 230)][: max(3, k)], 9, 62)
    tones = ["bad", "done", "warn", "soft"]
    for i, (x, y) in enumerate(points):
        b.dot(f"p{i}", x, y, "", "", 7)
    b.step("Which belong together?", f"Nobody has sorted these points. The app shall find {k} groups by itself.")
    middles = [(300.0, 150.0), (380.0, 120.0), (440.0, 190.0), (480.0, 250.0)][:k]

    def crosses() -> None:
        for c, (x, y) in enumerate(middles):
            b.text(f"m{c}", x, y + 9, "✚", tones[c], 28)

    crosses()
    b.step("Start anywhere", f"We put {k} crosses somewhere. They will become the middles of the groups.")
    before: list[int] = []
    for turn in range(1, 7):
        group = [min(range(k), key=lambda c: math.dist(p, middles[c])) for p in points]
        for i, c in enumerate(group):
            b.tone(tones[c], f"p{i}")
        same = group == before
        b.step(f"Round {turn}: sort", "Every point gets the colour of the nearest cross." if not same else "No point changes its colour any more. We are done.")
        if same:
            break
        before = group
        for c in range(k):
            mine = [p for p, g in zip(points, group, strict=True) if g == c]
            if mine:
                middles[c] = (sum(x for x, _ in mine) / len(mine), sum(y for _, y in mine) / len(mine))
        crosses()
        b.step(f"Round {turn}: move", "Each cross moves to the middle of its points.")
    b.result({"Groups": k, "Rounds": turn})
    b.step("Found by itself", "Shops find groups of customers like this. You only have to say how many groups you want.")


@method("K-nearest neighbours", r"k[- ]?nearest[- ]neighbou?rs?|k[- ]?nn(?: algorithm| classifier)*")
def nearest(b: Board, ask: Ask) -> None:
    k = int(ask.number("k", 5, 1, 9))
    left, right = _cloud(3, [(240, 110)], 11, 95), _cloud(9, [(500, 190)], 11, 85)
    for i, (x, y) in enumerate(left):
        b.dot(f"a{i}", x, y, "", "warn", 8)
    for i, (x, y) in enumerate(right):
        b.dot(f"b{i}", x, y, "", "done", 8)
    new = (392, 142)
    b.step("Cats and dogs", "Yellow points are cats, and green ones are dogs, by size and weight. We know all of these.")
    b.dot("new", *new, "?", "active", 14)
    b.step("A new animal", "What is it? We simply ask its neighbours.")
    near = sorted([(math.dist(new, p), f"a{i}", p) for i, p in enumerate(left)] + [(math.dist(new, p), f"b{i}", p) for i, p in enumerate(right)])[:k]
    for i, (_, name, p) in enumerate(near):
        b.line(f"l{i}", *new, *p, tone="accent")
        b.look(name)
    b.step(f"The {k} nearest ones", f"We measure the distance to all points, and take the {k} nearest ones.")
    cats = sum(name[0] == "a" for _, name, _ in near)
    b.dot("new", *new, "cat" if cats * 2 > k else "dog", "warn" if cats * 2 > k else "done", 18)
    b.result({"Votes": f"{cats} cats, {k - cats} dogs", "k": k})
    b.step("They vote", f"{cats} of them are cats and {k - cats} are dogs. So we say: it is a {'cat' if cats * 2 > k else 'dog'}. No training was needed.")


@method("Neural network", r"(?:artificial |deep |feed[- ]?forward )?neural net(?:work)?s?(?: forward pass| training)?|forward (?:pass|propagation)|perceptrons?|multi[- ]?layer perceptron|mlp|deep learning|backpropagation|back[- ]?prop")
def network(b: Board, ask: Ask) -> None:
    net = Net(b, r=24)
    spots = {"x1": (110, 90), "x2": (110, 220), "h1": (380, 70), "h2": (380, 240), "y": (640, 155)}
    x = {"x1": 1.0, "x2": 0.5}
    w = {("x1", "h1"): 0.8, ("x2", "h1"): -0.4, ("x1", "h2"): 0.3, ("x2", "h2"): 0.9, ("h1", "y"): 1.2, ("h2", "y"): -0.7}

    def squash(v: float) -> float:
        return 1 / (1 + math.exp(-v))

    for name, at in spots.items():
        net.dot(name, *at, x.get(name, ""), "soft" if name in x else "")
    for (a, c), weight in w.items():
        net.link(a, c, weight)
    for i, name in enumerate(("input", "hidden layer", "output")):
        b.text(f"t{i}", (110, 380, 640)[i], 18, name, "soft", 13)
    b.step("Dots and weights", "Numbers go in on the left. Every line has a weight, which says how much a number counts.")

    def out(target: str) -> tuple[str, float]:
        parts = [(a, weight) for (a, c), weight in w.items() if c == target]
        total = sum(x[a] * weight for a, weight in parts)
        x[target] = squash(total)
        b.look(*(net.edge(a, target) for a, _ in parts))
        net.dot(target, *spots[target], round(x[target], 2), "soft")
        net.look(target)
        return " + ".join(f"{number(round(x[a], 2))} · {number(weight)}" for a, weight in parts).replace("+ -", "− ").replace("· -", "· −"), total

    for name in ("h1", "h2"):
        said, total = out(name)
        b.step("One neuron", f"{said} = {number(round(total, 2))}. Then it is squeezed between 0 and 1: {number(round(x[name], 2))}.")
    said, total = out("y")
    b.step("The answer", f"{said} = {number(round(total, 2))}, squeezed to {number(round(x['y'], 2))}. The network says: {x['y'] * 100:.0f} %.")
    wanted, y = 1.0, x["y"]
    b.text("goal", 640, 205, f"should be {number(wanted)}", "bad", 14)
    b.look(net.name("y"), tone="bad")
    b.step("But that was wrong", f"The right answer would have been 1. The error is {number(round(wanted - y, 2))}. Who is to blame?")
    push = (wanted - y) * y * (1 - y)
    for hidden in ("h1", "h2"):
        old = w[hidden, "y"]
        new = old + 2 * push * x[hidden]
        w[hidden, "y"] = round(new, 2)
        b.change(net.edge(hidden, "y"), text=number(round(new, 2)))
        b.look(net.edge(hidden, "y"), tone="done")
    b.step("Learning", "The error goes backwards through the net. Every weight is changed a little, so that the answer gets better.")
    said, total = out("y")
    b.result({"Before": round(y, 3), "After one step": round(x["y"], 3), "Goal": 1})
    b.step("A little better", f"Now it says {number(round(x['y'], 3))} instead of {number(round(y, 3))}. After thousands of examples, it is good.")


@method("Convolution", r"convolution(?:al)?(?: neural networks?| layers?| filters?| operation)*|cnns?|(?:max|average)[- ]?pooling|image kernels?|edge detection|image filters?")
def convolution(b: Board, ask: Ask) -> None:
    image = [[0, 0, 9, 9, 9], [0, 0, 9, 9, 9], [0, 0, 9, 9, 9], [0, 0, 9, 9, 9], [0, 0, 9, 9, 9]]
    kernel = [[-1, 0, 1], [-1, 0, 1], [-1, 0, 1]]
    first = Table(b, "i", 5, 5, x=40, y=50, w=44, h=40)
    filt = Table(b, "k", 3, 3, x=316, y=90, w=44, h=40)
    out = Table(b, "o", 3, 3, x=530, y=80, w=60, h=48)
    for name, x, text in (("t1", 150, "picture"), ("t2", 382, "filter"), ("t3", 620, "result")):
        b.text(name, x, 32, text, "soft", 14)
    for r in range(5):
        for c in range(5):
            first.set(r, c, image[r][c], "soft" if image[r][c] else "")
    for r in range(3):
        for c in range(3):
            filt.set(r, c, kernel[r][c])
    b.step("How does a computer see?", "A picture is a table of numbers: 0 is dark, 9 is bright. A small filter looks for something in it, here for an edge.")
    result = [[sum(image[r + i][c + j] * kernel[i][j] for i in range(3) for j in range(3)) for c in range(3)] for r in range(3)]
    for r in range(3):
        for c in range(3):
            first.look(*((r + i, c + j) for i in range(3) for j in range(3)))
            out.set(r, c, result[r][c], "done" if result[r][c] else "")
            out.look((r, c))
            b.step(f"Place {r * 3 + c + 1} of 9", f"The filter lies on nine fields. Each one is multiplied and all are added up: {result[r][c]}.", minor=r > 0)
    b.step("It found the edge", "The result is big where dark meets bright, and 0 where everything looks the same.")
    best = max(max(row) for row in result)
    out.look(*((r, c) for r in range(3) for c in range(3) if result[r][c] == best), tone="done")
    b.text("p", 620, 262, f"max pooling: {best}", "accent", 15)
    b.step("Pooling", f"Then only the biggest number of a part is kept: {best}. The picture gets smaller, and the important things stay.")
    b.step("Many filters", "A network learns hundreds of such filters by itself: first edges, then eyes and wheels, then whole faces and cars.")


@method("Confusion matrix", r"confusion matrix|precision(?: and recall|,? recall)?|recall(?: and precision)?|f1[- ]?score|true positives?")
def confusion(b: Board, ask: Ask) -> None:
    tp, fp, fn, tn = (int(v) for v in ask.numbers([40, 10, 5, 45], least=4, most=4, low=0, high=99999))
    table = Table(b, "t", 2, 2, y=40, w=150, h=70, head=("is spam", "is no spam"), side=("said: spam", "said: no spam"), side_w=130)
    total = tp + fp + fn + tn
    b.step("How good is a filter?", f"A spam filter has looked at {total} mails. Now we check where it was right.")
    for at, value, tone, title, say in (((0, 0), tp, "done", "Found", f"{tp} spam mails were found. That is right."), ((1, 1), tn, "done", "Left alone", f"{tn} good mails were left alone. That is right, too."), ((0, 1), fp, "bad", "False alarm", f"{fp} good mails were called spam. That is annoying."), ((1, 0), fn, "warn", "Missed", f"{fn} spam mails were not found.")):
        table.set(*at, value, tone)
        table.look(at)
        b.step(title, say)
    precision, recall = tp / max(1, tp + fp), tp / max(1, tp + fn)
    table.look((0, 0), (0, 1))
    b.step("Precision", f"Of all mails that it called spam, how many were spam? {tp} : ({tp} + {fp}) = {precision * 100:.0f} %.")
    table.look((0, 0), (1, 0))
    b.step("Recall", f"Of all real spam, how much did it find? {tp} : ({tp} + {fn}) = {recall * 100:.0f} %.")
    b.result({"Accuracy": f"{(tp + tn) / total * 100:.0f} %", "Precision": f"{precision * 100:.0f} %", "Recall": f"{recall * 100:.0f} %", "F1": f"{2 * precision * recall / max(1e-9, precision + recall):.2f}"})
    b.step("Which one counts?", "For spam, a false alarm is worse. For an illness, missing somebody is worse. So one number is never enough.")


@method("Activation functions", r"activation functions?|sigmoid(?: function)?|relu(?: function)?|tanh(?: function)?")
def activations(b: Board, ask: Ask) -> None:
    plot = Plot(b, (-5, 5), (-1.3, 3.2), h=250)
    b.step("Why bend it?", "A neuron adds up numbers. Without a bend, a hundred layers would only be one straight line.")
    for name, f, tone, say in (("Sigmoid", lambda x: 1 / (1 + math.exp(-x)), "done", "Sigmoid squeezes every number between 0 and 1. That is good for a yes or no at the end."), ("Tanh", math.tanh, "warn", "Tanh goes from −1 to 1, so its middle is 0."), ("ReLU", lambda x: max(0.0, x), "active", "ReLU cuts off everything below 0 and leaves the rest as it is. It is very fast, so most networks use it.")):
        plot.curve(name, f, tone)
        at = {"Sigmoid": (4.4, 0.72), "Tanh": (-4.2, -1.22), "ReLU": (2.1, 2.8)}[name]
        b.text(f"{name}t", *plot.at(*at), name, "accent" if name == "ReLU" else tone, 15)
        b.step(name, say)
    b.step("Which one?", "Inside of a network mostly ReLU, at the end sigmoid for yes or no, and softmax for many classes.")


@method("Softmax and temperature", r"softmax(?: function)?|(?:sampling )?temperature in (?:llms?|ai|language models?)|(?:llm|ai|model|language model) temperature|next (?:word|token) prediction|how (?:do|does) (?:an? )?(?:llms?|chatgpt|language models?) (?:choose|pick|predict)[^?]*")
def softmax(b: Board, ask: Ask) -> None:
    words, scores = ["blue", "clear", "grey", "falling", "green"], [4.0, 3.2, 2.4, 1.1, 0.2]
    b.text("q", WIDTH / 2, 26, "The sky is …", "", 20)

    def show(shares: list[float], unit: str) -> None:
        for i, (word, share) in enumerate(zip(words, shares, strict=True)):
            b.text(f"w{i}", 190, 72 + i * 44, word, "", 15, "right")
            b.box(f"b{i}", 206, 54 + i * 44, max(3, share * 440), 28, "", "soft")
            b.text(f"s{i}", 216 + max(3, share * 440), 73 + i * 44, f"{share * 100:.0f} %" if unit else number(scores[i]), "accent", 14, "left")

    show([s / 5 for s in scores], "")
    b.step("Points for every word", "A language model gives points to every word that could come next. But points are no chances yet.")

    def chances(heat: float) -> list[float]:
        big = [math.exp(s / heat) for s in scores]
        return [v / sum(big) for v in big]

    for heat, title, say in ((1.0, "Softmax", "Softmax turns points into chances. Together they make 100 %."), (0.4, "Temperature 0.4", "With a low temperature, the best word nearly always wins. Answers are safe, but a bit boring."), (2.0, "Temperature 2", "With a high temperature, rare words get a chance. Answers are more surprising, and more often wrong.")):
        show(chances(heat), "%")
        b.look("b0")
        b.step(title, say)
    b.step("Then it rolls the dice", "One word is drawn with these chances. Then everything begins again for the next word.")


@method("Attention", r"(?:self[- ]?)?attention(?: mechanism| heads?| in transformers?)*|transformers?(?: architecture| models?)?(?: attention)?")
def attention(b: Board, ask: Ask) -> None:
    words = ["The", "cat", "sat", "because", "it", "was", "tired"]
    weights = {"it": [0.05, 0.62, 0.08, 0.03, 0.06, 0.04, 0.12], "tired": [0.03, 0.44, 0.07, 0.05, 0.25, 0.11, 0.05], "sat": [0.08, 0.55, 0.12, 0.06, 0.05, 0.05, 0.09]}
    x = [70 + i * 103 for i in range(7)]
    for i, word in enumerate(words):
        b.box(f"w{i}", x[i] - 44, 190, 88, 40, word, "", deep=True)
    b.step("Who is “it”?", "Is “it” the cat? To understand a word, a model has to look at the other words.")
    for word, title in (("it", "“it” looks around"), ("tired", "“tired” looks around"), ("sat", "“sat” looks around")):
        at = words.index(word)
        b.remove("l*", "p*")
        for i, share in enumerate(weights[word]):
            if share > 0.07 and i != at:
                high = 184 - 34 - abs(x[i] - x[at]) * 0.22
                b.path(f"l{i}", [(x[at] + (x[i] - x[at]) * t / 20, 184 - (184 - high) * 4 * t / 20 * (1 - t / 20)) for t in range(21)], "active" if share > 0.4 else "soft")
            b.text(f"p{i}", x[i], 252, f"{share * 100:.0f} %", "accent" if share > 0.4 else "faint", 14)
        b.look(f"w{at}")
        best = max(range(7), key=lambda i: weights[word][i])
        b.look(f"w{best}", tone="done")
        b.step(title, f"It gives every word a weight. “{words[best]}” gets the most: {weights[word][best] * 100:.0f} %. So its meaning flows into “{word}”.")
    b.text("note", WIDTH / 2, 22, "example weights", "faint", 12)
    b.step("All at the same time", "Every word does this at once, in many heads and layers. This is the heart of the transformer, the T in GPT.")


@method("Decision tree", r"decision trees?(?: classifier| learning| algorithm| splits?)*|random forests?|information gain|gini(?: index| impurity)?|entropy in (?:decision trees?|machine learning)")
def decision_tree(b: Board, ask: Ask) -> None:
    days = [("sunny", "high", 0), ("sunny", "high", 0), ("cloudy", "high", 1), ("rainy", "high", 1), ("rainy", "normal", 1), ("cloudy", "normal", 1), ("sunny", "normal", 1), ("sunny", "normal", 1), ("rainy", "high", 0), ("cloudy", "high", 1)]

    def purity(rows: list[tuple]) -> float:
        yes = sum(r[2] for r in rows) / len(rows)
        return 1 - yes * yes - (1 - yes) ** 2

    def after(column: int) -> float:
        groups = [[r for r in days if r[column] == v] for v in dict.fromkeys(r[column] for r in days)]
        return sum(len(g) / len(days) * purity(g) for g in groups)

    def node(name: str, x: float, y: float, text: str, rows: list[tuple], tone: str = "") -> None:
        yes = sum(r[2] for r in rows)
        b.box(name, x - 74, y, 148, 46, f"{text}\nyes {yes}, no {len(rows) - yes}", tone, size=13, round=8)

    node("root", 380, 16, "all 10 days", days)
    b.step("Play tennis today?", "We wrote down 10 days: the weather, and whether somebody played. Which question helps the most?")
    b.text("g", 640, 40, f"mixed: {purity(days):.2f}", "accent", 15)
    b.step("How mixed is it?", f"With 7 times yes and 3 times no, the group is mixed. The Gini number says how much: {purity(days):.2f}. 0 would be pure.")
    b.text("g1", 640, 66, f"by weather: {after(0):.2f}", "done" if after(0) <= after(1) else "soft", 14)
    b.text("g2", 640, 90, f"by humidity: {after(1):.2f}", "soft" if after(0) <= after(1) else "done", 14)
    b.step("Try both questions", f"After asking for the weather it is {after(0):.2f}, and after asking for the humidity {after(1):.2f}. The smaller one is better.")
    best = 0 if after(0) <= after(1) else 1
    values = list(dict.fromkeys(r[best] for r in days))
    spots = [380 + (i - (len(values) - 1) / 2) * 220 for i in range(len(values))]
    b.change("root", text=f"{'weather' if not best else 'humidity'}?\nyes 7, no 3")
    left: list[tuple[str, float, list[tuple]]] = []
    for value, x in zip(values, spots, strict=True):
        rows = [r for r in days if r[best] == value]
        node(f"n{value}", x, 116, value, rows, "done" if not purity(rows) else "")
        b.line(f"l{value}", 380, 64, x, 113)
        if purity(rows):
            left.append((value, x, rows))
    b.step("The first question", f"{listed(v for v in values if v not in [name for name, _, _ in left]).capitalize()} is pure: the answer is always the same. The rest is still mixed, so we ask again.")
    other = 1 - best
    for value, x, rows in left:
        for i, second in enumerate(dict.fromkeys(r[other] for r in rows)):
            part = [r for r in rows if r[other] == second]
            node(f"m{value}{second}", x + (i - 0.5) * 156 + (18 if x < 380 else -18), 216, second, part, "done" if not purity(part) else "warn")
            b.line(f"k{value}{second}", x, 164, x + (i - 0.5) * 156 + (18 if x < 380 else -18), 213)
    b.step("The second question", "Now nearly every box is pure. The computer found these questions by itself.")
    b.step("Easy to read", "A new day simply walks down the tree. Many trees that vote together are called a random forest.")


@method("Overfitting", r"over[- ]?fitting(?: and under[- ]?fitting| vs\.? under[- ]?fitting)?|under[- ]?fitting|bias[- ]variance(?: trade[- ]?off)?")
def overfitting(b: Board, ask: Ask) -> None:
    points = [(0.5, 1.3), (1.4, 3.1), (2.3, 3.2), (3.2, 5.3), (4.1, 4.6), (5.0, 6.4), (5.9, 5.9)]
    plot = Plot(b, (0, 6.6), (0, 8), h=240, ticks=(False, False))
    for i, p in enumerate(points):
        plot.dot(f"p{i}", *p, tone="soft")
    b.step("Learn from examples", "These are seven examples. A model shall learn the rule behind them, not the examples themselves.")

    def fit(degree: int) -> list[float]:
        n = degree + 1
        rows = [[sum(x ** (i + j) for x, _ in points) for j in range(n)] + [sum(y * x**i for x, y in points)] for i in range(n)]
        for i in range(n):
            top = max(range(i, n), key=lambda r: abs(rows[r][i]))
            rows[i], rows[top] = rows[top], rows[i]
            for r in range(n):
                if r != i:
                    by = rows[r][i] / rows[i][i]
                    rows[r] = [v - by * w for v, w in zip(rows[r], rows[i], strict=True)]
        return [rows[i][n] / rows[i][i] for i in range(n)]

    for degree, title, say in ((0, "Too simple", "This model always says the same. It has learned nothing. That is underfitting."), (6, "Too exact", "This one hits every point exactly, but goes wild in between. It has learned the noise by heart: overfitting."), (2, "Just right", "This one misses the points by a little, but it has understood the rule.")):
        values = fit(degree)
        plot.curve("c", lambda x, v=values: sum(c * x**i for i, c in enumerate(v)), "bad" if degree != 2 else "done", 0.3, 6.2)
        b.step(title, say)
    b.step("How to notice it", "Keep some examples back, and test with them. If the model is much worse there, it has only learned by heart. More data helps.")
