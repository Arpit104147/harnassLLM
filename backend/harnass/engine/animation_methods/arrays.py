"""Searching and sorting, and other ways to go through a row of numbers or letters."""

from __future__ import annotations

from harnass.engine.animation_board import WIDTH, Board, Row, Table, listed
from harnass.engine.animation_methods.base import Ask, method


_SOME = [5, 2, 8, 1, 9, 4]
_IN_ORDER = [3, 7, 12, 18, 25, 31, 44, 59]


@method("Linear search", r"linear search\w*|sequential search\w*", "searching")
def linear_search(b: Board, ask: Ask) -> None:
    values = ask.numbers([12, 5, 8, 21, 3, 17, 9])
    wanted = ask.number("for|find|search|target|key|x", values[-3])
    row = Row(b, "a", values, 90)
    b.step("The question", f"Is {wanted} in this list, and where? The numbers are in no order.")
    for i, value in enumerate(values):
        row.point("here", i, "look here")
        if value == wanted:
            row.tone("done", i)
            b.step(f"Look {i + 1}", f"{value} is the number we want. It is at place {i}.")
            break
        row.look(i)
        b.step(f"Look {i + 1}", f"{value} is not {wanted}, so we go on to the next one.")
        row.tone("faint", i)
    looks = i + 1
    found = wanted in values
    b.result({"Looks here": looks, "Worst case": "O(n)", "Needs order": "no"})
    b.step("Found" if found else "Not there", f"It took {looks} looks. In the worst case it has to look at every number.")


@method("Binary search", r"binary search(?! tree)|bisection search|half[- ]interval search", "searching")
def binary_search(b: Board, ask: Ask) -> None:
    values = sorted(ask.numbers(_IN_ORDER))
    wanted = ask.number("for|find|search|target|key|x", values[-3])
    row = Row(b, "a", values, 90)
    b.step("In order", f"We look for {wanted}. The numbers must be sorted, or this does not work.")
    low, high, looks = 0, len(values) - 1, 0
    while low <= high:
        mid, looks = (low + high) // 2, looks + 1
        for name, at in (("low", low), ("high", high)):
            if at != mid:
                row.point(name, at, name, up=True)
        row.point("mid", mid, "middle")
        if values[mid] == wanted:
            row.tone("done", mid)
            b.step(f"Look {looks}", f"The middle one is {values[mid]}. That is the number we want, at place {mid}.")
            break
        row.look(mid)
        bigger = wanted > values[mid]
        side, gone = ("right", range(low, mid + 1)) if bigger else ("left", range(mid, high + 1))
        b.step(f"Look {looks}", f"The middle one is {values[mid]}. {wanted} is {'bigger' if bigger else 'smaller'}, so it can only be on the {side}.")
        row.tone("faint", *gone)
        low, high = (mid + 1, high) if bigger else (low, mid - 1)
    b.result({"Looks here": looks, "Worst case": "O(log n)", "Needs order": "yes"})
    if low > high:
        b.step("Not there", f"Nothing is left, so {wanted} is not in the list. It took only {looks} looks.")
    else:
        b.step("Found fast", f"Only {looks} looks for {len(values)} numbers, because each look throws away half of the rest.")


def _bars(b: Board, ask: Ask) -> Row:
    return Row(b, "a", ask.numbers(_SOME, most=12), 34, bars=True)


def _sorted(b: Board, row: Row, compared: int, moved: int, worst: str, best: str, memory: str, say: str) -> None:
    row.tone("done", *range(len(row.values)))
    b.result({"Comparisons here": compared, "Swaps or moves": moved, "Best": best, "Worst": worst, "Extra memory": memory})
    b.step("Sorted", say)


@method("Bubble sort", r"bubble ?sort\w*", "sorting")
def bubble_sort(b: Board, ask: Ask) -> None:
    row, compared, moved = _bars(b, ask), 0, 0
    n = len(row.values)
    b.step("Neighbours", "Bubble sort always compares two neighbours, and swaps them if they are in the wrong order.")
    for end in range(n - 1, 0, -1):
        swapped = False
        for i in range(end):
            left, right = row.values[i], row.values[i + 1]
            compared += 1
            if left > right:
                row.swap(i, i + 1)
                moved, swapped = moved + 1, True
            row.look(i, i + 1)
            say = f"{left} is bigger than {right}, so they swap." if left > right else f"{left} and {right} are in the right order. Nothing to do."
            b.step(f"Round {n - end}", say, minor=True)
        row.tone("done", end)
        if not swapped:
            b.step(f"Round {n - end} is over", "Nobody had to swap in this round, so everything is in order already.")
            break
        b.step(f"Round {n - end} is over", f"{row.values[end]} was the biggest one left. Like a bubble it has moved to the end, and stays there.")
    _sorted(b, row, compared, moved, "O(n²)", "O(n)", "none", "Easy to understand, but slow: twice as many numbers need four times as long.")


@method("Insertion sort", r"insertion ?sort\w*", "sorting")
def insertion_sort(b: Board, ask: Ask) -> None:
    row, compared, moved = _bars(b, ask), 0, 0
    row.tone("soft", 0)
    b.step("Like cards in the hand", "The left part is sorted. At the beginning, that is only the first number.")
    for i in range(1, len(row.values)):
        value, k = row.values[i], i
        row.look(i)
        b.step(f"Take {value}", f"{value} is next. Where does it belong in the sorted part?")
        while k > 0:
            compared += 1
            if row.values[k - 1] <= value:
                break
            other = row.values[k - 1]
            row.swap(k, k - 1)
            moved, k = moved + 1, k - 1
            row.look(k)
            b.step(f"Take {value}", f"{other} is bigger, so it moves one to the right.", minor=True)
        row.tone("soft", k)
        b.step(f"{value} is in place", f"{'Nothing on its left is bigger' if k else 'It is the smallest so far'}, so {value} stays here.", minor=k == i)
    _sorted(b, row, compared, moved, "O(n²)", "O(n)", "none", "Good for short lists, and for lists that are almost sorted.")


@method("Selection sort", r"selection ?sort\w*", "sorting")
def selection_sort(b: Board, ask: Ask) -> None:
    row, compared, moved = _bars(b, ask), 0, 0
    n = len(row.values)
    b.step("Look for the smallest", "Selection sort looks for the smallest number that is left, and puts it in front.")
    for i in range(n - 1):
        least = i
        for k in range(i + 1, n):
            compared += 1
            smaller = row.values[k] < row.values[least]
            say = f"{row.values[k]} is smaller than {row.values[least]}. It is the smallest so far." if smaller else f"{row.values[k]} is not smaller than {row.values[least]}."
            least = k if smaller else least
            row.look(k)
            row.look(least, tone="warn")
            row.point("min", least, "smallest", tone="")
            b.step(f"Round {i + 1}", say, minor=True)
        value, other = row.values[least], row.values[i]
        if least != i:
            row.swap(i, least)
            moved += 1
        row.tone("done", i)
        b.step(f"{value} is in place", f"{value} is the smallest one left. It swaps with {other}." if least != i else f"{value} is the smallest one left, and stands there already.")
    _sorted(b, row, compared, moved, "O(n²)", "O(n²)", "none", "It compares a lot, but hardly ever moves anything.")


@method("Shell sort", r"shell ?sort\w*", "sorting")
def shell_sort(b: Board, ask: Ask) -> None:
    row, compared, moved = Row(b, "a", ask.numbers([9, 6, 8, 2, 5, 1, 7, 3], most=12), 34, bars=True), 0, 0
    n = len(row.values)
    b.step("Far jumps first", "Shell sort is insertion sort with a head start: at first it compares numbers that are far apart.")
    gap = n // 2
    while gap:
        for i in range(gap, n):
            k = i
            while k >= gap:
                compared += 1
                left, right = row.values[k - gap], row.values[k]
                swap = left > right
                if swap:
                    row.swap(k, k - gap)
                    moved += 1
                row.look(k, k - gap)
                b.step(f"Distance {gap}", f"{left} and {right} are {gap} apart" + (", and swap." if swap else " and in order."), minor=True)
                if not swap:
                    break
                k -= gap
        b.step(f"Distance {gap} is done", f"Numbers with a distance of {gap} are now in order." + (" Next, the distance is halved." if gap > 1 else ""))
        gap //= 2
    _sorted(b, row, compared, moved, "O(n²)", "O(n log n)", "none", "Big jumps early mean less work at the end.")


@method("Merge sort", r"merge ?sort\w*", "sorting")
def merge_sort(b: Board, ask: Ask) -> None:
    values = ask.numbers([6, 3, 8, 1, 7, 2, 5, 4], most=12)
    n = len(values)
    levels = [[(0, n)]]
    while any(end - start > 1 for start, end in levels[-1]):
        below = []
        for start, end in levels[-1]:
            middle = (start + end + 1) // 2
            below += [(start, middle), (middle, end)] if end - start > 1 else [(start, end)]
        levels.append(below)
    size = min(50, (WIDTH - 60 - 18 * (n - 1)) / n - 6)
    cells = [f"a{i}" for i in range(n)]

    def place(level: int, start: int, end: int, tone: str = "") -> None:
        parts = levels[level]
        left = (WIDTH - n * (size + 6) - (len(parts) - 1) * 18) / 2
        part = next(k for k, (s, e) in enumerate(parts) if s <= start < e)
        for i in range(start, end):
            b.box(cells[i], left + i * (size + 6) + part * 18, 26 + level * 62, size, 40, values[i], tone, deep=True)

    place(0, 0, n)
    b.step("Cut and join", "Merge sort cuts the list in halves until every piece is a single number. Then it joins them in order.")
    for level in range(1, len(levels)):
        for start, end in levels[level]:
            place(level, start, end)
        last = level == len(levels) - 1
        b.step("Cut in halves", "Now every piece is one number. One number alone is always sorted." if last else "Each piece is cut into two halves.")
    compared = 0
    for level in range(len(levels) - 2, -1, -1):
        for start, end in levels[level]:
            middle = (start + end + 1) // 2
            if end - start < 2:
                place(level, start, end)
                continue
            left, right, order = list(range(start, middle)), list(range(middle, end)), []
            while left and right:
                compared += 1
                order.append(left.pop(0) if values[left[0]] <= values[right[0]] else right.pop(0))
            order += left + right
            first, second = values[start:middle], values[middle:end]
            values[start:end], cells[start:end] = [values[i] for i in order], [cells[i] for i in order]
            place(level, start, end, "done")
            b.step("Join in order", f"Join {listed(first)} with {listed(second)}: always take the smaller one of the two in front.")
            if level:
                b.tone("soft", *cells[start:end])
    b.result({"Comparisons here": compared, "Best": "O(n log n)", "Worst": "O(n log n)", "Extra memory": "O(n)"})
    b.tone("done", *cells)
    b.step("Sorted", "Fast for long lists, and never slow. It only needs room for a copy of the numbers.")


@method("Quick sort", r"quick ?sort\w*|partition algorithm", "sorting")
def quick_sort(b: Board, ask: Ask) -> None:
    row, compared, moved = Row(b, "a", ask.numbers([7, 2, 9, 4, 1, 8, 5], most=12), 34, bars=True), 0, 0
    b.step("Divide and conquer", "Quick sort picks one number, the pivot. Smaller ones go to its left, bigger ones to its right.")
    todo = [(0, len(row.values) - 1)]
    pick = "first" if ask.has("first") else "middle" if ask.has("middle|median") else "last"
    while todo:
        low, high = todo.pop()
        if low > high:
            continue
        if low == high:
            row.tone("done", low)
            b.step("Only one left", f"{row.values[low]} is alone in its part, so it is in the right place.", minor=True)
            continue
        if pick != "last":
            row.swap(low if pick == "first" else (low + high) // 2, high)
        pivot, small = row.values[high], low
        row.tone("warn", high)
        row.frame("part", low, high)
        b.step(f"Pivot {pivot}", f"In this part, the {pick} number {pivot} is the pivot{'' if pick == 'last' else ', and waits at the end'}.")
        for k in range(low, high):
            compared += 1
            value = row.values[k]
            if value < pivot:
                if k != small:
                    row.swap(k, small)
                    moved += 1
                row.look(small)
                small += 1
            else:
                row.look(k)
            row.point("small", small, "bigger from here", up=True)
            b.step(f"Compare with {pivot}", f"{value} is smaller than {pivot}. It goes to the left part." if value < pivot else f"{value} is not smaller than {pivot}. It stays where it is.", minor=True)
        if small != high:
            row.swap(small, high)
            moved += 1
        row.tone("done", small)
        b.step(f"{pivot} is in place", f"The pivot {pivot} goes between both parts. That is its final place.")
        todo += [(small + 1, high), (low, small - 1)]
    _sorted(b, row, compared, moved, "O(n²)", "O(n log n)", "O(log n)", "Usually the fastest one. It is only slow when the pivot is always the smallest or biggest number.")


@method("Counting sort", r"counting ?sort\w*", "sorting")
def counting_sort(b: Board, ask: Ask) -> None:
    values = ask.numbers([3, 1, 4, 1, 0, 3, 5, 1], most=12, low=0, high=9)
    top = max(values)
    row = Row(b, "a", values, 26, size=44, numbers=False)
    counts = Table(b, "c", 1, top + 1, y=122, h=36, head=range(top + 1))
    b.text("say", counts.left - 12, 144, "number", "soft", 13, "right")
    b.text("how", counts.left - 12, 177, "how often", "soft", 13, "right")
    b.step("Without comparing", "Counting sort never compares two numbers. It counts how often each one is there.")
    count = [0] * (top + 1)
    for i, value in enumerate(values):
        count[value] += 1
        row.look(i)
        counts.set(0, value, count[value])
        counts.look((0, value))
        b.step(f"Count {value}", f"There is a {value}. That makes {count[value]} so far.", minor=i > 3)
        row.tone("faint", i)
    out, place = Row(b, "o", [], 206, size=44, places=len(values), numbers=False), 0
    for value, often in enumerate(count):
        if not often:
            continue
        for _ in range(often):
            out.add(value, "done")
            place += 1
        counts.look((0, value))
        b.step(f"Write {value}", f"{value} was there {often} time{'s' if often > 1 else ''}, so we write it {often} time{'s' if often > 1 else ''}.")
    b.result({"Comparisons here": 0, "Time": "O(n + k)", "Extra memory": "O(n + k)"})
    b.step("Sorted", "Very fast for small whole numbers, such as marks or ages. With huge numbers the table gets too long.")


@method("Radix sort", r"radix ?sort\w*", "sorting")
def radix_sort(b: Board, ask: Ask) -> None:
    values = ask.numbers([170, 45, 75, 90, 802, 24, 2, 66], most=9, low=0, high=999)
    n, digits = len(values), len(str(max(values)))
    cells = [f"a{i}" for i in range(n)]
    left, size = (WIDTH - n * 66 + 10) / 2, 56

    def line_up() -> None:
        for i, value in enumerate(values):
            b.box(cells[i], left + i * 66, 24, size, 36, str(value).zfill(digits), deep=True)

    for d in range(10):
        b.box(f"b{d}", 30 + d * 70, 96, 66, 170, "", "head")
        b.text(f"t{d}", 63 + d * 70, 286, d, "faint", 13)
    line_up()
    b.step("Digit by digit", "Radix sort puts numbers into ten boxes, one box for each digit. It begins with the last digit.")
    for turn, name in zip(range(digits), ("last", "middle" if digits > 2 else "first", "first"), strict=False):
        boxes: list[list[int]] = [[] for _ in range(10)]
        for i, value in enumerate(values):
            boxes[value // 10**turn % 10].append(i)
        for d, inside in enumerate(boxes):
            for k, i in enumerate(inside):
                b.box(cells[i], 35 + d * 70, 226 - k * 40, size, 36, str(values[i]).zfill(digits), "soft")
        b.step(f"By the {name} digit", f"Every number goes into the box of its {name} digit, one after the other.")
        order = [i for inside in boxes for i in inside]
        values, cells = [values[i] for i in order], [cells[i] for i in order]
        line_up()
        b.step("Collect them again", f"We take them out from box 0 to box 9. They are now in order by the {name} digit" + ("." if turn < digits - 1 else ", and that means sorted."))
    b.tone("done", *cells)
    b.result({"Comparisons here": 0, "Rounds": digits, "Time": "O(digits · n)", "Extra memory": "O(n)"})
    b.step("Sorted", f"Only {digits} rounds for {n} numbers, and no number was compared with another one.")


@method("Two pointers", r"two[- ]pointers?(?: technique)?|pair with (?:a )?(?:given )?sum|two sum")
def two_pointers(b: Board, ask: Ask) -> None:
    values = sorted(ask.numbers([1, 3, 4, 6, 8, 11, 15]))
    wanted = ask.number("sum|target|total", 14)
    row = Row(b, "a", values, 90)
    b.step("One from each side", f"Which two numbers make {wanted}? The list is sorted, so we can start at both ends.")
    low, high = 0, len(values) - 1
    while low < high:
        total = values[low] + values[high]
        row.look(low, high)
        row.point("l", low, "left")
        row.point("r", high, "right")
        said = f"{values[low]} + {values[high]} = {total}"
        if total == wanted:
            row.tone("done", low, high)
            b.step("Found", f"{said}. That is it!")
            break
        b.step(said, f"{total} is too {'small, so the left one moves on to a bigger number' if total < wanted else 'big, so the right one moves on to a smaller number'}.")
        row.tone("faint", low if total < wanted else high)
        low, high = (low + 1, high) if total < wanted else (low, high - 1)
    b.result({"Time": "O(n)", "All pairs would be": "O(n²)"})
    b.step("Why it is fast" if low < high else "There is no such pair", "Each step rules out one number for good, so we never have to try all pairs.")


@method("Sliding window", r"sliding window(?! protocol)(?: technique| maximum| sum)?|max(?:imum)? sum (?:of )?(?:sub ?array of size|window)\w*")
def sliding_window(b: Board, ask: Ask) -> None:
    values = ask.numbers([2, 5, 1, 8, 2, 9, 1, 4])
    k = int(ask.number("k|size|window|length", 3, 2, len(values) - 1))
    row = Row(b, "a", values, 90)
    total = best = sum(values[:k])
    at = 0
    row.frame("w", 0, k - 1, text=f"sum {total}")
    b.step("The first window", f"Which {k} neighbours have the biggest sum? The first {k} make {total}.")
    for i in range(k, len(values)):
        out, new = values[i - k], values[i]
        total += new - out
        if total > best:
            best, at = total, i - k + 1
        row.frame("w", i - k + 1, i, text=f"sum {total}")
        row.look(i)
        row.look(i - k, tone="bad")
        b.step(f"+ {new} − {out}", f"The window moves by one: {new} comes in and {out} goes out. The sum is now {total}." + (" That is the best so far." if best == total else ""))
    row.frame("w", at, at + k - 1, text=f"sum {best}", once=False)
    row.tone("done", *range(at, at + k))
    b.result({"Best sum": best, "Time": "O(n)"})
    b.step("The best window", f"{listed(values[at : at + k])} make {best}. We never had to add up a whole window again.")


@method("Prefix sums", r"prefix[- ]sums?|cumulative sums?|running totals?")
def prefix_sums(b: Board, ask: Ask) -> None:
    values = ask.numbers([3, 1, 4, 2, 5, 6], most=9)
    row = Row(b, "a", values, 50)
    sums = Row(b, "s", [], 160, places=len(values), size=row.size)
    b.text("t1", 22, 78, "a", "soft")
    b.text("t2", 22, 188, "sum", "soft")
    b.step("Add up once", "Prefix sums store the total up to every place. After that, any part can be added up at once.")
    total = 0
    for i, value in enumerate(values):
        before, total = total, total + value
        sums.add(total)
        row.look(i)
        sums.look(i)
        b.step(f"Up to place {i}", f"{before} + {value} = {total}.", minor=i > 2)
    low, high = 2, len(values) - 2
    if low < high:
        row.frame("q", low, high, once=False)
        sums.look(high)
        sums.look(low - 1, tone="bad")
        b.step("One question", f"The sum from place {low} to {high} is {sums.values[high]} − {sums.values[low - 1]} = {sums.values[high] - sums.values[low - 1]}. No loop is needed.")
    b.result({"Prepare": "O(n)", "Each question": "O(1)"})
    b.step("Good for many questions", "It is worth it when you ask for the sums of many different parts.")


@method("Kadane's algorithm", r"kadane'?s?(?: algorithm)?|max(?:imum)? sub ?array(?: sum| problem)?|largest sum (?:contiguous )?sub ?array")
def kadane(b: Board, ask: Ask) -> None:
    values = ask.numbers([-2, 3, -1, 4, -6, 2, 1], most=10)
    row = Row(b, "a", values, 50)
    here_row = Row(b, "h", [], 160, places=len(values), size=row.size, numbers=False)
    b.text("t2", 24, 184, "best", "soft", 12)
    b.text("t3", 24, 199, "here", "soft", 12)
    b.step("The best part", "Which neighbours together have the biggest sum? Negative numbers make it interesting.")
    here = best = values[0]
    start = low = high = 0
    here_row.add(here)
    row.look(0)
    here_row.look(0)
    b.step("Start", f"The best sum that ends at the first number is {here}.")
    for i in range(1, len(values)):
        value, before = values[i], here
        if before > 0:
            here = before + value
            say = f"What we have is {before}, and that helps: {before} + {value} = {here}."
        else:
            here, start = value, i
            say = f"What we have is {before}, and that does not help. We start again with {value}."
        new = here > best
        if new:
            best, low, high = here, start, i
        here_row.add(here)
        here_row.look(i)
        row.frame("w", start, i)
        b.step(f"At {value}", say + (f" {best} is the best so far." if new else ""))
    row.tone("done", *range(low, high + 1))
    row.frame("w", low, high, once=False)
    b.result({"Biggest sum": best, "Time": "O(n)"})
    b.step("The answer", f"{listed(values[low : high + 1])} make {best}. We went through the list only once.")


@method("Reverse an array", r"revers(?:e|ing) (?:an? |the )?(?:array|string|word|numbers)|array reversal|string reversal")
def reverse(b: Board, ask: Ask) -> None:
    word = ask.word("")
    values = list(word) if word else ask.numbers([1, 2, 3, 4, 5, 6])
    row = Row(b, "a", values, 90)
    b.step("From both ends", "We swap the first with the last, then the second with the one before the last, and so on.")
    for i in range(len(values) // 2):
        k = len(values) - 1 - i
        first, last = row.values[i], row.values[k]
        row.swap(i, k)
        row.point("l", i, "left")
        row.point("r", k, "right")
        row.look(i, k)
        b.step(f"Swap {first} and {last}", f"{first} and {last} change places. Then both arrows move one step to the middle.")
        row.tone("done", i, k)
    row.tone("done", *range(len(values)))
    b.result({"Swaps": len(values) // 2, "Extra memory": "none"})
    b.step("Turned around", "The arrows have met in the middle, so everything is turned around.")


@method("Palindrome check", r"palindromes?(?: check\w*| string| number| word)?")
def palindrome(b: Board, ask: Ask) -> None:
    word = ask.word("RACECAR").upper().replace(" ", "")
    row = Row(b, "a", list(word), 90)
    b.step("The same backwards?", f"A palindrome reads the same from both sides. Is {word} one?")
    good = True
    for i in range(len(word) // 2):
        k = len(word) - 1 - i
        good = word[i] == word[k]
        row.point("l", i, "left")
        row.point("r", k, "right")
        row.look(i, k, tone="active" if good else "bad")
        b.step(f"{word[i]} and {word[k]}", "They are the same, so we go on inside." if good else "They are different, so we can stop.")
        if not good:
            row.tone("bad", i, k)
            break
        row.tone("done", i, k)
    if good:
        row.tone("done", *range(len(word)))
    b.step("Yes" if good else "No", f"{word} is {'' if good else 'not '}a palindrome.")


@method("Naive string matching", r"(?:naive|brute[- ]force) (?:string|pattern)[- ](?:matching|search\w*)|string matching|pattern matching", "matching")
def naive_matching(b: Board, ask: Ask) -> None:
    _matching(b, ask, clever=False)


@method("Knuth–Morris–Pratt (KMP)", r"kmp(?: algorithm| search| string matching)?|knuth[- –]morris[- –]pratt(?: algorithm)?", "matching")
def kmp(b: Board, ask: Ask) -> None:
    _matching(b, ask, clever=True)


def _matching(b: Board, ask: Ask, *, clever: bool) -> None:
    text, find = ask.pair("ABABCABABD", "ABABD", 14)
    if len(find) > len(text):
        text, find = find, text
    text, find = text.upper(), find.upper()
    row = Row(b, "t", list(text), 60, size=min(48, 680 / len(text) - 9))
    fall = [0] * len(find)
    k = 0
    for i in range(1, len(find)):
        while k and find[i] != find[k]:
            k = fall[k - 1]
        k += find[i] == find[k]
        fall[i] = k

    def put(shift: int) -> None:
        for i, letter in enumerate(find):
            b.box(f"p{i}", row.x(shift + i), 150, row.size, row.high, letter, deep=True)

    put(0)
    b.step("Where is it?", f"We look for {find} in {text}. We compare letter by letter, from the left.")
    if clever:
        b.text("fall", WIDTH / 2, 236, "Same beginning again: " + "  ".join(f"{letter}{n}" for letter, n in zip(find, fall, strict=True)), "accent", 13)
        b.step("Prepare", "First we note for every letter how much of the beginning of the word is repeated there. This saves work later.")
    shift = have = compared = 0
    while shift + len(find) <= len(text):
        while have < len(find) and text[shift + have] == find[have]:
            compared += 1
            have += 1
        same = [f"p{i}" for i in range(have)]
        if have == len(find):
            b.tone("done", *same)
            row.tone("done", *range(shift, shift + have))
            b.step("Found", f"All letters are the same. {find} begins at place {shift}.")
            break
        compared += 1
        b.look(*same, tone="done")
        b.look(f"p{have}", row.cells[shift + have], tone="bad")
        good = f"{have} letter{'s' if have != 1 else ''} fit{'s' if have == 1 else ''}, but then" if have else "Here"
        step = max(1, have - (fall[have - 1] if have else 0)) if clever else 1
        jump = f"so the word moves by {step}." + (f" The first {fall[have - 1]} letters are known to fit." if clever and have and fall[have - 1] else "")
        b.step(f"At place {shift}", f"{good} {find[have]} is not {text[shift + have]}, {jump}")
        have = fall[have - 1] if clever and have else 0
        shift += step
        if shift + len(find) <= len(text):
            put(shift)
    b.result({"Letters compared": compared, "Worst": "O(n + m)" if clever else "O(n · m)"})
    b.step("Good to know", "KMP never goes back in the text, so it is fast even for very long texts." if clever else "It is simple, but it may compare the same letters again and again. KMP avoids that.")


@method("Dutch national flag", r"dutch (?:national )?flag(?: algorithm| problem)?|sort (?:0s?,? ?1s?,? ?(?:and )?2s?|colou?rs)")
def dutch_flag(b: Board, ask: Ask) -> None:
    row = Row(b, "a", ask.numbers([2, 0, 1, 2, 1, 0, 0], most=10, low=0, high=2), 90)
    low, mid, high = 0, 0, len(row.values) - 1
    b.step("Three groups", "Zeros go to the left, twos to the right, and ones stay in the middle. One walk is enough.")
    while mid <= high:
        value = row.values[mid]
        row.look(mid)
        row.point("m", mid, "here")
        if value == 0:
            row.swap(low, mid)
            say, done = "A 0 goes to the left part.", low
            low, mid = low + 1, mid + 1
        elif value == 2:
            row.swap(mid, high)
            say, done = "A 2 goes to the right end. We look at the number that came back.", high
            high -= 1
        else:
            say, done, mid = "A 1 can stay in the middle.", mid, mid + 1
        b.step(f"It is a {value}", say)
        row.tone({0: "done", 1: "soft", 2: "warn"}[value], done)
    b.result({"Time": "O(n)", "Extra memory": "none"})
    b.step("Sorted", "All three groups are together after a single walk through the list.")
